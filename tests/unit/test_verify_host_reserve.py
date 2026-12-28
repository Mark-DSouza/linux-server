"""The verify checks of the host reserve, run with fake commands for the kernel's settings."""

import pytest
from verify_check import run_check

MEMORY = "host reserve: memory is protected for logins, the network and Incus"
SESSION = "host reserve: memory is protected for a login session"
CPU = "host reserve: the CPU goes to the host first"

MIB = 1024 * 1024
PROTECTED = {
    "init.scope": 32, "system.slice": 268, "user.slice": 64,
    "ssh.service": 16, "tailscaled.service": 48, "incus.service": 144, "netplan-wpa-wlp2s0.service": 8,
    "wpa_supplicant.service": 4, "systemd-networkd.service": 8, "systemd-resolved.service": 12,
    "systemd-logind.service": 8, "dbus.service": 4, "systemd-journald.service": 16,
}
# case: what the kernel has instead of the above (None: the unit isn't running), and whether the check passes
MEMORY_CASES = {
    "all protected": ({}, True),
    "a runner without Wi-Fi": ({"netplan-wpa-wlp2s0.service": None, "wpa_supplicant.service": None}, True),
    "a service isn't protected": ({"incus.service": 0}, False),
    "the parent isn't protected": ({"system.slice": 0}, False),
    "logins aren't protected": ({"user.slice": 0}, False),
    "ssh isn't found": ({"ssh.service": None}, False),
}

SESSION_GROUP = "/user.slice/user-0.slice/session-7.scope"
# case: the session's group, memory.min of it and its parents, and whether the check passes
SESSION_CASES = {
    "protected": (SESSION_GROUP, [64, 64, 64], True),
    "the session isn't": (SESSION_GROUP, [0, 64, 64], False),
    "the user's slice isn't": (SESSION_GROUP, [64, 0, 64], False),
    "user.slice isn't": (SESSION_GROUP, [64, 64, 0], False),
    "not a login session": ("/system.slice/ssh.service", [64, 64], False),
}

HOST = {"init.scope": 1000, "system.slice": 1000, "user.slice": 1000}
SERVICES = {"lxc.payload.db": 100, "lxc.payload.garage": 50, "lxc.monitor.db": 100}
CPU_CASES = {
    "in order": (HOST | SERVICES | {"lxc.payload.web": 5}, True),
    "no containers": (HOST, True),
    "another container with more than the default": (HOST | SERVICES | {"lxc.payload.web": 40}, True),
    "another container as important as garage": (HOST | SERVICES | {"lxc.payload.web": 50}, False),
    "a container without a weight": (HOST | SERVICES | {"lxc.payload.web": 100}, False),
    "garage before db": (HOST | SERVICES | {"lxc.payload.garage": 100}, False),
    "db has lost its weight": (HOST | SERVICES | {"lxc.payload.db": 5}, False),
    "logins have no weight": (HOST | SERVICES | {"user.slice": 100}, False),
}


def lines(command, answers):
    """A fake command that looks its last argument up in `answers`."""
    cases = "\n".join(f"{question}) echo '{answer}';;" for question, answer in answers.items())
    return {command: f'for last; do :; done\ncase $last in\n{cases}\n*) misused;;\nesac'}


@pytest.fixture(scope="module")
def memory_passed(tmp_path_factory):
    cases = []
    for changed, _ in MEMORY_CASES.values():
        units = PROTECTED | changed
        running = {unit: mib for unit, mib in units.items() if mib is not None}
        cases.append((
            lines("systemctl", {unit: f"/{unit}" if unit in running else "" for unit in units})
            | lines("cat", {f"/sys/fs/cgroup/{unit}/memory.min": mib * MIB for unit, mib in running.items()}), {}))
    return dict(zip(MEMORY_CASES, run_check(tmp_path_factory.mktemp("memory"), MEMORY, cases), strict=True))


@pytest.mark.parametrize("case", MEMORY_CASES)
def test_memory(memory_passed, case):
    assert memory_passed[case] is MEMORY_CASES[case][1]


@pytest.fixture(scope="module")
def session_passed(tmp_path_factory):
    cases = []
    for group, found, _ in SESSION_CASES.values():
        parts = group.split("/")
        paths = ["/".join(parts[:end]) for end in range(len(parts), 1, -1)]
        cases.append((
            lines("sed", {"/proc/self/cgroup": group})
            | lines("cat", {f"/sys/fs/cgroup{path}/memory.min": mib * MIB for path, mib in zip(paths, found, strict=True)}),
            {}))
    return dict(zip(SESSION_CASES, run_check(tmp_path_factory.mktemp("session"), SESSION, cases), strict=True))


@pytest.mark.parametrize("case", SESSION_CASES)
def test_session(session_passed, case):
    assert session_passed[case] is SESSION_CASES[case][2]


@pytest.fixture(scope="module")
def cpu_passed(tmp_path_factory):
    cases = [
        ({"grep": "\n".join(f"echo /sys/fs/cgroup/{name}/cpu.weight:{weight}" for name, weight in weights.items())}, {})
        for weights, _ in CPU_CASES.values()]
    return dict(zip(CPU_CASES, run_check(tmp_path_factory.mktemp("cpu"), CPU, cases), strict=True))


@pytest.mark.parametrize("case", CPU_CASES)
def test_cpu(cpu_passed, case):
    assert cpu_passed[case] is CPU_CASES[case][1]
