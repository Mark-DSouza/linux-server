"""A session, from WSL: put one overload after another on the server, measure, end each, and judge.

The server runs its own part (homeserver-loadtest/tests/overload.py): it makes the logins, puts on the load, stops it
when the laptop is in danger or the time is up, and removes everything. So an overload also ends if WSL goes away.
`Overload.finish` picks up where a session was cut off.
"""

import contextlib
import fcntl
import os
import shutil
import signal
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import records
import verdict
from from_wsl import Load
from server import CLEAN_UP, LOADTEST, NoAnswerError, Server, last_line, probe
from writes import Db, Garage, Writer

SERVER_ENDED_IT = "the server ended it"


class SessionError(Exception):
    """The session can't go on, and why."""


def current(sessions):
    """The folder of the overload that runs, or that was cut off, or None."""
    link = sessions / "current"
    return link.resolve() if (link / "overload.json").exists() else None


@contextlib.contextmanager
def lock(sessions, seconds=0):
    """One process at a time works on a session. False if another one still does after so many seconds."""
    sessions.mkdir(parents=True, exist_ok=True, mode=0o700)
    until = time.monotonic() + seconds
    with (sessions / "lock").open("w") as file:
        while True:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if time.monotonic() >= until:
                    yield False
                    return
                time.sleep(0.2)
            else:
                yield True
                return


def playbook():
    """The process ID of the outermost ansible-playbook above this process, or None.

    Ansible runs this in a session of its own, so it would go on when the terminal is closed. The others are its workers.
    """
    found, process = None, os.getppid()
    while process > 1:
        try:
            arguments = Path(f"/proc/{process}/cmdline").read_bytes().split(b"\0")[:2]
            status = Path(f"/proc/{process}/stat").read_text()
        except OSError:
            break
        if any(argument.endswith(b"ansible-playbook") for argument in arguments):
            found = process
        # The name before it can hold anything.
        process = int(status.rpartition(")")[2].split()[1])
    return found


class Stop:
    """Whether the session has to stop: somebody said so, or the playbook that started it is gone."""

    def __init__(self, sessions):
        self.file = sessions / "stop"
        self._playbook = playbook()

    def why(self):
        if self.file.exists():
            return "it was told to stop"
        if self._playbook and not Path(f"/proc/{self._playbook}").exists():
            return "ansible-playbook is gone"
        return None


class Overload:
    def __init__(self, folder):
        self.folder = folder
        self.settings = records.load(folder / "overload.json")
        self.server = Server(self.settings["server"])
        self._stop = threading.Event()
        self._end_load = threading.Event()
        self._threads = []
        self._load = None
        logins = records.load(folder / "check.json")
        self.writers = [
            Writer(service, folder, self._stop, self.settings["write_every_s"])
            for service in (Db(self.settings["id"], logins["db"], self.settings["psql"]), Garage(self.settings["id"], logins["garage"]))]

    @classmethod
    def create(cls, settings, name, stop):
        """Start the overload on the server, and wait until it has made the logins. The overload and the logins for its load."""
        server = Server(settings["server"])
        what = settings["overloads"][name]
        if why := server.loadtest("start", server_settings(settings, name)):
            raise SessionError(f"The server refuses: {why}")
        until = time.monotonic() + settings["prepare_s"]
        while not (logins := server.logins(settings["prepare_s"])):
            if server.load_is_over():
                raise SessionError("It ended on the server before it began. See there: journalctl -u homeserver-loadtest")
            if why := stop.why():
                raise SessionError(why)
            if time.monotonic() > until:
                raise SessionError(f"The server didn't make the logins within {settings['prepare_s']} s")
            time.sleep(min(2, settings["prepare_s"] / 10))
        sessions = Path(settings["sessions"])
        folder = sessions / logins["id"]
        folder.mkdir(mode=0o700)
        # Before anything can go wrong, so that `stop` finds it.
        records.save(folder / "check.json", logins["check"])
        shared = {key: value for key, value in settings.items() if key not in ("overloads", "loadtest")}
        records.save(folder / "overload.json", shared | {
            "id": logins["id"], "name": name, "overload": what, "started": time.time(), "until": time.time() + what["minutes"] * 60,
            "ended": None, "why": "", "boot_id": ""})
        link = sessions / "current.new"
        link.unlink(missing_ok=True)
        link.symlink_to(folder.name)
        link.replace(sessions / "current")
        return cls(folder), logins.get("load")

    def update(self, **changes):
        self.settings |= changes
        records.save(self.folder / "overload.json", self.settings)

    def say(self, text):
        say(self.folder.parent, f"{self.settings['name']}: {text}")

    # --- Measuring

    def measure(self):
        """Start the SSH probe and the write check, unless they run."""
        if self._threads:
            return
        jobs = [(probe, [self.server, self.folder / "logins.jsonl", self._stop, self.settings["probe_every_s"]]),
                *((writer.run, []) for writer in self.writers)]
        self._threads = [threading.Thread(target=job, args=arguments, daemon=True) for job, arguments in jobs]
        for thread in self._threads:
            thread.start()

    def _stop_measuring(self):
        """Returns when the last login and writes have their answer."""
        self._stop.set()
        for thread in self._threads:
            thread.join()

    def last_boot_id(self):
        return next((login["boot_id"] for login in reversed(records.lines(self.folder / "logins.jsonl")) if login["ok"]), "")

    # --- The load

    def begin(self, logins):
        """Show that everything can be measured, and then let the load begin."""
        for writer in self.writers:
            writer.service.prepare()
        self.measure()
        until = time.monotonic() + 60
        while not (self.last_boot_id() and all(writer.confirmed_at for writer in self.writers)):
            if time.monotonic() > until:
                why = "; ".join(f"{writer.service.name}: {writer.why}" for writer in self.writers if not writer.confirmed_at)
                raise SessionError(f"The server can't be measured, so there is no load. {why or 'No SSH login worked'}")
            time.sleep(0.1)
        self.update(started=time.time(), boot_id=self.last_boot_id())
        self.server.begin()
        what = self.settings["overload"]
        if what.get("from_wsl"):
            self._load = Load(what["from_wsl"], logins, self.settings["psql"], what["seconds"], self._end_load)
            self._load.start()
        self.say(f"the load is on, for {what['seconds']} s")

    def wait(self, stop):
        """Until the load is over, and why it is."""
        asked = time.monotonic()
        while True:
            if why := stop.why():
                return why
            if self.last_boot_id() != self.settings["boot_id"]:
                return "the server restarted"
            if time.time() > self.settings["until"]:
                return "the time was up"
            if time.monotonic() - asked > self.settings["probe_every_s"]:
                asked = time.monotonic()
                # A server that doesn't answer is what an overload may lead to.
                with contextlib.suppress(NoAnswerError):
                    if self.server.load_is_over():
                        return SERVER_ENDED_IT
            time.sleep(0.2)

    # --- The end

    def finish(self, why):
        """End the load, wait until the server has recovered, compare the writes and judge. The verdict."""
        self._end_load.set()
        if not self.settings["ended"]:
            self.update(ended=time.time(), why=why)
            self.say(f"the load is over: {why}")
        self.measure()
        patience = self.settings["recovery_wait_s"]
        # Meanwhile, because the server has to recover while it cleans up.
        end = threading.Thread(target=self._end_on_the_server, args=[patience], daemon=True)
        end.start()
        self._wait_until_healthy(patience)
        end.join()
        self._stop_measuring()
        if self._load:
            self._load.join()
            records.save(self.folder / "wsl.json", {"done": self._load.done, "noticed": self._load.noticed})

        pause = min(10, patience / 10)
        records.save(self.folder / "writes.json", {writer.service.name: writer.compare(pause) for writer in self.writers})
        left = self._clean_up(patience)
        with contextlib.suppress(NoAnswerError):
            if measured := self.server.results(self.settings["id"]):
                if measured["outcome"] != "finished" and why == SERVER_ENDED_IT:
                    self.update(why=measured["why"])
                records.save(self.folder / "server.json", measured)
        records.save(self.folder / "server.json", (records.load(self.folder / "server.json") or {}) | {"left_behind": left})
        judged = verdict.write(self.folder)
        self._publish()
        self.say(f"verdict: {judged['verdict']}")
        if not left:
            # The logins in it don't work any more.
            (self.folder / "check.json").unlink(missing_ok=True)
            (self.folder.parent / "current").unlink(missing_ok=True)
        return judged

    def _end_on_the_server(self, patience):
        """Returns after the server's clean-up, which keeps the write check's data."""
        try:
            self.server.keep_asking("systemctl stop homeserver-loadtest", patience, CLEAN_UP)
        except NoAnswerError as error:
            self.say(f"the server can't be told that the load is over: {error}")

    def _health(self):
        """Why the server isn't healthy, or None if it is."""
        try:
            health = self.server.health()
        except NoAnswerError as error:
            return str(error)
        records.save(self.folder / "health.json", health)
        if health["stale"]:
            return "its health is not known"
        if health["ongoing"]:
            return "; ".join(problem["text"] for problem in health["problems"] if not problem["over"])
        for writer in self.writers:
            if writer.confirmed_at < self.settings["ended"]:
                return f"{writer.service.name} doesn't work: {writer.why or 'no write yet'}"
        return None

    def _wait_until_healthy(self, patience):
        path = self.folder / "recovery.jsonl"
        while not any(check["healthy"] for check in records.lines(path)):
            why = self._health()
            at = time.time()
            records.append(path, {"at": round(at, 2), "healthy": why is None, "why": why or ""})
            waited = at - self.settings["ended"]
            if why is None:
                self.say(f"the server is healthy, {waited:.0f} s after the load")
            elif waited > patience:
                self.say(f"the server is still not healthy {waited:.0f} s after the load: {why}")
                return
            else:
                time.sleep(min(5, patience / 20))

    def _clean_up(self, patience):
        """Remove the write check's data too. What is left on the server, and why."""
        try:
            status, out = self.server.keep_asking(f"{LOADTEST} stop", min(patience, 60), CLEAN_UP)
        except NoAnswerError as error:
            return {"everything": f"the server could not be reached ({error})"}
        left = dict(line.removeprefix("NOT removed: ").split(": ", 1) for line in out.splitlines() if line.startswith("NOT removed: "))
        return left or ({"something": last_line(out)} if status else {})

    def _publish(self):
        """Copy the verdict to the repo's results."""
        name = f"{datetime.fromtimestamp(self.settings['started'], UTC):%Y-%m-%d-%H%M%S}-overload-{self.settings['name']}"
        results = Path(self.settings["results"])
        results.mkdir(parents=True, exist_ok=True)
        for kind in ("md", "json"):
            shutil.copy(self.folder / f"verdict.{kind}", results / f"{name}.{kind}")
        self.say(f"results: {results / name}.md")


# --- A session

def say(sessions, text):
    line = f"{datetime.now(UTC):%H:%M:%S} {text}"
    with (sessions / "log").open("a") as file:
        file.write(line + "\n")
    # Whoever started this may be gone.
    with contextlib.suppress(OSError):
        print(line, flush=True)


def server_settings(settings, name, **changes):
    """What the load test program on the server gets for this overload."""
    what = settings["overloads"][name] | {"name": name, "begin_s": settings["begin_s"]}
    # What an overload tests doesn't stop it. The conditions that protect the laptop do.
    return settings["loadtest"] | {"tests": ["overload"], "ignore": ["ssh", "memory"], "max_minutes": what["minutes"], "overload": what} | changes


def refuse(settings):
    """Raise SessionError if this is a bad moment for a session."""
    server = Server(settings["server"])
    health = server.health()
    if not health["ok"]:
        problems = "".join(f"\n  - {problem['text']}" for problem in health["problems"]) or " its health is not known"
        raise SessionError(f"The health line reports a problem, so there is no session:{problems}\n"
                           "Solve it first. What is over has to be acknowledged: homeserver-health ack")
    # The whole session has to fit in before the nightly backup.
    minutes = sum(what["minutes"] for what in settings["overloads"].values())
    for name, what in settings["overloads"].items():
        # All of them are alike for the server, except one that makes a backup.
        if (what.get("backup") or name == next(iter(settings["overloads"]))) and (
                why := server.loadtest("check", server_settings(settings, name, max_minutes=minutes))):
            raise SessionError(f"The server refuses: {why}")


def may_go_on(judged):
    """Why no other overload may follow this one, or None."""
    if judged["left_behind"]:
        return "something is left on the server"
    if judged["restarted"]:
        return "the server restarted"
    if judged["recovery_s"] is None:
        return "the server has not recovered"
    return None


def run(settings):
    """All overloads of a session, one after another. The exit status."""
    sessions = Path(settings["sessions"])
    with lock(sessions) as mine:
        if not mine or current(sessions):
            raise SessionError("Another session is running, or was cut off. End it with: ansible-playbook overload.yml --tags stop")
        (sessions / "stop").unlink(missing_ok=True)
        (sessions / "log").write_text("")
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(number, lambda *_: (sessions / "stop").touch())
        stop = Stop(sessions)
        refuse(settings)
        started = time.time()
        verdicts, not_run, why_not = [], {}, None
        for name in settings["overloads"]:
            if why_not := why_not or stop.why():
                not_run[name] = why_not
                continue
            say(sessions, f"{name}: preparing")
            try:
                overload, logins = Overload.create(settings, name, stop)
            except (SessionError, NoAnswerError) as error:
                say(sessions, f"{name}: {error}")
                not_run[name] = why_not = str(error)
                # It may have started all the same.
                with contextlib.suppress(NoAnswerError):
                    Server(settings["server"]).keep_asking(f"{LOADTEST} stop", 60, CLEAN_UP)
                continue
            try:
                overload.begin(logins)
                why = overload.wait(stop)
            except Exception as error:  # noqa: BLE001 - whatever it is, the server still has to be cleaned up
                why = f"it could not go on: {error}"
            verdicts.append(overload.finish(why))
            why_not = may_go_on(verdicts[-1])
        text = "\n".join(verdict.summary(verdicts, not_run)) + "\n"
        results = Path(settings["results"])
        results.mkdir(parents=True, exist_ok=True)
        records.save(results / f"{datetime.fromtimestamp(started, UTC):%Y-%m-%d-%H%M%S}-overloads.md", text)
        print(f"\n{text}")
        return status(verdicts, not_run)


def status(verdicts, not_run):
    found = {judged["verdict"] for judged in verdicts}
    if any(judged["left_behind"] for judged in verdicts):
        return 3
    return 1 if "fail" in found else 2 if "undecided" in found or not_run else 0


def stop(sessions, address, seconds):
    """End the session, whatever state it is in. Whether nothing is left on the server."""
    with lock(sessions) as nobody:
        running = not nobody
    if running:
        # First what this machine does to the server.
        (sessions / "stop").touch()
    server = Server(address)
    try:
        # Without waiting for the clean-up, so that it's soon clear whether the server listens.
        server.keep_asking("systemctl stop --no-block homeserver-loadtest", seconds, 30)
    except NoAnswerError as error:
        raise SessionError(
            f"The server could NOT be reached for {seconds} s ({error}). The load from this machine has stopped. What runs on the "
            "server ends by itself when its time is up. Try again, or go to the laptop.") from error
    print("The server was told to stop the load.", flush=True)
    # The session's own process does the rest, if it's still there.
    with lock(sessions, 60 * 60) as mine:
        if not mine:
            raise SessionError(f"The session doesn't end. See {sessions / 'log'}")
        if folder := current(sessions):
            judged = Overload(folder).finish("the session was cut off")
            print(f"\n{(folder / 'verdict.md').read_text()}")
            return not judged["left_behind"]
        status, out = server.keep_asking(f"[ ! -e {LOADTEST} ] || {LOADTEST} stop", seconds, CLEAN_UP)
        print(out.strip())
        return status == 0
