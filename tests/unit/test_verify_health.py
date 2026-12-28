"""The verify checks of the health line, run with fake commands."""

import json

import pytest
from verify_check import answer, run_check

RECENT = "health: the server is checked in the background"
LOGIN = "health: a login shows the health line"


def recent(*, enabled="enabled", timer="waiting", stale=False, problems=()):
    return {
        "systemctl": f"""case "$*" in
'is-enabled homeserver-health.timer') echo {enabled}; [ {enabled} = enabled ] ;;
'show -P SubState homeserver-health.timer') echo {timer} ;;
*) misused ;;
esac""",
        "homeserver-health": answer("--json", json.dumps({"stale": stale, "ok": not problems, "problems": list(problems)})),
        "cat": answer("/proc/uptime", "90000.12 300000.00"),
        "sleep": "misused",
    }, {}


RECENT_CASES = {
    "checked a moment ago": (recent(), True),
    "a check is running": (recent(timer="running"), True),
    "a problem doesn't matter here": (recent(problems=["db: made up"]), True),
    "the last result is too old": (recent(stale=True), False),
    "there is no next check": (recent(timer="elapsed"), False),
    "a boot doesn't start it": (recent(enabled="disabled"), False),
}


def login(*lines):
    message = "\r\n".join(["Welcome to Ubuntu", *lines, "logout"])
    return {"ssh": f"""[ "$1 $(cat)" = "-tt exit" ] || misused
printf '%s\\r\\n' '{message}'"""}, {"ansible_host": "homeserver.example"}


LOGIN_CASES = {
    "all is well": (login("Health: all OK (checked 28 Dec 18:27 UTC)"), True),
    "with a problem": (login("*** Health: 1 problem (checked 28 Dec 18:27 UTC) ***", "  - db: made up"), True),
    "no line": (login(), False),
    "no result": (login("*** Health: unknown. No check has finished since the server started, 9 minutes ago ***"), False),
}


@pytest.fixture(scope="module")
def passed(tmp_path_factory):
    """Whether each check passes, by check and case."""
    results = {}
    for name, cases in {RECENT: RECENT_CASES, LOGIN: LOGIN_CASES}.items():
        outcome = run_check(tmp_path_factory.mktemp("health"), name, [state for state, _ in cases.values()])
        results |= {(name, case): ok for case, ok in zip(cases, outcome, strict=True)}
    return results


@pytest.mark.parametrize(("name", "case", "wanted"), [
    (name, case, wanted) for name, cases in ((RECENT, RECENT_CASES), (LOGIN, LOGIN_CASES)) for case, (_, wanted) in cases.items()])
def test_check(passed, name, case, wanted):
    assert passed[name, case] is wanted
