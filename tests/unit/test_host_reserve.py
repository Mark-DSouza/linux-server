"""roles/host_reserve: which units get what, and that applying it only reloads systemd.

The tasks really run, into a scratch directory and with a fake `systemctl`. What the
kernel then does with the settings is up to tests/integration/host-reserve.
"""

import configparser
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest
import role_cases

# The host's memory, CPU and disk time, as MemoryMin, CPUWeight and IOWeight.
SERVICES = {
    "ssh.service": "16M",
    "tailscaled.service": "48M",
    "incus.service": "144M",
    "netplan-wpa-wlp2s0.service": "8M",
    "wpa_supplicant.service": "4M",
    "systemd-networkd.service": "8M",
    "systemd-resolved.service": "12M",
    "systemd-logind.service": "8M",
    "dbus.service": "4M",
    "systemd-journald.service": "16M",
}
EXPECTED = {
    "init.scope": {"Scope": {"MemoryMin": "32M", "CPUWeight": "1000", "IOWeight": "10000"}},
    # The services' parent: what they add up to.
    "system.slice": {"Slice": {"MemoryMin": "268M", "CPUWeight": "1000", "IOWeight": "10000"}},
    # The default reaches each user's slice and each session in it.
    "user.slice": {"Slice": {"MemoryMin": "64M", "DefaultMemoryMin": "64M", "CPUWeight": "1000", "IOWeight": "10000"}},
} | {unit: {"Service": {"MemoryMin": memory}} for unit, memory in SERVICES.items()}


CASES = {
    "as it is": {},
    "just large enough": {"host_reserve_memory": "768MiB"},
    "too small": {"host_reserve_memory": "512MiB"},
}


class Host:
    """A scratch directory for the units, a fake systemctl, and the results of the runs there."""

    def __init__(self, root):
        self.root = root
        self.units = root / "etc/systemd/system"
        self.units.mkdir(parents=True)
        (root / "bin").mkdir()
        (root / "bin/systemctl").write_text(f'#!/bin/sh\necho "$@" >>"{root}/systemctl-$RUN.log"\n')
        (root / "bin/systemctl").chmod(0o755)
        self.results = []

    def drop_ins(self):
        found = {}
        for path in self.units.rglob("*.conf"):
            parser = configparser.ConfigParser(interpolation=None)
            parser.optionxform = str
            parser.read_string(path.read_text())
            found[path.parent.name.removesuffix(".d")] = {name: dict(parser[name]) for name in parser.sections()}
        return found

    def systemctl(self, run):
        """What was asked of systemd in this run."""
        log = self.root / f"systemctl-{run}.log"
        return log.read_text().splitlines() if log.exists() else []


def apply(root, cases, *arguments, again=()):
    """Run the role for {name: settings}. Returns {name: Host}."""
    hosts = {name: Host(root / str(number)) for number, name in enumerate(cases)}
    results = role_cases.results(root, {"name": "host_reserve", "tasks_from": "groups.yml"}, {
        name: role_cases.Case(host.root, {"host_reserve_unit_directory": str(host.units)} | cases[name])
        for name, host in hosts.items()}, *arguments, again=again)
    for name, host in hosts.items():
        host.results = results[name]
    return hosts


@pytest.fixture(scope="module")
def applied(tmp_path_factory):
    """The host of each case, and of a dry run."""
    # A dry run is an option of the whole playbook, so it has one of its own.
    with ThreadPoolExecutor() as pool:
        real = pool.submit(apply, tmp_path_factory.mktemp("reserve"), CASES, again=["as it is"])
        dry = pool.submit(apply, tmp_path_factory.mktemp("dry"), {"a dry run": {}}, "--check")
    return real.result() | dry.result()


def test_the_units_get_their_share_and_systemd_only_reloads(applied):
    host = applied["as it is"]
    first, again = host.results
    assert first.error is None
    # Only resource controls, and only for these units.
    assert host.drop_ins() == EXPECTED
    assert host.systemctl("first") == ["daemon-reload"]

    assert again.error is None
    assert not again.changed
    assert host.systemctl("again") == []


def test_a_dry_run_changes_nothing(applied):
    host = applied["a dry run"]
    [result] = host.results
    assert result.error is None
    assert host.drop_ins() == {}
    assert host.systemctl("first") == []


def test_systemd_accepts_the_settings(applied, tool, tmp_path):
    host = applied["as it is"]
    assert host.results[0].error is None
    units = tmp_path / "etc/systemd/system"
    shutil.copytree(host.units, units)
    for unit in ["system.slice", "user.slice", *SERVICES]:
        kind = "" if unit.endswith(".slice") else "[Service]\nExecStart=/bin/sh\n"
        (units / unit).write_text(f"[Unit]\nDescription=Test\nDefaultDependencies=no\n{kind}")
    (tmp_path / "bin").mkdir()
    shutil.copy(host.root / "bin/systemctl", tmp_path / "bin/sh")
    result = subprocess.run(
        [tool("systemd-analyze"), "verify", "--man=no", f"--root={tmp_path}", "system.slice", "user.slice", *SERVICES],
        text=True, check=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    # An unknown or invalid setting is only a warning.
    assert (result.returncode, result.stdout) == (0, "")


def test_what_is_protected_may_be_half_of_the_reserve(applied):
    [result] = applied["just large enough"].results
    assert result.error is None


def test_the_role_stops_if_the_rest_gets_less_than_half_of_the_reserve(applied):
    host = applied["too small"]
    [result] = host.results
    assert "364 MiB" in result.error
    assert "host_reserve_memory" in result.error
    assert host.drop_ins() == {}
