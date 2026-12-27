"""The verify check "firewall: every ufw rule is declared by a role", run with a fake `ufw` command.

test_firewall_rules.py checks that verify's list of declared rules is the roles' own.
"""

import pytest
from verify_check import answer, run_check

NAME = "firewall: every ufw rule is declared by a role"
SSH = "ufw allow from 192.168.0.0/24 to any port 22 proto tcp comment 'base: SSH from LAN'"
ROUTE = "ufw route allow in on incusbr0 comment 'incus: instances egress'"


def added(*rules):
    return "\n".join(["Added user rules (see 'ufw status' for running firewall):", *(rules or ["(None)"])])


# case: (the output of `ufw show added`, its exit status), and whether the check passes
CASES = {
    # A rule that is missing is up to other checks: with --tags base, not every role may be there.
    "some of the declared rules": ((added(SSH, ROUTE), 0), True),
    "no rules": ((added(), 0), True),
    "a rule that a role left behind": ((added(SSH, "ufw allow 8081/tcp comment 'base: no longer declared'"), 0), False),
    "a rule for the old home network": ((added(SSH.replace("192.168.0", "192.168.1")), 0), False),
    "a rule without a comment": ((added(SSH, "ufw allow 8099/tcp"), 0), False),
    "a declared rule without its comment": ((added(SSH.partition(" comment")[0]), 0), False),
    "ufw fails": (("ERROR: You need to be root to run this script", 1), False),
}


@pytest.fixture(scope="module")
def passed(tmp_path_factory):
    """Whether the check passes, by case."""
    cases = [({"ufw": answer("show added", output, status)}, {}) for (output, status), _ in CASES.values()]
    return dict(zip(CASES, run_check(tmp_path_factory.mktemp("rules"), NAME, cases), strict=True))


@pytest.mark.parametrize("case", CASES)
def test_check(passed, case):
    assert passed[case] is CASES[case][1]
