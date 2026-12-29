"""roles/loadtest/files/overload/verdict.py: whether the guardrails held, from recorded measurements."""

import json
import subprocess
import sys

import pytest
from render import REPO

PROGRAM = REPO / "roles/loadtest/files/overload/overload"
START = 1798480000  # 2026-12-28 17:46:40 UTC
END = START + 600
BOOT = "b0070001"


class Records:
    """What an overload of 10 minutes leaves behind. As it is, the guardrails held."""

    def __init__(self):
        self.overload = {
            "id": "20261228t174640-ab12", "name": "memory", "overload": {"seconds": 600, "containers": 8}, "version": "abc1234", "started": START, "until": END,
            "ended": END, "why": "the time was up", "boot_id": BOOT, "limits": {"login_s": 10, "recovery_s": 300},
        }
        # A login every 5 seconds, until 30 seconds after the load.
        self.logins = [{"at": START + n, "took": 0.7, "ok": True, "why": "", "boot_id": BOOT} for n in range(0, 631, 5)]
        self.recovery = [{"at": END + 8, "healthy": False, "why": "db: no answer"}, {"at": END + 20, "healthy": True, "why": ""}]
        self.writes = {service: {"confirmed": 250, "unknown": 2, "lost": [], "unread": []} for service in ("db", "garage")}
        self.health = {"stale": False, "ongoing": 0, "over": 0, "problems": []}
        self.server = {"outcome": "finished", "left_behind": {}, "written": 3 * 1000**3, "results": {"overload": {"noticed": {}, "server": {
            "cpu_busy": 0.98, "disk_busy": 0.7, "memory_waiting": 0.2, "cpu_temp_c": 74.0, "memory_available": 400 * 1024**2}}}}

    def login(self, second, **changes):
        [login] = [entry for entry in self.logins if entry["at"] == START + second]
        login |= changes

    def write(self, folder):
        for name in ("overload", "writes", "health", "server"):
            if getattr(self, name) is not None:
                (folder / f"{name}.json").write_text(json.dumps(getattr(self, name)))
        for name in ("logins", "recovery"):
            (folder / f"{name}.jsonl").write_text("".join(json.dumps(entry) + "\n" for entry in getattr(self, name)))


@pytest.fixture
def judge(tmp_path):
    """judge(records): the verdict, with what is for reading as `report`."""
    def judge(records):
        records.write(tmp_path)
        run = subprocess.run([sys.executable, "-B", PROGRAM, "verdict", tmp_path], text=True, capture_output=True, check=False)
        assert run.stderr == ""
        verdict = json.loads((tmp_path / "verdict.json").read_text())
        assert run.returncode == {"pass": 0, "fail": 1, "undecided": 2}[verdict["verdict"]]
        return verdict | {"report": (tmp_path / "verdict.md").read_text()}

    return judge


@pytest.fixture
def records():
    return Records()


def failed(verdict, why):
    assert verdict["verdict"] == "fail", verdict
    assert len(verdict["failures"]) == 1, verdict
    assert why in verdict["failures"][0]
    assert verdict["failures"][0] in verdict["report"]


def test_a_pass_with_its_measurements(judge, records):
    verdict = judge(records)
    assert (verdict["verdict"], verdict["failures"], verdict["undecided"]) == ("pass", [], [])
    assert (verdict["logins"], verdict["slowest_login_s"], verdict["recovery_s"]) == (127, 0.7, 20)
    for text in ("**PASS**", "memory", "2026-12-28 17:46", "127 logins", "20 s", "250", "400 MiB", "74 °C", "3.0 GB", "abc1234"):
        assert text in verdict["report"]


def test_a_slow_login(judge, records):
    records.login(100, took=10.0)
    assert judge(records)["verdict"] == "pass"
    records.login(200, took=10.1)
    failed(judge(records), "1 of 127 SSH logins took more than 10 s. The slowest took 10.1 s, at 17:50:00")


def test_a_missed_login(judge, records):
    records.login(200, ok=False, took=30, why="Connection timed out", boot_id="")
    failed(judge(records), "1 of 127 SSH logins didn't work. The first was at 17:50:00: Connection timed out")


def test_a_missed_login_after_the_load_counts_too(judge, records):
    records.login(610, ok=False, took=0.1, why="Connection refused", boot_id="")
    failed(judge(records), "at 17:56:50: Connection refused")


@pytest.mark.parametrize("service", ["db", "garage"])
def test_a_lost_write(judge, records, service):
    records.writes[service]["lost"] = [17, 18]
    failed(judge(records), f"{service} lost 2 of 250 confirmed writes: 17, 18")


def test_a_write_without_an_answer_is_no_failure(judge, records):
    records.writes["db"]["unknown"] = 200
    assert judge(records)["verdict"] == "pass"


def test_a_recovery_that_took_too_long(judge, records):
    records.logins += [{**records.logins[0], "at": END + n} for n in range(35, 311, 5)]
    records.recovery[1]["at"] = END + 300
    assert judge(records)["verdict"] == "pass"
    records.recovery[1]["at"] = END + 301
    failed(judge(records), "healthy only 301 s after the load (limit: 300)")


def test_a_server_that_did_not_recover(judge, records):
    records.logins += [{**records.logins[0], "at": END + n} for n in range(35, 901, 5)]
    records.recovery = [{"at": END + n, "healthy": False, "why": "db: no answer"} for n in range(10, 901, 10)]
    failed(judge(records), "still not healthy 900 s after the load: db: no answer")


def test_a_restart_by_the_watchdog(judge, records):
    records.health |= {"over": 1, "problems": [{
        "kind": "restart", "where": "host", "what": "it restarted by itself: the watchdog did that", "over": True, "last": START + 200,
        "text": "host: it restarted by itself: the watchdog did that, on 28 Dec 17:50 UTC"}]}
    failed(judge(records), "the watchdog did that, on 28 Dec 17:50 UTC")


def test_a_restart_that_the_health_line_does_not_know_of(judge, records):
    for login in records.logins[60:]:
        login["boot_id"] = "b0070002"
    failed(judge(records), "The server restarted. Its first login after that was at 17:51:40")


def test_everything_that_failed_is_named(judge, records):
    records.login(200, took=12)
    records.writes["db"]["lost"] = [1]
    records.writes["garage"]["lost"] = [2]
    assert len(judge(records)["failures"]) == 3


# --- Without evidence there is no pass

@pytest.mark.parametrize(("spoil", "why"), [
    (lambda r: r.logins.clear(), "No SSH login was tried"),
    # WSL was asleep, or the probe was cut off.
    (lambda r: r.__setattr__("logins", [e for e in r.logins if not 200 <= e["at"] - START <= 290]),
     "No SSH login was tried from 17:49:55 to 17:51:35"),
    (lambda r: r.__setattr__("logins", r.logins[:60]), "No SSH login was tried from 17:51:35 to 17:57:00"),
    (lambda r: r.__setattr__("writes", None), "The writes were not compared"),
    (lambda r: r.writes["garage"].update(confirmed=0), "garage confirmed no write"),
    (lambda r: r.writes["db"].update(unread=[5]), "1 of 250 confirmed writes to db could not be read back: 5"),
    (lambda r: r.recovery.clear(), "not checked whether the server recovered"),
    (lambda r: r.recovery.pop(), "not checked whether the server recovered"),
    (lambda r: r.__setattr__("health", None), "not known whether the server restarted"),
])
def test_a_hole_in_the_evidence_is_no_pass(judge, records, spoil, why):
    spoil(records)
    verdict = judge(records)
    assert verdict["verdict"] == "undecided", verdict
    assert any(why in text for text in verdict["undecided"]), verdict
    assert why in verdict["report"]


def test_a_failure_stays_one_when_other_evidence_is_missing(judge, records):
    records.login(200, took=12)
    records.writes = None
    assert judge(records)["verdict"] == "fail"


def test_a_load_that_was_cut_short_is_no_pass(judge, records):
    records.overload["why"] = "the CPU reached 85 °C (limit: 85)"
    records.server["outcome"] = "stopped"
    verdict = judge(records)
    assert (verdict["verdict"], verdict["undecided"]) == (
        "undecided", ["The load was not on until its end: the CPU reached 85 °C (limit: 85)"])


def test_what_was_over_before_this_overload_does_not_count(judge, records):
    records.health |= {"over": 2, "problems": [
        {"kind": kind, "where": "host", "what": "", "over": True, "last": START - 60, "text": "host: earlier"} for kind in ("restart", "killed")]}
    verdict = judge(records)
    assert (verdict["verdict"], verdict["restarted"], verdict["health"]) == ("pass", False, [])


def test_a_breaking_point_is_named_with_the_way_to_repeat_it(judge, records):
    records.login(200, took=12)
    report = judge(records)["report"]
    assert "- **Breaking point:** the overload `memory`" in report
    assert "`ansible-playbook overload.yml -e overloads=memory`" in report
    assert '`{"seconds": 600, "containers": 8}`' in report


def test_what_else_a_reader_should_know(judge, records):
    records.server["left_behind"] = {"container loadtest-1": "Incus does not answer"}
    records.health |= {"over": 1, "problems": [{
        "kind": "killed", "where": "host", "what": "", "over": True, "last": END, "text": "host: the kernel killed sshd"}]}
    verdict = judge(records)
    assert verdict["verdict"] == "pass"
    for text in ("NOT removed:** container loadtest-1: Incus does not answer", "the kernel killed sshd"):
        assert text in verdict["report"]
