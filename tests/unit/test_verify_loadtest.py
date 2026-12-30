"""The verify check "loadtest: none is running or left something behind", run with fake `systemctl` and `incus` commands."""

import pytest
from verify_check import run_check

NAME = "loadtest: none is running or left something behind"

# case: (the unit's state, containers, databases and logins, and buckets and keys that the server lists, and whether Postgres
# or Garage answers), and whether the check passes
CASES = {
    "nothing": (("inactive", "", "", "general", "both"), True),
    "a test is running": (("active", "", "", "general", "both"), False),
    "a container": (("inactive", "loadtest-20261228t180000-ab12", "", "general", "both"), False),
    "a database": (("inactive", "", "database loadtest_20261228t180000_ab12", "general", "both"), False),
    "a bucket or key": (("inactive", "", "", "loadtest-20261228t180000-ab12", "both"), False),
    "Postgres doesn't answer": (("inactive", "", "", "general", "garage"), False),
    "Garage doesn't answer": (("inactive", "", "", "general", "Postgres"), False),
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
  "exec db -- runuser -u postgres -- psql -XAtc select "*) {lines(rows)}; {'exit 2' if answers == 'garage' else 'exit 0'} ;;
  "exec garage -- garage json-api ListBuckets") echo '[{{ "globalAliases": [ "{bucket}" ] }}]'; {'exit 1' if answers == 'Postgres' else 'exit 0'} ;;
  "exec garage -- garage json-api ListKeys") echo '[{{ "name": "{bucket}" }}]' ;;
  *) misused ;;
esac"""}, {})
        for (unit, containers, rows, bucket, answers), _ in CASES.values()
    ]
    return dict(zip(CASES, run_check(tmp_path_factory.mktemp("loadtest"), NAME, cases), strict=True))


@pytest.mark.parametrize("case", CASES)
def test_the_check(passed, case):
    assert passed[case] is CASES[case][1]
