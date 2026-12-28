"""roles/host_reserve: which units get what, and that applying it only reloads systemd.

The tasks really run, into a scratch directory and with a fake `systemctl`. What the
kernel then does with the settings is up to tests/integration/host-reserve.
"""

import configparser
import json
import os
import shutil
import subprocess
import sys

import pytest
import yaml
from render import REPO

# The host's memory and CPU, as MemoryMin and CPUWeight.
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
    "init.scope": {"Scope": {"MemoryMin": "32M", "CPUWeight": "1000"}},
    # The services' parent: what they add up to.
    "system.slice": {"Slice": {"MemoryMin": "268M", "CPUWeight": "1000"}},
    # The default reaches each user's slice and each session in it.
    "user.slice": {"Slice": {"MemoryMin": "64M", "DefaultMemoryMin": "64M", "CPUWeight": "1000"}},
} | {unit: {"Service": {"MemoryMin": memory}} for unit, memory in SERVICES.items()}


class Host:
    def __init__(self, root):
        self.root = root
        self.units = root / "etc/systemd/system"
        self.units.mkdir(parents=True)
        (root / "bin").mkdir()
        (root / "bin/systemctl").write_text(f'#!/bin/sh\necho "$@" >>{root}/systemctl.log\n')
        (root / "bin/systemctl").chmod(0o755)
        (root / "ansible.cfg").write_text("")
        (root / "play.yml").write_text(yaml.safe_dump([{
            "hosts": "localhost", "gather_facts": False, "roles": ["host_reserve"],
            "vars_files": [str(REPO / "inventory/group_vars/all/vars.yml")],
        }]))

    def apply(self, *arguments, **settings):
        """Run the role. Returns its output, and whether it succeeded."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANSIBLE_")} | {
            "ANSIBLE_CONFIG": str(self.root / "ansible.cfg"), "ANSIBLE_ROLES_PATH": str(REPO / "roles"),
            "PATH": f"{self.root}/bin:{os.environ['PATH']}"}
        variables = {"ansible_python_interpreter": sys.executable, "host_reserve_unit_directory": str(self.units)} | settings
        run = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", "-c", "local", "-e", json.dumps(variables), "play.yml", *arguments],
            cwd=self.root, env=env, text=True, check=False, capture_output=True)
        assert run.returncode in (0, 2), run.stdout + run.stderr
        return " ".join(run.stdout.split()), run.returncode == 0

    def drop_ins(self):
        found = {}
        for path in self.units.rglob("*.conf"):
            parser = configparser.ConfigParser(interpolation=None)
            parser.optionxform = str
            parser.read_string(path.read_text())
            found[path.parent.name.removesuffix(".d")] = {name: dict(parser[name]) for name in parser.sections()}
        return found

    def systemctl(self):
        """What was asked of systemd, since the last call."""
        log = self.root / "systemctl.log"
        lines = log.read_text().splitlines() if log.exists() else []
        log.unlink(missing_ok=True)
        return lines


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


def test_the_units_get_their_share_and_systemd_only_reloads(host):
    output, succeeded = host.apply()
    assert succeeded, output
    # Only resource controls, and only for these units.
    assert host.drop_ins() == EXPECTED
    assert host.systemctl() == ["daemon-reload"]

    output, succeeded = host.apply()
    assert succeeded, output
    assert "changed=0" in output
    assert host.systemctl() == []


def test_a_dry_run_changes_nothing(host):
    output, succeeded = host.apply("--check")
    assert succeeded, output
    assert host.drop_ins() == {}
    assert host.systemctl() == []


def test_systemd_accepts_the_settings(host, tool, tmp_path):
    output, succeeded = host.apply()
    assert succeeded, output
    for unit in ["system.slice", "user.slice", *SERVICES]:
        kind = "" if unit.endswith(".slice") else "[Service]\nExecStart=/bin/sh\n"
        (host.units / unit).write_text(f"[Unit]\nDescription=Test\nDefaultDependencies=no\n{kind}")
    shutil.copy(host.root / "bin/systemctl", tmp_path / "bin/sh")
    result = subprocess.run(
        [tool("systemd-analyze"), "verify", "--man=no", f"--root={tmp_path}", "system.slice", "user.slice", *SERVICES],
        text=True, check=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    # An unknown or invalid setting is only a warning.
    assert (result.returncode, result.stdout) == (0, "")


@pytest.mark.parametrize(("reserve", "fits"), [("768MiB", True), ("512MiB", False)])
def test_what_is_protected_leaves_half_of_the_reserve_for_the_rest(host, reserve, fits):
    output, succeeded = host.apply(host_reserve_memory=reserve)
    assert succeeded is fits, output
    if not fits:
        assert "364 MiB" in output
        assert "host_reserve_memory" in output
        assert host.drop_ins() == {}
