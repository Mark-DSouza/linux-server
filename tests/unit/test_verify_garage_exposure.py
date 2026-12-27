"""The verify check "garage: nothing is exposed on the host", run with fake `ufw` and `ss` commands."""

import pytest
from verify_check import answer, run_check

NAME = "garage: nothing is exposed on the host"

UFW = """Status: active

To                         Action      From
--                         ------      ----
22/tcp                     ALLOW       192.168.0.0/24             # base: SSH from LAN
13900/tcp                  ALLOW       Anywhere
39000/tcp                  ALLOW       Anywhere"""
LISTENER = "LISTEN 0      1024         0.0.0.0:3900      0.0.0.0:*"

# case: (ufw's output, its exit status, ss's output, its exit status), and whether the check passes
CASES = {
    "nothing found": ((UFW, 0, "", 0), True),
    "ufw is off": (("Status: inactive", 0, "", 0), True),
    "ufw rule": ((UFW + "\n3900/tcp                   ALLOW       Anywhere", 0, "", 0), False),
    "ufw rule on an interface": ((UFW + "\n3900/tcp on wlp2s0         ALLOW       Anywhere", 0, "", 0), False),
    "ufw rule for any protocol": ((UFW + "\n3900 (v6)                  ALLOW       Anywhere (v6)", 0, "", 0), False),
    "listener": ((UFW, 0, LISTENER, 0), False),
    "ufw rule and listener": ((UFW + "\n3900/tcp                   ALLOW       Anywhere", 0, LISTENER, 0), False),
    "ufw fails": (("", 1, "", 0), False),
    "ss fails": ((UFW, 0, "", 1), False),
    "both fail": (("", 1, "", 1), False),
}


@pytest.fixture(scope="module")
def passed(tmp_path_factory):
    """Whether the check passes, by case."""
    cases = [
        ({"ufw": answer("status", ufw, ufw_status), "ss": answer("-Hltn sport = :3900", ss, ss_status)}, {})
        for (ufw, ufw_status, ss, ss_status), _ in CASES.values()
    ]
    return dict(zip(CASES, run_check(tmp_path_factory.mktemp("exposure"), NAME, cases), strict=True))


@pytest.mark.parametrize("case", CASES)
def test_check(passed, case):
    assert passed[case] is CASES[case][1]
