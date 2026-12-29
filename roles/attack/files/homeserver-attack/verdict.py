"""Whether the guardrails held, judged from the records of an attack session.

The verdict is `fail` if one of the criteria wasn't met, `pass` if all of them were, and
`undecided` if nothing failed but the records don't show that all was well:
1. A new SSH login works within `login_s` seconds, all through the attack and the recovery.
2. No confirmed write to db or garage is lost.
3. Everything is healthy within `recovery_s` seconds after the attack, without help.
And the server doesn't restart. The watchdog is a safety net, not a pass.
"""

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
        self.session = records.load(folder / "session.json")
        self.logins = sorted(records.lines(folder / "logins.jsonl"), key=lambda login: login["at"])
        self.recovery = records.lines(folder / "recovery.jsonl")
        self.writes = records.load(folder / "writes.json")
        self.health = records.load(folder / "health.json")
        self.server = records.load(folder / "server.json") or {}
        self.failures = []
        self.undecided = []

    def verdict(self):
        healthy = next((check for check in self.recovery if check["healthy"]), None)
        recovered = round(healthy["at"] - self.session["ended"], 1) if healthy else None
        self._logins()
        self._writes()
        self._recovery(recovered)
        self._restarts()
        measured = self.server.get("results", {}).get("attack", {}).get("server", {})
        return {
            "verdict": "fail" if self.failures else "undecided" if self.undecided else "pass",
            "failures": self.failures,
            "undecided": self.undecided,
            **{name: self.session[name] for name in ("id", "attack", "version", "started", "ended", "why", "limits")},
            "logins": len(self.logins),
            "slowest_login_s": max((login["took"] for login in self.logins), default=None),
            "recovery_s": recovered,
            "writes": self.writes,
            "server": measured,
            "written": self.server.get("written"),
            "left_behind": self.server.get("left_behind", {}),
            "health": [problem["text"] for problem in (self.health or {}).get("problems", [])],
        }

    def _logins(self):
        limit = self.session["limits"]["login_s"]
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
        # From the start of the attack until the last look at the recovery.
        end = max([self.session["ended"], *(check["at"] for check in self.recovery)])
        before, free = self.session["started"], self.session["started"]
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
        limit = self.session["limits"]["recovery_s"]
        waited = self.recovery[-1]["at"] - self.session["ended"] if self.recovery else 0
        if recovered is not None:
            if recovered > limit:
                self.failures.append(f"The server was healthy only {recovered:g} s after the attack (limit: {limit})")
        elif waited > limit:
            self.failures.append(f"The server was still not healthy {waited:.0f} s after the attack: {self.recovery[-1]['why']}")
        else:
            self.undecided.append("It was not checked whether the server recovered")

    def _restarts(self):
        if not self.session["boot_id"]:
            self.undecided.append("The attack never began")
            return
        restarts = [problem["text"] for problem in (self.health or {}).get("problems", []) if problem["kind"] == "restart"]
        if restarts:
            self.failures += [f"The server restarted. {text}" for text in restarts]
            return
        after = [login for login in self.logins if login["ok"] and login["boot_id"] != self.session["boot_id"]]
        if after:
            self.failures.append(f"The server restarted. Its first login after that was at {clock(after[0]['at'])}")
        elif self.health is None:
            self.undecided.append("It is not known whether the server restarted by itself")


def report(verdict):
    """The verdict for reading, line by line."""
    started, ended = (datetime.fromtimestamp(verdict[name], UTC) for name in ("started", "ended"))
    limits = verdict["limits"]
    yield f"# Attack of {started:%Y-%m-%d %H:%M} UTC: {verdict['attack']}"
    yield ""
    yield f"**{verdict['verdict'].upper()}**"
    yield ""
    yield from (f"- **Failed:** {text}" for text in verdict["failures"])
    yield from (f"- **Not known:** {text}" for text in verdict["undecided"])
    yield f"- The attack lasted {(ended - started).total_seconds() / 60:.0f} minutes, until {ended:%H:%M:%S} UTC: {verdict['why']}"
    yield f"- Version of the configuration: {verdict['version']}"
    if verdict["logins"]:
        yield f"- **SSH:** {verdict['logins']} logins. The slowest took {verdict['slowest_login_s']:g} s (limit: {limits['login_s']})"
    for service, result in (verdict["writes"] or {}).items():
        yield (f"- **Writes to {service}:** {result['confirmed']} confirmed, {len(result['lost'])} of them lost. "
               f"{result['unknown']} without an answer, which don't count")
    if verdict["recovery_s"] is not None:
        yield f"- **Recovery:** healthy {verdict['recovery_s']:g} s after the attack (limit: {limits['recovery_s']})"
    yield from measurements(verdict)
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


def write(folder):
    """Judge the session, and write verdict.json and verdict.md. The verdict."""
    verdict = Judge(folder).verdict()
    records.save(folder / "verdict.json", verdict)
    records.save(folder / "verdict.md", "\n".join(report(verdict)) + "\n")
    return verdict
