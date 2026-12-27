"""The verify check "access: sshd has loaded its current config", run with fake commands.

tests/integration/base tries the same check on a real sshd.
"""

import pytest
from verify_check import run_check

NAME = "access: sshd has loaded its current config"

STARTED = "Sat 2026-12-26 10:00:00.500000 UTC"  # 1798279200.5
SSHD_CONFIG = "1798270000.000001"


def reload_at(time):
    return f"{time} homeserver sshd[812]: Received SIGHUP; restarting."


# case: what differs from the default below, and whether the check passes
DEFAULT = {"pid": "812", "started": STARTED, "changed": "1798270000.000002", "journal": "", "journal_status": 0,
           "stat_status": 0}
CASES = {
    "changed before the start": ({}, True),
    "changed after the start": ({"changed": "1798279200.500001"}, False),
    "changed at the same time as the start": ({"changed": "1798279200.500000"}, False),
    "reloaded after the change": (
        {"changed": "1798280000.000000", "journal": reload_at("1798280000.200000")}, True),
    "changed after the last of two reloads": (
        {"changed": "1798290000.000000",
         "journal": reload_at("1798280000.200000") + "\n" + reload_at("1798285000.200000")}, False),
    "changed between two reloads": (
        {"changed": "1798282000.000000",
         "journal": reload_at("1798280000.200000") + "\n" + reload_at("1798285000.200000")}, True),
    "reloaded, then started later": ({"journal": reload_at("1798270000.000001")}, True),
    "journal without the reload": ({"changed": "1798280000.000000", "journal": "-- No entries --"}, False),
    "journal can't be read, changed after the start": (
        {"changed": "1798280000.000000", "journal_status": 1}, False),
    "journal can't be read, changed before the start": ({"journal_status": 1}, True),
    "sshd isn't running": ({"pid": "0", "started": ""}, False),
    "no start time": ({"started": ""}, False),
    "the files can't be read": ({"stat_status": 1}, False),
}


def commands(pid, started, changed, journal, journal_status, stat_status):
    return {
        "systemctl": f"""case "$*" in
            *MainPID*) echo "{pid}" ;;
            *ExecMainStartTimestamp*) echo "{started}" ;;
            *) misused ;;
        esac""",
        # Only sshd's own process counts.
        "journalctl": f"""case " $* " in
            *" _PID=812 "*) printf '%s\\n' "{journal}"; exit {journal_status} ;;
            *) misused ;;
        esac""",
        "stat": f"printf '%s\\n' {SSHD_CONFIG} {changed} {SSHD_CONFIG}; exit {stat_status}",
    }


@pytest.fixture(scope="module")
def passed(tmp_path_factory):
    """Whether the check passes, by case."""
    cases = [(commands(**DEFAULT | differences), {}) for differences, _ in CASES.values()]
    return dict(zip(CASES, run_check(tmp_path_factory.mktemp("sshd-reloaded"), NAME, cases), strict=True))


@pytest.mark.parametrize("case", CASES)
def test_check(passed, case):
    assert passed[case] is CASES[case][1]
