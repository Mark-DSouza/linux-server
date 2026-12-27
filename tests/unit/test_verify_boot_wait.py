"""The verify check "host: network-online doesn't wait for the unplugged Ethernet port", run with fake commands."""

import pytest
from verify_check import run_check

NAME = "host: network-online doesn't wait for the unplugged Ethernet port"
# netplan makes this link if boot has something to wait for, and else systemd skips the wait.
LINKED = "ConditionPathIsSymbolicLink=/proc/self/cwd"  # a link that is always there
NOT_LINKED = "ConditionPathIsSymbolicLink=/nonexistent/systemd-networkd-wait-online.service"
WIFI = ["wait-online -i wlp2s0:degraded", "wait-online --any --dns -o routable -i wlp2s0"]
EVERY_PORT = ["wait-online"]

# case: (the unit's condition, the commands it runs), and whether the check passes
CASES = {
    "it waits for Wi-Fi": ((LINKED, WIFI), True),
    # As after a boot: netplan reads its settings before the Wi-Fi card is there.
    "systemd skips the wait": ((NOT_LINKED, EVERY_PORT), True),
    "it waits for every port": ((LINKED, EVERY_PORT), False),
    "it waits for every port, without a condition": (("", EVERY_PORT), False),
    "it waits for Ethernet too": ((LINKED, [*WIFI, "wait-online -i enp1s0:degraded"]), False),
    "it runs nothing": ((LINKED, []), False),
    "the unit is gone": ((None, []), False),
}


def fakes(condition, commands):
    """`systemctl` for this unit, and a wait that only succeeds for Wi-Fi: the cable is unplugged."""
    unit = "systemd-networkd-wait-online.service"
    show = "\n".join(f"{{ path=wait-online ; argv[]={c} ; ignore_errors=no ; pid=0 }}" for c in commands)
    cat = "exit 1" if condition is None else f"echo '[Unit]\n{condition}'"
    return {
        "systemctl": f"case \"$*\" in\n'cat {unit}') {cat} ;;\n'show -P ExecStart {unit}') echo '{show}' ;;\n*) misused ;;\nesac",
        "wait-online": 'case "$*" in *"-i wlp2s0"*) ;; *) echo "Timeout occurred" >&2; exit 1 ;; esac',
    }


@pytest.fixture(scope="module")
def passed(tmp_path_factory):
    """Whether the check passes, by case."""
    cases = [(fakes(*state), {}) for state, _ in CASES.values()]
    return dict(zip(CASES, run_check(tmp_path_factory.mktemp("wait"), NAME, cases), strict=True))


@pytest.mark.parametrize("case", CASES)
def test_check(passed, case):
    assert passed[case] is CASES[case][1]
