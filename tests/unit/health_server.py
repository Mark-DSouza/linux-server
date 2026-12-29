"""A made-up server for test_health.py and test_health_events.py, checked by roles/health/files/homeserver-health.py.

The commands that tell the server's state (systemctl, journalctl, df, incus and, in
db, pgbackrest) are fakes that print what the test has set, and hang or fail if it
says so. The lines of the kernel, logind and journald have the form that they have
on the laptop. tests/integration/health does it with real failures.
"""

import json
import os
import re
import subprocess
import sys
import time

from render import REPO

SCRIPT = REPO / "roles/health/files/homeserver-health.py"
LOGIN = REPO / "roles/health/files/login-message.sh"
HOUR = 3600
CONFIG = {
    "disk_percent": 85,
    "valid_minutes": 15,
    "containers": [{"name": "db", "service": "postgresql@*.service"}, {"name": "garage", "service": "garage.service"}],
    "start_seconds": 0,
    "backup": {"container": "db", "unit": "pgbackrest-backup.service", "stanza": "main", "max_age_hours": 26},
}
STOPPED = "d93fb3c9c24d451a97cea615ce59c00b"  # MESSAGE_ID of journald's last words, "Journal stopped"
MAIN = {"db": "postgresql@18-main.service", "garage": "garage.service"}
SHUTDOWN = "98268866d1d54a499c4e98921d93bc40"  # of logind's "System is rebooting."

# Every fake. The files <command>.hangs and <command>.fails in its directory make it do that.
FAKE = """#!/bin/bash
cd "@PLACE@"
echo "$*" >>@NAME@.calls
[ ! -e @NAME@.hangs ] || exec sleep 60
[ ! -e @NAME@.fails ] || { echo "@NAME@: made-up failure" >&2; exit 1; }
misused() { echo "@NAME@ $*" >>"@ROOT@/misused"; exit 64; }
@SCRIPT@
"""
# The files `failed` and, for a container's main service, `main` have a line for each unit: name, ActiveState,
# SubState, Result, time and job. What isn't there gets the answer that systemd has for it. `main.next` replaces
# `main` once that has been shown.
SYSTEMCTL = """
case $1 in
  list-units)
    [ "$*" = "list-units --all --state=failed,auto-restart --plain --no-legend --no-pager" ] || misused "$@"
    while read -r unit active sub _; do
      case $sub in failed | auto-restart) echo "$unit loaded $active $sub A made-up service" ;; esac
    done < <(cat failed main) ;;
  show)
    [ "$2 $3 $4" = "--timestamp=unix --property=Id,ActiveState,SubState,Result,StateChangeTimestamp,Job --" ] || misused "$@"
    for unit in "${@:5}"; do
      found=
      while read -r name active sub result when job; do
        [[ $name == $unit ]] || continue
        found=yes
        printf '%s\\n' "Id=$name" "ActiveState=$active" "SubState=$sub" "Result=$result" "StateChangeTimestamp=${when:+@}$when" "Job=$job" ""
      done < <(cat failed main)
      [ -n "$found" ] || [[ $unit == *"*"* ]] \\
        || printf '%s\\n' "Id=$unit" ActiveState=inactive SubState=dead Result=success StateChangeTimestamp= Job= ""
    done
    [ ! -e main.next ] || mv main.next main ;;
  *) misused "$@" ;;
esac
"""
# The journal is a file of JSON lines. A cursor is the number of a line.
JOURNALCTL = f"""exec {sys.executable} -I -S -c '""" + r"""
import json, re, sys
arguments = sys.argv[1:]
entries = [json.loads(line) for line in open("journal")]
boots = list(dict.fromkeys(e["_BOOT_ID"] for e in entries))
if "--list-boots" in arguments:
    times = {b: [int(e["__REALTIME_TIMESTAMP"]) for e in entries if e["_BOOT_ID"] == b] for b in boots}
    print(json.dumps([{"index": i + 1 - len(boots), "boot_id": b, "first_entry": min(times[b]), "last_entry": max(times[b])}
                      for i, b in enumerate(boots)]))
    sys.exit()
last, after, pattern, cursor, found = 0, -1, "", False, list(enumerate(entries))
for a in arguments:
    name, _, value = a.partition("=")
    if name in ("--quiet", "--no-pager", "--output"): pass
    elif name == "--show-cursor": cursor = True
    elif name == "--boot": found = [f for f in found if f[1]["_BOOT_ID"] == value]
    elif name == "--lines": last = int(value)
    elif name == "--after-cursor": after = int(value)
    elif name == "--grep": pattern = value
    elif re.fullmatch("[A-Z_]+", name): found = [f for f in found if f[1].get(name) == value]
    else: sys.exit("unknown argument " + a)
seen = [f for f in found if f[0] > after]
text = lambda message: message if isinstance(message, str) else bytes(message).decode()
matching = [f for f in seen if re.search(pattern, text(f[1]["MESSAGE"]))]
for number, entry in matching[-last:]:
    print(json.dumps(entry))
if cursor and found:
    print("-- cursor:", seen[-1][0] if seen else after)
sys.exit(0 if matching or not pattern else 1)
' "$@"
"""
INCUS = """
case "$1 $2 $3" in
  "list --format=csv --columns=ns") cat containers ;;
  "exec "*" --") grep -q "^$2,RUNNING" containers || { echo "Error: Instance is not running" >&2; exit 1; }
    PATH="@ROOT@/$2:$PATH" exec "${@:4}" ;;
  *) misused "$@" ;;
esac
"""
RUNUSER = """[ "$1 $2 $3" = "-u postgres --" ] || misused "$@"; exec "${@:4}" """
PGBACKREST = """[ "$*" = "--stanza=main --output=json info" ] || misused "$@"; cat info"""


class Server:
    """A healthy server, up for a day after a planned reboot."""

    def __init__(self, root):
        self.root = root
        self.now = int(time.time())
        for place, commands in {
            "host": {"systemctl": SYSTEMCTL, "journalctl": JOURNALCTL, "df": "cat disks", "incus": INCUS},
            "db": {"systemctl": SYSTEMCTL, "runuser": RUNUSER, "pgbackrest": PGBACKREST},
            "garage": {"systemctl": SYSTEMCTL},
        }.items():
            for name, script in commands.items():
                values = {"@SCRIPT@": script, "@PLACE@": str(root / place), "@NAME@": name, "@ROOT@": str(root)}
                text = FAKE
                for key, value in values.items():
                    text = text.replace(key, value)
                self.write(f"{place}/{name}", text)
                (root / place / name).chmod(0o755)
            self.write(f"{place}/failed", "")
            self.write(f"{place}/main", "")
        for place in MAIN:
            self.main(place)
        self.journal = []
        self.boot("boot1", self.now - 30 * HOUR)
        self.log("System is rebooting.", self.now - 24 * HOUR - 90, MESSAGE_ID=SHUTDOWN)
        self.log("Journal stopped", self.now - 24 * HOUR - 60, MESSAGE_ID=STOPPED)
        self.boot("boot2", self.now - 24 * HOUR)
        self.containers(db="RUNNING", garage="RUNNING")
        self.backups(self.now - 2 * HOUR)
        self.disks(("/dev/mapper/root", 3, "/"))
        self.configure()
        self.write("etc/update-motd.d/99-homeserver-health", LOGIN.read_text())
        (root / "etc/update-motd.d/99-homeserver-health").chmod(0o755)

    def write(self, path, text):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def configure(self, **settings):
        self.write("etc/homeserver-health.json", json.dumps(CONFIG | settings))

    def boot(self, name, when):
        self.booted = name
        self.write("proc/sys/kernel/random/boot_id", f"{name}\n")
        self.write("proc/uptime", f"{self.now - when}.12 30000.00\n")
        self.log("Linux version 7.0.0", when, _TRANSPORT="kernel")

    def log(self, message, when, **fields):
        if not message.isprintable():
            message = list(message.encode())  # as journalctl has it
        self.journal.append({"_BOOT_ID": self.booted, "__REALTIME_TIMESTAMP": str(when * 10**6), "MESSAGE": message} | fields)
        self.write("host/journal", "".join(json.dumps(entry) + "\n" for entry in self.journal))

    def containers(self, **states):
        self.write("host/containers", "".join(f"{name},{state}\n" for name, state in states.items()))

    def backups(self, *stops, code=0):
        self.write("db/info", json.dumps([{
            "name": "main", "status": {"code": code, "message": "made up"},
            "backup": [{"label": str(stop), "timestamp": {"start": stop - 7, "stop": stop}} for stop in stops]}]))

    def disks(self, *disks):
        self.write("host/disks", "Filesystem 1024-blocks Used Available Capacity Mounted on\n" + "".join(
            f"{device} 100000000 {percent}000000 {100 - percent}000000 {percent}% {mount}\n" for device, percent, mount in disks))

    def fail(self, place, unit, when, *, sub="failed", result="exit-code"):
        with (self.root / place / "failed").open("a") as file:
            file.write(f"{unit} {'failed' if sub == 'failed' else 'activating'} {sub} {result} {when}\n")

    def main(self, place, state="active", sub="running", *, since=None, job="", result="success", then=False):
        """The state of a container's main service, from now on or, with `then`, once it has been looked at."""
        since = self.now - 24 * HOUR if since is None else since
        self.write(f"{place}/main{'.next' if then else ''}", f"{MAIN[place]} {state} {sub} {result} {since} {job}\n")

    def repair(self, place):
        self.write(f"{place}/failed", "")

    def run(self, *command):
        env = os.environ | {"HEALTH_ROOT": str(self.root), "TZ": "UTC", "PATH": f"{self.root / 'host'}:{os.environ['PATH']}"}
        result = subprocess.run([*map(str, command)], env=env, text=True, check=False, capture_output=True, timeout=50)
        assert not (self.root / "misused").exists(), (self.root / "misused").read_text()
        return result

    def health(self, *arguments):
        return self.run(sys.executable, SCRIPT, *arguments)

    def check(self):
        result = self.health("check")
        assert (result.returncode, result.stderr) == (0, "")

    def login(self):
        """What a login says, line by line."""
        result = self.run("sh", LOGIN)
        assert (result.returncode, result.stderr) == (0, "")
        return [line.strip() for line in result.stdout.splitlines() if line]

    def problems(self):
        """Check, and return the problems that a login then lists."""
        self.check()
        return [line.removeprefix("- ") for line in self.login() if line.startswith("- ")]

    @property
    def json(self):
        return json.loads(self.health("--json").stdout)


def clock(when):
    """As the messages have it, such as 28 Dec 02:30 UTC."""
    return re.sub("^0", "", time.strftime("%d %b %H:%M UTC", time.gmtime(when)))


def without_time(problems):
    return [re.sub(r", (since|last) \d+ \w+ \d\d:\d\d UTC", "", problem) for problem in problems]


POSTGRES = "/lxc.payload.db/system.slice/system-postgresql.slice/postgresql@18-main.service"


def kill(server, when, name, group, *, limit, pid=4242, uid=1000450, context=True):
    """The kernel's lines for one killed process (mm/oom_kill.c, Linux 7.0). `limit`: the group whose cap was reached, or None."""
    if context:
        reached = f"oom_memcg={limit}" if limit else "global_oom"
        server.log(f"oom-kill:constraint=CONSTRAINT_{'MEMCG' if limit else 'NONE'},nodemask=(null),cpuset=/,mems_allowed=0,"
                   f"{reached},task_memcg={group},task={name},pid={pid},uid={uid}", when, _TRANSPORT="kernel")
    server.log(f"{'Memory cgroup out' if limit else 'Out'} of memory: Killed process {pid} ({name}) total-vm:812345kB, anon-rss:498000kB, "
               f"file-rss:0kB, shmem-rss:12000kB, UID:{uid} pgtables:1200kB oom_score_adj:0", when, _TRANSPORT="kernel")
