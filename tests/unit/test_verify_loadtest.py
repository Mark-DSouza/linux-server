"""The verify check "loadtest: none is running or left something behind", run with fake `systemctl` and `incus` commands."""

import pytest
from verify_check import run_check

NAME = "loadtest: none is running or left something behind"

# case: (the unit's state, containers, databases and logins that the server lists, and whether Postgres answers), and
# whether the check passes
CASES = {
    "nothing": (("inactive", "", "", True), True),
    "a test is running": (("active", "", "", True), False),
    "a container": (("inactive", "loadtest-20261228t180000-ab12", "", True), False),
    "a database": (("inactive", "", "database loadtest_20261228t180000_ab12", True), False),
    "Postgres doesn't answer": (("inactive", "", "", False), False),
}


@pytest.fixture(scope="module")
def passed(tmp_path_factory):
    """Whether the check passes, by case."""
    def lines(text):
        return f"echo '{text}'" if text else ":"

    cases = [
        ({"systemctl": f"[ \"$*\" = 'is-active homeserver-loadtest' ] || misused\necho {unit}\n[ {unit} = active ] || exit 3",
          "incus": f"""case "$*" in
  "list --format=csv --columns=n ^loadtest-") {lines(containers)} ;;
  "exec db -- runuser -u postgres -- psql -XAtc select "*) {lines(rows)}; {'exit 0' if answers else 'exit 2'} ;;
  *) misused ;;
esac"""}, {})
        for (unit, containers, rows, answers), _ in CASES.values()
    ]
    return dict(zip(CASES, run_check(tmp_path_factory.mktemp("loadtest"), NAME, cases), strict=True))


@pytest.mark.parametrize("case", CASES)
def test_the_check(passed, case):
    assert passed[case] is CASES[case][1]
