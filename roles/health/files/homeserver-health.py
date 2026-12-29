#!/usr/bin/python3
"""Managed by Ansible (health role).

  homeserver-health                  print the last result, as a login does
  homeserver-health --json           the same for programs
  homeserver-health check [--json]   look at the server now, save the result and print it
  homeserver-health ack              acknowledge what is over, so that logins stop showing it

A check runs in the background every few minutes (homeserver-health.timer). README,
"Health line", says what it looks at.
"""

import contextlib
import fcntl
import fnmatch
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# The tests put a made-up server here.
ROOT = Path(os.environ.get("HEALTH_ROOT", "/"))
CONFIG = ROOT / "etc/homeserver-health.json"
# In memory, so a login doesn't wait for a busy disk.
RESULT = ROOT / "run/homeserver-health"
LOGIN = ROOT / "etc/update-motd.d/99-homeserver-health"
PANICS = ROOT / "var/lib/systemd/pstore"
WATCHDOG = ROOT / "sys/class/watchdog/watchdog0/bootstatus"
BOOT = ROOT / "proc/sys/kernel/random/boot_id"
STATE = ROOT / "var/lib/homeserver-health/state.json"
# For all commands together, so a check always ends well before the next one.
TIME_FOR_A_CHECK = 120
MOST_LINES = 10
DAY = 24 * 3600
NOT_DISKS = ["tmpfs", "devtmpfs", "squashfs", "overlay", "efivarfs"]
# pgBackRest's status codes for a repository without a backup.
NO_BACKUP = [1, 2, 3]

# Prints the properties of each failed unit, and of the unit or pattern $1. One that
# fails over and over isn't `failed` while it waits for its next start. Unit names have
# no spaces.
UNITS = """
set -f
units=$(systemctl list-units --all --state=failed,auto-restart --plain --no-legend --no-pager) || exit 1
units=$(printf '%s\\n' "$units" | cut -d' ' -f1)
[ -z "$units$1" ] || systemctl show --timestamp=unix --property=Id,ActiveState,SubState,Result,StateChangeTimestamp,Job -- $units $1
"""
# Of a unit that does its work.
RUNNING = ("active", "reloading", "refreshing")


# The kernel's two lines for a process that it kills for lack of memory (mm/oom_kill.c).
# The first is left out when there are many at once. Names in them can hold anything.
OUT_OF_MEMORY = re.compile(
    r"oom-kill:constraint=.*?,(?:oom_memcg=(?P<limit>/.*)|global_oom),task_memcg=(?P<group>/.*),task=.*,pid=(?P<pid>\d+),uid=\d+\s*", re.DOTALL)
KILLED = re.compile(r"(?P<why>.*?): Killed process (?P<pid>\d+) \((?P<name>.*)\) total-vm:.* UID:(?P<uid>\d+) .*", re.DOTALL)
CONTAINER = re.compile(r"/lxc\.payload\.(?P<name>[^/]+)(?P<rest>/.*)?", re.DOTALL)
FIRST_CONTAINER_UID = 1000000
MOST_NAMES = 5
SERVER_FULL = "the whole server ran out of memory"

# MESSAGE_IDs in the journal: journald's very last words in an orderly shutdown, and
# logind's when someone asks for one.
JOURNAL_STOPPED = "d93fb3c9c24d451a97cea615ce59c00b"
SHUTDOWN_ASKED = "98268866d1d54a499c4e98921d93bc40"
RESTARTED = "it restarted and nobody asked for that: it hung and the watchdog restarted it, or it lost power"
RESTARTED_BY_WATCHDOG = "it restarted because it hung: the watchdog did that"
RESTARTED_BY_PANIC = "it restarted after a kernel panic"
SHUTDOWN_HUNG = "a shutdown hung, and the watchdog or a loss of power ended it"
WATCHDOG_FIRED = 32  # WDIOF_CARDRESET


class Unknown(Exception):
    """Something didn't answer, or not in a way that this understands."""


def write(path, text):
    """Replace a file in one step, so nobody reads half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_name(f"{path.name}.new")
    new.write_text(text)
    new.replace(path)


def clock(when):
    return time.strftime("%d %b %H:%M %Z", time.localtime(when)).removeprefix("0")


def printable(text):
    """Names come from inside containers, and a login prints them on root's terminal."""
    return re.sub(r"[^ -~]", "?", text)


class Check:
    """One look at the server."""

    def __init__(self, config, state):
        self.config = config
        self.state = state
        self.now = int(time.time())
        self.deadline = time.monotonic() + TIME_FOR_A_CHECK
        self.problems = []
        self.backup_failed = None
        self.unreachable = set()

    def run(self, *command, limit=None, accept=(0,)):
        """A command's output. It never waits for long, even if the command can't be killed."""
        limit = min(limit or self.config.get("command_seconds", 20), self.deadline - time.monotonic())
        if limit <= 0:
            raise Unknown("no time left")
        try:
            process = subprocess.Popen(
                command, text=True, errors="replace", start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as error:
            raise Unknown(str(error)) from error
        try:
            output, _ = process.communicate(timeout=limit)
        except subprocess.TimeoutExpired as error:
            # Its children too, which may hold the pipe open.
            os.killpg(process.pid, 9)
            raise Unknown(f"{command[0]} took longer than {limit:.0f} seconds") from error
        if process.returncode not in accept:
            raise Unknown(f"{command[0]} failed")
        return output

    def inside(self, container, *command, limit=None):
        """Run it in a container. The limit in there ends the command itself, the one out here the wait for it."""
        limit = limit or self.config.get("command_seconds", 20)
        return self.run("incus", "exec", container, "--", "timeout", str(limit), *command, limit=limit + 5)

    def problem(self, kind, where, what, since=None, detail=""):
        """Something that is wrong now. Without a time, it is that of the first check that saw it."""
        key = f"{where}: {what}"
        since = since or self.state["since"].get(key, self.now)
        self.problems.append({"kind": kind, "where": where, "what": what, "since": since, "detail": detail, "over": False})

    def journal(self, *arguments):
        """Entries, and the place in the journal up to which they were read."""
        # It ends with 1 if --grep finds nothing.
        output = self.run("journalctl", "--quiet", "--no-pager", "--output=json", "--show-cursor", *arguments, accept=(0, 1))
        *entries, cursor = output.splitlines() or [""]
        if not cursor.startswith("-- cursor: "):
            raise Unknown("journalctl didn't finish")
        return [json.loads(entry) for entry in entries], cursor.removeprefix("-- cursor: ")

    def event(self, kind, where, what, when, name=None, detail=""):
        """Something that is over, and stays in the list until it's acknowledged. The same again only counts."""
        for event in self.state["events"]:
            if (event["kind"], event["where"], event["what"]) == (kind, where, what):
                break
        else:
            event = {"kind": kind, "where": where, "what": what, "first": when, "count": 0, "names": []}
            self.state["events"].append(event)
        event["count"] += 1
        event["last"] = when
        event["detail"] = detail
        # One more than a login shows, to know that there are more.
        if name is not None and name not in event["names"] and len(event["names"]) <= MOST_NAMES:
            event["names"].append(name)

    def kills(self):
        """Processes that the kernel killed for lack of memory since the last check, also before a restart."""
        kernel = "_TRANSPORT=kernel"
        if "cursor" not in self.state:
            _, self.state["cursor"] = self.journal("--lines=1", kernel)
            return
        entries, cursor = self.journal(f"--after-cursor={self.state['cursor']}", "--grep=oom-kill:|Killed process", kernel)
        groups = {}
        for entry in entries:
            message = entry["MESSAGE"]
            if isinstance(message, list):  # as numbers, if it has unprintable characters
                message = bytes(message).decode(errors="replace")
            if context := OUT_OF_MEMORY.fullmatch(message or ""):
                groups[context["pid"]] = context
            elif killed := KILLED.fullmatch(message or ""):
                where, what = place(groups.pop(killed["pid"], None), killed)
                self.event("killed", where, what, int(entry["__REALTIME_TIMESTAMP"]) // 10**6, printable(killed["name"]))
        self.state["cursor"] = cursor

    def restarts(self):
        """Restarts since the last check that weren't an orderly shutdown. The first check ever starts from now."""
        boot = BOOT.read_text().strip().replace("-", "")
        if self.state.setdefault("boot", boot) == boot:
            return
        boots = json.loads(self.run("journalctl", "--list-boots", "--output=json", "--no-pager"))
        ids = [b["boot_id"] for b in boots]
        if ids[-1:] != [boot]:
            raise Unknown("the journal doesn't have this start yet")
        # If the last one isn't known, or its journal is gone, only the latest restart counts.
        first = ids.index(self.state["boot"]) if self.state["boot"] in ids else max(len(ids) - 2, 0)
        found = []
        for number, (before, after) in enumerate(zip(boots[first:], boots[first + 1:], strict=False), first + 2):
            [last], _ = self.journal(f"--boot={before['boot_id']}", "--lines=1")
            if last.get("MESSAGE_ID") == JOURNAL_STOPPED:
                continue
            started = after["first_entry"] // 10**6
            until = boots[number]["first_entry"] // 10**6 if number < len(boots) else float("inf")
            detail = f"Its log before that stops at {clock(before['last_entry'] // 10**6)}"
            asked = self.run("journalctl", "--quiet", "--no-pager", "--output=json",
                             f"--boot={before['boot_id']}", f"MESSAGE_ID={SHUTDOWN_ASKED}")
            if any(started <= file.stat().st_ctime < until for file in PANICS.rglob("*")):
                what, detail = RESTARTED_BY_PANIC, "The kernel's last messages are in /var/lib/systemd/pstore"
            else:
                what = SHUTDOWN_HUNG if asked else RESTARTED
            found.append((what, started, detail))
        for what, started, detail in found:
            self.event("restart", "host", what, started, detail=detail)
        self.state["boot"] = boot
        # Until the watchdog's driver has been loaded, it may still turn out to be the watchdog.
        self.state["unexplained"] = found[-1] if found and found[-1][0] == RESTARTED else None

    def watchdog(self):
        """Some drivers can tell that the watchdog caused the last restart. They load a while after it."""
        unexplained = self.state.get("unexplained")
        try:
            fired = int(WATCHDOG.read_text()) & WATCHDOG_FIRED
        except (OSError, ValueError):
            return
        if not unexplained or not fired:
            return
        self.state["unexplained"] = None
        what, started, detail = unexplained
        for event in self.state["events"]:
            # Not if it has been acknowledged.
            if event["what"] == what and event["last"] == started:
                event["count"] -= 1
                event["last"] = event["first"]
                if not event["count"]:
                    self.state["events"].remove(event)
                self.event("restart", "host", RESTARTED_BY_WATCHDOG, started, detail=detail)
                return

    def history(self):
        try:
            self.kills()
            self.restarts()
        except (Unknown, ValueError):
            self.problem("unknown", "host", "the journal can't be read, so killed processes and restarts don't show up here")
        self.watchdog()

    def units(self, run, main):
        """The units that have failed, and a container's main service, by name."""
        units = {}
        for block in run("sh", "-c", UNITS, "sh", main).split("\n\n"):
            if block.strip():
                unit = dict(line.split("=", 1) for line in block.strip().splitlines())
                failed = unit["ActiveState"] == "failed"
                units[unit["Id"]] = {
                    "main": fnmatch.fnmatchcase(unit["Id"], main), "state": unit["ActiveState"], "failed": failed,
                    "since": int(unit["StateChangeTimestamp"].lstrip("@") or 0),
                    # One that waits for its next start may have ended normally.
                    "again": unit["ActiveState"] == "activating" and unit["Result"] != "success",
                    "starting": unit["ActiveState"] == "activating" or bool(unit["Job"]) and not failed,
                }
        return units

    def settled(self, run, main):
        """The units, once a main service that is just starting or stopping has had a moment to finish that."""
        until = time.monotonic() + self.config.get("start_seconds", 15)
        while True:
            units = self.units(run, main)
            mine = [unit for unit in units.values() if unit["main"]]
            changing = any(unit["state"] == "deactivating" or unit["starting"] and not unit["again"] for unit in mine)
            if not changing or any(unit["state"] in RUNNING for unit in mine) or time.monotonic() >= until:
                return units
            time.sleep(2)

    def services(self, where, run, main=""):
        try:
            units = self.settled(run, main)
        except (Unknown, ValueError, KeyError):
            systemd = "systemd" if where == "host" else "systemd in the container"
            self.problem("unknown", where, f"{systemd} doesn't answer, so failed services don't show up here")
            return
        backup = self.config["backup"]
        for name, unit in units.items():
            if not unit["failed"] and not unit["again"]:
                continue
            if (where, name) == (backup["container"], backup["unit"]):
                self.backup_failed = unit["since"]
                continue
            again = ", and systemd is about to start it again" if unit["again"] else ""
            self.problem("service", where, f"{name} has failed{again}", unit["since"])
        if main:
            self.not_running(where, main, {name: unit for name, unit in units.items() if unit["main"]})

    def not_running(self, where, main, units):
        """A main service that doesn't run is a problem, also if somebody stopped it or it ended without an error."""
        if not units:
            # systemd forgets a stopped postgresql@18-main, so its real name isn't known.
            self.problem("service", where, f"{main} isn't running")
        if any(unit["state"] in RUNNING or unit["failed"] or unit["again"] for unit in units.values()):
            return
        for name, unit in units.items():
            what = "is stopping" if unit["state"] == "deactivating" else "is starting" if unit["starting"] else "isn't running"
            self.problem("service", where, f"{name} {what}", unit["since"])

    def containers(self):
        services = {container["name"]: container["service"] for container in self.config["containers"]}
        try:
            states = dict(line.split(",") for line in self.run("incus", "list", "--format=csv", "--columns=ns").splitlines())
        except (Unknown, ValueError):
            self.problem("unknown", "host", f"Incus doesn't answer, so nothing is known about {', '.join(services)}")
            self.unreachable = set(services)
            return
        for name, service in services.items():
            if states.get(name) == "RUNNING":
                self.services(name, lambda *command, name=name: self.inside(name, *command), service)
            else:
                self.unreachable.add(name)
                self.problem("container", name, f"the container is {states.get(name, 'gone').lower()}")

    def newest_backup(self):
        """When it was completed, or None if there is none."""
        backup = self.config["backup"]
        output = self.inside(backup["container"], "runuser", "-u", "postgres", "--",
                             "pgbackrest", f"--stanza={backup['stanza']}", "--output=json", "info")
        try:
            [stanza] = json.loads(output)
            if stanza["status"]["code"] in NO_BACKUP:
                return None
            return max(b["timestamp"]["stop"] for b in stanza["backup"])
        except (ValueError, KeyError, TypeError) as error:
            raise Unknown("pgBackRest's answer has no backups") from error

    def backups(self):
        """A backup that failed counts until there is a newer one, however that was made."""
        where = self.config["backup"]["container"]
        known = self.state.get("backup")
        due = known is None or self.now - known > DAY or (self.backup_failed or 0) > known
        if due and where in self.unreachable:
            if known is None:
                return
        elif due:
            try:
                known = self.state["backup"] = self.newest_backup()
                if known is None:
                    self.problem("backup", where, "there is no backup", self.backup_failed)
                    return
            except Unknown:
                if known is None:
                    self.problem("backup", where, "the backups can't be read")
                    return
        overdue = known + self.config["backup"]["max_age_hours"] * 3600
        newest = f"The newest one is from {clock(known)}"
        if (self.backup_failed or 0) > known:
            self.problem("backup", where, "the backup has failed", self.backup_failed, newest)
        elif self.now > overdue:
            self.problem("backup", where, "the backup is overdue", overdue, newest)

    def disks(self):
        limit = self.config["disk_percent"]
        try:
            # It ends with 1 if it can't read one of them.
            output = self.run("df", "-P", *(f"--exclude-type={kind}" for kind in NOT_DISKS), accept=(0, 1))
            [_, *table] = output.splitlines()
        except (Unknown, ValueError):
            self.problem("unknown", "host", "the free disk space can't be read")
            return
        for line in table:
            device, _, _, _, percent, mount = line.split(maxsplit=5)
            if percent != "-" and int(percent.rstrip("%")) >= limit:
                self.problem("disk", "host", f"{mount} is nearly full", detail=f"{percent} of {device} is used")

    def all(self):
        self.services("host", self.run)
        self.containers()
        self.backups()
        self.disks()
        self.history()
        self.state["since"] = {f"{p['where']}: {p['what']}": p["since"] for p in self.problems}


def place(context, killed):
    """Where the kernel killed a process, and why."""
    if context is None:
        container = int(killed["uid"]) >= FIRST_CONTAINER_UID
        if killed["why"] != "Memory cgroup out of memory":
            return "a container" if container else "host", SERVER_FULL
        return ("a container", "it or a part of it reached a memory cap") if container else ("host", "a part of it reached a memory cap")
    container = CONTAINER.fullmatch(context["group"])
    where = printable(container["name"]) if container else "host"
    if context["limit"] is None:
        return where, SERVER_FULL
    if not container:
        return where, f"{printable(context['limit'].rpartition('/')[2])} reached its memory cap"
    limit = CONTAINER.fullmatch(context["limit"])
    return where, "a part of it reached a memory cap of its own" if limit and limit["rest"] else "it reached its memory cap"


def over(event):
    """An event as a problem in the list."""
    names = event["names"]
    what = event["what"]
    if event["kind"] == "killed":
        killed = names[0]
        if event["count"] > 1:
            shown = names[:MOST_NAMES] + ["..."] * (len(names) > MOST_NAMES)
            killed = f"{event['count']} processes ({', '.join(shown)})"
        what += f", and the kernel killed {killed}"
    elif event["count"] > 1:
        what += f", {event['count']} times"
    return {"kind": event["kind"], "where": event["where"], "what": what, "since": event["first"], "last": event["last"],
            "count": event["count"], "detail": event["detail"], "over": True}


def sentence(problem):
    detail = f". {problem['detail']}" if problem["detail"] else ""
    when = f"since {clock(problem['since'])}"
    if problem["over"]:
        when = f"on {clock(problem['last'])}"
        if clock(problem["since"]) != clock(problem["last"]):
            when = f"from {clock(problem['since'])} to {clock(problem['last'])}"
    return printable(f"{problem['where']}: {problem['what']}, {when}{detail}")


def lines(result):
    """What a login shows."""
    checked = f"(checked {clock(result['checked'])})"
    problems = result["problems"]
    if not problems:
        return [f"Health: all OK {checked}"]
    count = f"{len(problems)} problem{'s' if len(problems) > 1 else ''}"
    shown = [f"*** Health: {count} {checked} ***", *(f"  - {sentence(problem)}" for problem in problems[:MOST_LINES])]
    if len(problems) > MOST_LINES:
        shown.append(f"  - and {len(problems) - MOST_LINES} more: homeserver-health --json")
    if any(problem["over"] for problem in problems):
        shown.append("  What is over stays here until you acknowledge it: sudo homeserver-health ack")
    return shown


def save(result):
    write(RESULT / "result.json", json.dumps(result))
    write(RESULT / "login", "\n".join([f"{result['checked']} {result['valid_until']}", *lines(result), ""]))


def load():
    try:
        return json.loads(STATE.read_text())
    except FileNotFoundError:
        return {"since": {}, "events": []}
    except ValueError:
        # Probably by a crash, so look at the last restart.
        return {"since": {}, "events": [], "boot": "unknown"}


@contextlib.contextmanager
def alone(seconds):
    """One check at a time, whoever starts it."""
    RESULT.mkdir(parents=True, exist_ok=True)
    with (RESULT / "lock").open("w") as lock:
        end = time.monotonic() + seconds
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    sys.exit("Another check is still running.")
                time.sleep(0.2)
        yield


def check(config):
    state = load()
    look = Check(config, state)
    look.all()
    try:
        write(STATE, json.dumps(state))
    except OSError as error:
        look.problem("unknown", "host", "this check can't save what it knows, and may repeat or forget problems",
                     detail=error.strerror)
    save({"checked": look.now, "valid_until": look.now + config["valid_minutes"] * 60,
          "problems": look.problems + [over(event) for event in state["events"]]})


def acknowledge():
    state = load()
    if not state["events"]:
        print("Nothing to acknowledge.")
        return
    print("Acknowledged:")
    for event in state["events"]:
        print(f"  - {sentence(over(event))}")
    state["events"] = []
    write(STATE, json.dumps(state))
    try:
        result = json.loads((RESULT / "result.json").read_text())
    except FileNotFoundError:  # no check since the server started
        return
    result["problems"] = [problem for problem in result["problems"] if not problem["over"]]
    save(result)


def show(as_json):
    if not as_json:
        sys.stdout.flush()
        os.execv(LOGIN, [LOGIN])
    try:
        result = json.loads((RESULT / "result.json").read_text())
    except (FileNotFoundError, ValueError):
        print(json.dumps({"checked": None, "stale": True, "ok": False, "ongoing": None, "over": None, "problems": []}))
        return
    problems = [problem | {"text": sentence(problem)} for problem in result["problems"]]
    stale = not result["checked"] - 60 <= time.time() <= result["valid_until"]
    ended = sum(problem["over"] for problem in problems)
    print(json.dumps({"checked": result["checked"], "stale": stale, "ok": not stale and not problems,
                      "ongoing": len(problems) - ended, "over": ended, "problems": problems}))


def main(arguments):
    if arguments not in ([], ["--json"], ["check"], ["check", "--json"], ["ack"]):
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    if arguments[:1] in (["check"], ["ack"]):
        config = json.loads(CONFIG.read_text())
        try:
            with alone(config.get("lock_seconds", TIME_FOR_A_CHECK + 30)):
                if arguments == ["ack"]:
                    acknowledge()
                    return
                check(config)
        except PermissionError:
            sys.exit("This needs root: use sudo.")
    show("--json" in arguments)


if __name__ == "__main__":
    os.umask(0o022)
    main(sys.argv[1:])
