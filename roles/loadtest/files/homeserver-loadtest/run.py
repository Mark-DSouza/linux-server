"""What a load test gets to work with: a Run. A test is a module in tests/ with a function run(run).

Everything here ends with Stopped as soon as a stop condition is met or somebody stops the test.
"""

import contextlib
import json
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import created
import state
from saturation import is_saturated, saturation
from stop_conditions import StopConditions

INSTALL = """
export DEBIAN_FRONTEND=noninteractive
tries=0
until apt-get -qq update; do tries=$((tries + 1)); [ "$tries" -lt 10 ]; sleep 5; done
apt-get -qq -o DPkg::Lock::Timeout=300 install --no-install-recommends """


class Stopped(Exception):
    """The test has to stop, and why."""


class Guard:
    """Measures the server all through a test, and says when the test has to stop."""

    def __init__(self, settings):
        self._limits = settings["limits"]
        self._conditions = StopConditions(self._limits, settings["ignore"], state.written())
        self._written_before = state.written()
        self._until = time.monotonic() + settings["max_minutes"] * 60
        self._max_minutes = settings["max_minutes"]
        self._why = None
        self._broken = False
        self._measurements = []
        self._last = time.monotonic()
        self._measure = None

    def start(self):
        """Returns once the first measurement was found to be all right."""
        self._measure = subprocess.Popen(
            [Path(__file__).parent / "measure"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
        threading.Thread(target=self._read, args=[self._measure.stdout], daemon=True).start()
        while not self._measurements:
            self.check()
            time.sleep(0.05)
        self.check()

    def end(self):
        """Stop measuring."""
        if self._measure:
            self._measure.kill()

    def _read(self, lines):
        try:
            for line in lines:
                measurement = json.loads(line)
                why = self._conditions.check(measurement)
                self._measurements.append(measurement)
                self._last = time.monotonic()
                if why:
                    self.stop(why)
                state.replace(state.WRITTEN, str(self._conditions.written))
        finally:
            self.stop("the server can't be measured any more", broken=True)

    def stop(self, why, broken=False):
        """Make the test stop, or fail if something is `broken`. The first reason counts."""
        if not self._why:
            self._why, self._broken = why, broken

    def check(self):
        """Raise Stopped, or another error, if the test can't go on."""
        if time.monotonic() - self._last > self._limits["measurement_s"]:
            self.stop(f"there was no measurement for {self._limits['measurement_s']} s", broken=True)
        if time.monotonic() > self._until:
            self.stop(f"it took more than {self._max_minutes} minutes")
        if self._why:
            raise (RuntimeError if self._broken else Stopped)(self._why)

    def wait(self, seconds):
        """Sleep, unless the test has to stop."""
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            self.check()
            time.sleep(0.05)

    def next(self):
        """The next measurement: what the server is like now."""
        seen = len(self._measurements)
        while len(self._measurements) == seen:
            self.wait(0.05)
        return self._measurements[-1]

    @property
    def written(self):
        """Bytes written to the disk since the test started."""
        return self._conditions.written - self._written_before

    def mark(self):
        """A moment to give to `since`."""
        return len(self._measurements), self.written

    def since(self, mark):
        """What the server did since then."""
        first, written = mark
        measured = self._measurements[first:] or self._measurements[-1:]

        def values(name):
            return [m[name] for m in measured if m[name] is not None]

        return {
            **{name: round(sum(values(name)) / len(values(name)), 3) for name in ("cpu_busy", "disk_busy", "memory_waiting")},
            "cpu_temp_c": max(values("cpu_temp_c"), default=None),
            "memory_available": min(values("memory_available")),
            "ssh_login_s": max(values("ssh_login_s"), default=None),
            "disk_written": self.written - written,
        }


class Run:
    def __init__(self, settings, results):
        self.settings = settings
        self.id = settings["id"]
        self.guard = Guard(settings)
        self._results = results
        self._load_container = None

    def save(self):
        self._results["written"] = self.guard.written
        state.save(self.settings, self._results)

    def result(self, test, result):
        """Add a test's result, a dict that may still change. `save` writes it to the disk."""
        self._results["results"][test] = result
        self.save()
        return result

    def command(self, *command, stdin="", finish=False):
        """Run a command and return its output. It is cut off when the test has to stop, or with `finish` only afterwards."""
        self.guard.check()
        with tempfile.TemporaryFile("w+") as given, tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
            given.write(stdin)
            given.seek(0)
            process = subprocess.Popen(command, stdin=given, stdout=out, stderr=err, text=True)
            try:
                while process.poll() is None:
                    if not finish:
                        self.guard.check()
                    time.sleep(0.05)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
            out.seek(0)
            err.seek(0)
            output = out.read()
            if process.returncode:
                raise RuntimeError(f"{' '.join(command)[:200]} failed ({process.returncode}): {err.read().strip()[-1000:]}")
        self.guard.check()
        return output

    def create(self, kind, name, make, keep=False, **details):
        """Create something that has to be gone after the test: make() does it. `kind` is one of created.KINDS,
        and `details` what its class needs. With `keep` it's gone only after `loadtest stop`, or when the next test starts."""
        created.create(kind, name, self.id, make, keep, **details)

    def remove(self, kind, name):
        """Remove something that `create` made, before the test ends."""
        self.guard.check()
        created.remove(kind, name)

    def launch(self, name, memory):
        """Launch a container with this memory cap. Returns a clock: the seconds since the launch began."""
        begin = []

        def make():
            begin.append(time.monotonic())
            self.command(
                "incus", "launch", self.settings["container"]["image"], name, "--ephemeral",
                "--config", f"{created.MARK}={self.id}", "--config", f"limits.memory={memory}",
                # Ubuntu 26.04's systemd needs it in a container.
                "--config", "security.nesting=true")

        self.create("container", name, make)
        return lambda: round(time.monotonic() - begin[0], 2)

    def load_container(self, packages, before=""):
        """The temporary container that makes the load, with these Ubuntu packages. Its name.

        All tests of a run share it: the first one launches it. `before` is a shell script to run before the installation.
        """
        if not self._load_container:
            name = f"loadtest-{self.id}"
            self.launch(name, self.settings["container"]["memory"])
            self.inside(name, "for try in $(seq 60); do getent hosts archive.ubuntu.com && exit; sleep 1; done; exit 1")
            self._load_container = name
        self.inside(self._load_container, f"{before}{INSTALL}{packages} >/dev/null")
        return self._load_container

    def inside(self, container, script, stdin="", finish=False):
        """Run a shell script in a container and return its output."""
        return self.command("incus", "exec", container, "--", "sh", "-ec", script, stdin=stdin, finish=finish)

    def ask_wsl(self, what, settings):
        """Let WSL do something, and return its answer. files/watch-run sees it at its next login and knows what to do."""
        # Twice, because one failure can be the Wi-Fi.
        for _ in range(2):
            state.WSL_ANSWER.unlink(missing_ok=True)
            state.replace(state.WSL_WANTED, f"{what} {json.dumps(settings)}\n")
            # Without WSL, a stop condition ends this.
            while not state.WSL_ANSWER.exists():
                self.guard.wait(0.5)
            if answer := state.WSL_ANSWER.read_text().strip():
                return json.loads(answer)
        raise RuntimeError(f"WSL could not do this: {what}")

    @contextlib.contextmanager
    def figure(self, result, what, where=""):
        """Measure one thing: `with run.figure(..) as figure: figure |= {"figure": .., "unit": .., "response_ms": {..}}`.

        It is added to result["figures"] together with what the server did meanwhile. `response_ms` is optional.
        The report compares figures with the same `what` and another `where`.
        """
        figure = {"what": what, "where": where}
        mark = self.guard.mark()
        yield figure
        figure["server"] = self.guard.since(mark)
        result["figures"].append(figure)
        self.save()

    def ramp(self, result, loads, step):
        """Raise the load until more load adds no more work.

        step(load) puts that much load on the server for settings["step_seconds"], and returns
        {"throughput": <work per second>, "response_ms": {<what>: {"average": .., "p95": ..}}}.
        The steps, the saturation point and what ran out are added to `result`.
        """
        result |= {"steps": [], "saturation": None}
        for load in loads:
            mark = self.guard.mark()
            result["steps"].append({"load": load, **step(load), "server": self.guard.since(mark)})
            result["saturation"] = saturation(result["steps"], self.settings["gain"])
            self.save()
            if is_saturated(result["steps"], self.settings["gain"]):
                break
