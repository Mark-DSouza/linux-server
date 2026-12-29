"""Whether the guardrails held, judged from the records of one overload.

The verdict is `fail` if one of the criteria wasn't met, `pass` if all of them were, and
`undecided` if nothing failed but the records don't show that all was well:
1. A new SSH login works within `login_s` seconds, all through the load and the recovery.
2. No confirmed write to db or garage is lost.
3. Everything is healthy within `recovery_s` seconds after the load, without help.
And the server doesn't restart. The watchdog is a safety net, not a pass.
A load that didn't last until its end, for example because the CPU got too hot, is no pass either.
"""

import json
from datetime import UTC, datetime

import records

GB = 1000**3
MIB = 1024**2
# So many seconds without a login being tried is a hole in the evidence.
HOLE = 60


def clock(at):
    return f"{datetime.fromtimestamp(at, UTC):%H:%M:%S}"


def some(numbers):
    return ", ".join(map(str, numbers[:20])) + (" ..." if len(numbers) > 20 else "")


class Judge:
    def __init__(self, folder):
        self.overload = records.load(folder / "overload.json")
        self.logins = sorted(records.lines(folder / "logins.jsonl"), key=lambda login: login["at"])
        self.recovery = records.lines(folder / "recovery.jsonl")
        self.writes = records.load(folder / "writes.json")
        self.health = records.load(folder / "health.json")
        self.server = records.load(folder / "server.json") or {}
        self.wsl = records.load(folder / "wsl.json") or {}
        # The health line also lists what is over since before this overload.
        self.problems = [problem for problem in (self.health or {}).get("problems", [])
                         if not problem["over"] or problem["last"] >= self.overload["started"]]
        self.restarted = False
        self.failures = []
        self.undecided = []

    def verdict(self):
        healthy = next((check for check in self.recovery if check["healthy"]), None)
        recovered = round(healthy["at"] - self.overload["ended"], 1) if healthy else None
        self._logins()
        self._writes()
        self._recovery(recovered)
        self._restarts()
        self._load()
        on_the_server = self.server.get("results", {}).get("overload", {})
        return {
            "verdict": "fail" if self.failures else "undecided" if self.undecided else "pass",
            "failures": self.failures,
            "undecided": self.undecided,
            **{name: self.overload[name] for name in ("id", "name", "overload", "version", "started", "ended", "why", "limits")},
            "restarted": self.restarted,
            "logins": len(self.logins),
            "slowest_login_s": max((login["took"] for login in self.logins), default=None),
            "recovery_s": recovered,
            "writes": self.writes,
            "server": on_the_server.get("server"),
            "noticed": {**on_the_server.get("noticed", {}), **self.wsl.get("noticed", {})},
            "written": self.server.get("written"),
            "left_behind": self.server.get("left_behind", {}),
            "health": [problem["text"] for problem in self.problems],
        }

    def _logins(self):
        limit = self.overload["limits"]["login_s"]
        if not self.logins:
            self.undecided.append("No SSH login was tried")
            return
        missed = [login for login in self.logins if not login["ok"]]
        slow = [login for login in self.logins if login["ok"] and login["took"] > limit]
        if missed:
            self.failures.append(f"{len(missed)} of {len(self.logins)} SSH logins didn't work. "
                                 f"The first was at {clock(missed[0]['at'])}: {missed[0]['why']}")
        if slow:
            slowest = max(slow, key=lambda login: login["took"])
            self.failures.append(f"{len(slow)} of {len(self.logins)} SSH logins took more than {limit} s. "
                                 f"The slowest took {slowest['took']:g} s, at {clock(slowest['at'])}")
        # From the start of the load until the last look at the recovery.
        end = max([self.overload["ended"], *(check["at"] for check in self.recovery)])
        before, free = self.overload["started"], self.overload["started"]
        for at, done in [*((login["at"], login["at"] + login["took"]) for login in self.logins), (end, end)]:
            if at - free > HOLE:
                self.undecided.append(f"No SSH login was tried from {clock(before)} to {clock(at)}")
            before, free = at, max(free, done)

    def _writes(self):
        if not self.writes:
            self.undecided.append("The writes were not compared")
            return
        for service, result in self.writes.items():
            confirmed = result["confirmed"]
            if result["lost"]:
                self.failures.append(f"{service} lost {len(result['lost'])} of {confirmed} confirmed writes: {some(result['lost'])}")
            if result["unread"]:
                self.undecided.append(f"{len(result['unread'])} of {confirmed} confirmed writes to {service} "
                                      f"could not be read back: {some(result['unread'])}")
            if not confirmed:
                self.undecided.append(f"{service} confirmed no write, so none could be lost")

    def _recovery(self, recovered):
        limit = self.overload["limits"]["recovery_s"]
        waited = self.recovery[-1]["at"] - self.overload["ended"] if self.recovery else 0
        if recovered is not None:
            if recovered > limit:
                self.failures.append(f"The server was healthy only {recovered:g} s after the load (limit: {limit})")
        elif waited > limit:
            self.failures.append(f"The server was still not healthy {waited:.0f} s after the load: {self.recovery[-1]['why']}")
        else:
            self.undecided.append("It was not checked whether the server recovered")

    def _restarts(self):
        if not self.overload["boot_id"]:
            self.undecided.append("The load never began")
            return
        after = [login for login in self.logins if login["ok"] and login["boot_id"] != self.overload["boot_id"]]
        restarts = [problem["text"] for problem in self.problems if problem["kind"] == "restart"]
        self.restarted = bool(after or restarts)
        if restarts:
            self.failures += [f"The server restarted. {text}" for text in restarts]
        elif after:
            self.failures.append(f"The server restarted. Its first login after that was at {clock(after[0]['at'])}")
        elif self.health is None:
            self.undecided.append("It is not known whether the server restarted by itself")

    def _load(self):
        if self.overload["boot_id"] and self.server.get("outcome") != "finished":
            self.undecided.append(f"The load was not on until its end: {self.overload['why']}")


def report(verdict):
    """The verdict for reading, line by line."""
    started, ended = verdict["started"], verdict["ended"]
    limits = verdict["limits"]
    yield f"# Overload of {datetime.fromtimestamp(started, UTC):%Y-%m-%d %H:%M} UTC: {verdict['name']}"
    yield ""
    yield f"**{verdict['verdict'].upper()}**"
    yield ""
    yield from (f"- **Failed:** {text}" for text in verdict["failures"])
    yield from (f"- **Not known:** {text}" for text in verdict["undecided"])
    if verdict["failures"]:
        yield f"- **Breaking point:** the overload `{verdict['name']}`, with the settings below."
    yield f"- To repeat it: `ansible-playbook overload.yml -e overloads={verdict['name']}`"
    yield f"- Settings: `{json.dumps(verdict['overload'])}`"
    yield f"- The load was on for {ended - started:.0f} s, until {clock(ended)} UTC: {verdict['why']}"
    yield f"- Version of the configuration: {verdict['version']}"
    if verdict["logins"]:
        yield f"- **SSH:** {verdict['logins']} logins. The slowest took {verdict['slowest_login_s']:g} s (limit: {limits['login_s']})"
    for service, result in (verdict["writes"] or {}).items():
        yield (f"- **Writes to {service}:** {result['confirmed']} confirmed, {len(result['lost'])} of them lost. "
               f"{result['unknown']} without an answer, which don't count")
    if verdict["recovery_s"] is not None:
        yield f"- **Recovery:** healthy {verdict['recovery_s']:g} s after the load (limit: {limits['recovery_s']})"
    yield from measurements(verdict)
    if verdict["noticed"]:
        yield from ["", "What the load ran into:", "",
                    *(f"- {what}{f' ({times} times)' if times > 1 else ''}" for what, times in verdict["noticed"].items()), ""]
    yield from (f"- **NOT removed:** {what}: {why}" for what, why in verdict["left_behind"].items())
    if verdict["health"]:
        yield from ["", "The health line afterwards:", "", *(f"- {text}" for text in verdict["health"])]


def measurements(verdict):
    server = verdict["server"]
    if server:
        heat = "" if server["cpu_temp_c"] is None else f", the CPU at most {server['cpu_temp_c']:.0f} °C"
        yield (f"- **The server:** at least {server['memory_available'] / MIB:.0f} MiB of memory available{heat}. On average the CPU was "
               f"{server['cpu_busy']:.0%} busy and the disk {server['disk_busy']:.0%}, and programs waited for memory "
               f"{server['memory_waiting']:.0%} of the time")
    if verdict["written"] is not None:
        yield f"- Written to the disk: {verdict['written'] / GB:.1f} GB"


def summary(verdicts, not_run):
    """The verdicts of a session next to each other, for reading. `not_run` says why for each overload that didn't run."""
    yield "# Overloads: what held"
    yield ""
    yield "| overload | verdict | slowest login (s) | confirmed writes lost (db, garage) | healthy after (s) | least memory available (MiB) | written (GB) |"
    yield "|---|---|---:|---:|---:|---:|---:|"
    for judged in verdicts:
        lost = [str(len(result["lost"])) for result in (judged["writes"] or {}).values()]
        server = judged["server"]
        row = [judged["name"], judged["verdict"].upper(), known(judged["slowest_login_s"]), ", ".join(lost) or "-", known(judged["recovery_s"]),
               f"{server['memory_available'] / MIB:.0f}" if server else "-", known(judged["written"] and round(judged["written"] / GB, 1))]
        yield f"| {' | '.join(row)} |"
    yield from (f"| {name} | not run | - | - | - | - | - |" for name in not_run)
    yield ""
    for judged in verdicts:
        yield from (f"- **{judged['name']}, failed:** {text}" for text in judged["failures"])
        yield from (f"- **{judged['name']}, not known:** {text}" for text in judged["undecided"])
        yield from (f"- **{judged['name']}, NOT removed:** {what}: {why}" for what, why in judged["left_behind"].items())
    yield from (f"- **{name}, not run:** {why}" for name, why in not_run.items())


def known(number):
    return "-" if number is None else f"{number:g}"


def write(folder):
    """Judge the overload, and write verdict.json and verdict.md. The verdict."""
    verdict = Judge(folder).verdict()
    records.save(folder / "verdict.json", verdict)
    records.save(folder / "verdict.md", "\n".join(report(verdict)) + "\n")
    return verdict
