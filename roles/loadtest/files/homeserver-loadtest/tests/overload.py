"""The server's part of an overload: load past the saturation point, to see whether the guardrails hold.

settings["overload"] says what it consists of: one of `overloads` in roles/loadtest/defaults/main.yml. All of it stays
in containers that are launched like any other, or comes from WSL with a login of its own. WSL measures and judges
(files/overload), and says when the load may begin. The load has a fixed time, and nothing here needs WSL to end it.

What the write check wrote is kept until WSL has compared it: `loadtest stop` removes that.
"""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import mixed
import state

from tests import backup, containers, db, garage

GIB = 1024**3
# How a filesystem says that there is no more: the pool is full, or a quota is.
FULL = ("No space left on device", "Disk quota exceeded")
# Each part goes on until it is ended, and starts again what the kernel killed.
LOOPS = "for i in $(seq {loops}); do while :; do :; done & done"
MEMORY = """perl -e 'while (1) {{
  my $pid = fork;
  if (defined $pid && !$pid) {{ my $taken = ""; $taken .= "x" x 1048576 for 1..{memory_mib}; sleep 60 while 1 }}
  waitpid $pid, 0 if $pid;
  select undef, undef, undef, 0.1;
}}' &"""
PROCESSES = """perl -e 'my $count = 0; while (1) {{
  my $pid = $count < {processes} ? fork : undef;
  if (defined $pid && !$pid) {{ sleep 60 while 1 }}
  if ($pid) {{ $count++ }} else {{ select undef, undef, undef, 0.05 }}
}}' &"""
# Many small writes that have to be on the disk at once, and one large file that is written and read past the cache.
WRITERS = """for i in $(seq {writers}); do
  while :; do dd if=/dev/urandom of=/root/small-$i bs=4k count=256 oflag=dsync conv=notrunc 2>/dev/null || sleep 1; done &
done
while :; do
  dd if=/dev/zero of=/root/large bs=1M count=256 oflag=direct conv=notrunc 2>/dev/null || sleep 1
  dd if=/root/large of=/dev/null bs=1M iflag=direct 2>/dev/null || sleep 1
done &"""
PARTS = {"loops": LOOPS, "memory_mib": MEMORY, "processes": PROCESSES, "writers": WRITERS}


class Overload:
    def __init__(self, run):
        self.run = run
        self.settings = run.settings["overload"]
        self.seconds = self.settings["seconds"]
        # What the load ran into, and how often. That is what an overload is for, so it doesn't end it.
        self.noticed = {}
        self._lock = threading.Lock()
        self._until = None
        self.result = run.result("overload", {
            "title": f"Overload: {self.settings['name']}", "overload": self.settings, "containers": 0, "noticed": self.noticed, "server": None})

    def notice(self, what):
        with self._lock:
            self.noticed[what] = self.noticed.get(what, 0) + 1

    def left(self):
        """Seconds until the load has to end."""
        return self._until - time.monotonic()

    # --- Before it begins

    def prepare(self):
        """Create what the load needs. The parts of the load, each a function for a thread of its own."""
        wanted = self.settings.get("containers", 0)
        names = []
        while len(names) < wanted and (name := self._launch()):
            names.append(name)
        self.result["containers"] = len(names)
        if wanted and not names:
            raise RuntimeError(containers.NO_ROOM)
        if len(names) < wanted:
            self.notice(f"The container total had room for {len(names)} of the {wanted} containers")

        parts = []
        script = "\n".join(part.format(**self.settings) for setting, part in PARTS.items() if self.settings.get(setting))
        for name in names:
            if script:
                self._give(name, script)
                parts.append(lambda name=name: self._load(name, script))
            if self.settings.get("fill_gib"):
                parts.append(lambda name=name: self._fill(name))
        if self.settings.get("services"):
            loads = mixed.loads(self.run)
            parts += [lambda part=part: self._service(part, loads[part]) for part in mixed.DB + mixed.GARAGE]
        parts += [self._launch_and_delete] * self.settings.get("launches", 0)
        if self.settings.get("backup"):
            db.wait_for_archive(self.run)
            parts.append(self._backup)
        return parts

    def _launch(self):
        """Launch a container with the default memory cap. Its name, or None if it doesn't fit."""
        name = f"loadtest-{self.run.id}-{next(containers.number)}"
        try:
            self.run.launch(name, f"{self.run.settings['containers']['memory_mib']}MiB")
        except RuntimeError as error:
            if containers.REFUSED in str(error):
                return None
            raise
        return name

    def hand_over(self):
        """Give WSL its logins, and wait until it says that it measures."""
        def logins(*which):
            return {"db": db.login(self.run, *which), "garage": garage.scratch(self.run, *which).login()}

        # This one is kept: see db.login.
        handed_over = {"id": self.run.id, "check": logins("-check", True)}
        if self.settings.get("from_wsl"):
            # The same as for `services`.
            handed_over["load"] = logins()
        state.OVERLOAD_BEGIN.unlink(missing_ok=True)
        state.replace(state.OVERLOAD, json.dumps(handed_over))
        until = time.monotonic() + self.settings["begin_s"]
        while not state.OVERLOAD_BEGIN.exists():
            if time.monotonic() > until:
                raise RuntimeError(f"WSL didn't say that it was ready within {self.settings['begin_s']} s")
            self.run.guard.wait(0.2)

    # --- The parts of the load

    def _give(self, name, script):
        self.run.inside(name, "cat >/root/load", stdin=f"{script}\nwait\n")

    def _load(self, name, script):
        """The load in one container. `timeout` ends everything in it.

        At the memory cap, the kernel sometimes kills the container's own systemd, and with it the whole container. The
        load then goes on in a new one.
        """
        while name:
            seconds = max(1, round(self.left()))
            try:
                self.run.inside(name, f"""
                    status=0
                    timeout --kill-after=5 {seconds} sh /root/load || status=$?
                    case $status in 124 | 137) ;; *) echo "The load ended by itself ($status)" >&2; exit 1 ;; esac""")
                return
            except RuntimeError:
                if self._is_there(name):
                    raise
            self.notice("A whole container stopped under its load")
            # Not worth a launch any more.
            if self.left() < 5:
                return
            if name := self._launch():
                self._give(name, script)
            else:
                self.notice("There was no room to launch it again")

    def _is_there(self, name):
        return name in [i["name"] for i in json.loads(self.run.command("incus", "list", "--format=json")) if i["status"] == "Running"]

    def _fill(self, name):
        """Take disk space until there is no more to get. It's only reserved, so nothing is written to the disk.

        The Incus pool is shared with db and garage, so it isn't filled completely: this stops where the stop condition for
        the host's own filesystem would.
        """
        step, keep = self.settings["fill_gib"], self.run.settings["limits"]["disk_free_gib"]
        taken = 0
        while self.left() > 0:
            free = int(self.run.inside(name, "df --output=avail --block-size=1 / | tail -n 1")) // GIB
            if free - step < keep:
                self.notice(f"Nothing stopped a container from taking {taken} GiB of disk space. "
                            f"This test did, with {free} GiB left in the Incus pool")
                return
            try:
                self.run.inside(name, f"fallocate --length {step}GiB /root/fill-{taken}")
            except RuntimeError as error:
                if why := next((why for why in FULL if why in str(error)), None):
                    self.notice(f"A container was refused more disk space after {taken} GiB: {why}")
                    return
                raise
            taken += step

    def _service(self, part, load):
        """Load on db or garage, again after an error."""
        while (left := self.left()) > 0:
            try:
                load(max(1, min(30, round(left))))
            except RuntimeError as error:
                self.notice(f"{'db' if part == 'db' else 'garage'}: {str(error).splitlines()[-1][-200:]}")
                self.run.guard.wait(1)

    def _launch_and_delete(self):
        # Several threads do this. That is all right for Run.create, but not for Run.remove, so the names stay on the list
        # of what was created. The clean-up finds that they are gone.
        while self.left() > 0:
            name = self._launch()
            if name:
                self.run.command("incus", "delete", "--force", name)
            else:
                self.notice("Incus refused a container that doesn't fit in the container total")
                self.run.guard.wait(1)

    def _backup(self):
        """The nightly backup's own service. It's part of the overload, so that lasts until the backup is done."""
        backup.note_under_load()
        why = backup.make_backup(self.run)
        self.notice(f"The backup FAILED: {why.splitlines()[-1]}" if why else "The backup finished")

    # --- All of it

    def put_on(self, parts):
        mark = self.run.guard.mark()
        self._until = time.monotonic() + self.seconds
        with ThreadPoolExecutor(max(1, len(parts))) as pool:
            running = [pool.submit(part) for part in parts]
            # What WSL does takes as long, and what has reached its end early stays as it is.
            self.run.guard.wait(self.seconds)
        for part in running:
            part.result()
        self.result["server"] = self.run.guard.since(mark)
        self.run.save()


def run(run):
    overload = Overload(run)
    parts = overload.prepare()
    overload.hand_over()
    overload.put_on(parts)
