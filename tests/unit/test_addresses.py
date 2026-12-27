"""Where Ansible connects to for each host, with and without the LAN fallback.

Ansible really connects to every host in the inventory, but to fake `ssh` and
`incus` commands that only write down what they were asked for.
"""

import json
import os
import shutil
import subprocess

import pytest
from render import REPO

TAILSCALE = "homeserver.tail1a72b9.ts.net"
CONTAINERS = {"db": "homeserver:db", "garage": "homeserver:garage"}

# Ansible first asks ssh whether it knows ControlPersist.
FAKE = """#!/usr/bin/env python3
import json, os, sys
command, *args = sys.argv
if args != ["-o", "ControlPersist"]:
    with open(os.environ["CONNECTIONS"], "a") as log:
        log.write(json.dumps([os.path.basename(command), *args]) + "\\n")
"""


@pytest.fixture
def connections(tmp_path):
    """connections(<arguments of ansible>): the address used for each host, by host name."""
    # Without the Vault file: it can't be read here, and isn't needed.
    shutil.copytree(REPO / "inventory", tmp_path / "inventory", ignore=shutil.ignore_patterns("vault.yml"))
    (tmp_path / "ansible.cfg").write_text("")
    fakes = tmp_path / "bin"
    fakes.mkdir()
    for name in ("ssh", "incus"):
        (fakes / name).write_text(FAKE)
        (fakes / name).chmod(0o755)
    log = tmp_path / "connections"

    def connections(*args, inventory=("hosts.yml",)):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANSIBLE_")}
        env |= {
            "HOME": str(tmp_path),
            "PATH": f"{fakes}:{os.environ['PATH']}",
            "ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg"),
            "ANSIBLE_INVENTORY": ",".join(str(tmp_path / "inventory" / name) for name in inventory),
            "ANSIBLE_SSH_EXECUTABLE": str(fakes / "ssh"),
            "CONNECTIONS": str(log),
        }
        found = {}
        for host in ("homeserver", "db", "garage"):
            log.write_text("")
            run = subprocess.run(
                ["ansible", host, "-m", "ansible.builtin.raw", "-a", "true", *args],
                cwd=tmp_path, env=env, text=True, check=False, capture_output=True,
            )
            assert run.returncode == 0, run.stdout + run.stderr
            [(command, *words)] = map(json.loads, log.read_text().splitlines())
            # ssh <options> <address> <command>, incus <options> exec <remote>:<instance> -- <command>
            found[host] = words[-2] if command == "ssh" else words[words.index("exec") + 1]
        return found

    return connections


def test_a_normal_run_reaches_the_server_over_tailscale(connections):
    assert connections() == {"homeserver": TAILSCALE} | CONTAINERS


def test_the_lan_fallback_changes_only_the_servers_address(connections):
    assert connections("-e", "homeserver_address=192.168.0.62") == {"homeserver": "192.168.0.62"} | CONTAINERS


def test_ci_reaches_only_its_own_server(connections):
    assert connections(inventory=("hosts.yml", "ci.yml")) == {"homeserver": "198.51.100.2"} | CONTAINERS
