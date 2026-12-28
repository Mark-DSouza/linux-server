"""The verify checks that Garage and Postgres are restarted when they die, run with fake commands."""

import pytest
from verify_check import answer, run_check

# check: the unit it asks about, in its container
CHECKS = {
    "garage: the service is restarted when it dies": "homeserver:garage -- systemctl show garage.service",
    "database: Postgres is restarted when it dies": "homeserver:db -- systemctl show postgresql@*.service",
}
PROPERTIES = "Restart,RestartUSec,RestartPreventExitStatus,StartLimitIntervalUSec,StartLimitBurst,OOMPolicy"
# systemd prints them in its own order.
RIGHT = {
    "Restart": "on-failure", "RestartUSec": "10s", "RestartPreventExitStatus": "0",
    "StartLimitIntervalUSec": "1h", "StartLimitBurst": "10", "OOMPolicy": "continue",
}
# As Ubuntu's package has it, and Garage's own unit.
POSTGRES = RIGHT | {"Restart": "no", "RestartUSec": "100ms", "RestartPreventExitStatus": "",
                    "StartLimitIntervalUSec": "10s", "StartLimitBurst": "5", "OOMPolicy": "stop"}
GARAGE = POSTGRES | {"Restart": "on-failure", "RestartUSec": "5s"}


def show(properties):
    return "\n".join(f"{name}={value}" for name, value in properties.items())


# case: what systemd says, its status, and whether the check passes
CASES = {
    "the settings are in use": (show(RIGHT), 0, True),
    "of two clusters": (f"{show(RIGHT)}\n\n{show(RIGHT)}", 0, True),
    "one of two clusters isn't restarted": (f"{show(RIGHT)}\n\n{show(POSTGRES)}", 0, False),
    "it isn't restarted": (show(POSTGRES), 0, False),
    "it is restarted without a useful limit": (show(GARAGE), 0, False),
    "a stop by hand is undone": (show(RIGHT | {"RestartPreventExitStatus": ""}), 0, False),
    "it is stopped when one process runs out of memory": (show(RIGHT | {"OOMPolicy": "stop"}), 0, False),
    "there is no such unit": ("", 0, False),
    "the container is down": ("Error: Instance is not running", 1, False),
}


@pytest.fixture(scope="module")
def passed(tmp_path_factory):
    """Whether each check passes, by check and case."""
    results = {}
    for name, unit in CHECKS.items():
        root = tmp_path_factory.mktemp("restarts")
        args = f"exec {unit} --property={PROPERTIES}"
        cases = [({"incus": answer(args, output, status)}, {"incus_client_bin": "incus"})
                 for output, status, _ in CASES.values()]
        results |= {(name, case): result for case, result in zip(CASES, run_check(root, name, cases), strict=True)}
    return results


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("name", CHECKS)
def test_check(passed, name, case):
    assert passed[name, case] is CASES[case][2]
