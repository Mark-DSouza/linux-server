"""The settings of overload.yml, as Ansible gives them to roles/loadtest/files/overload."""

import json
import os
import subprocess

import pytest
import yaml
from overload_server import Server
from render import REPO

ROLE = REPO / "roles/loadtest"
# What homeserver-loadtest/tests/overload.py and from_wsl.py know.
KNOWN = {"seconds", "minutes", "containers", "loops", "memory_mib", "processes", "writers", "fill_gib", "services", "launches", "backup", "from_wsl"}


@pytest.fixture(scope="module")
def settings(tmp_path_factory):
    """settings(**changed): what the program gets on stdin."""
    root = tmp_path_factory.mktemp("settings")
    (root / "play.yml").write_text(yaml.safe_dump([{
        "hosts": "localhost", "connection": "local", "gather_facts": False,
        "vars": {"ansible_user": "root", "ansible_host": "homeserver"},
        "vars_files": [str(path) for path in (
            REPO / "inventory/group_vars/all/vars.yml", REPO / "roles/pgbackrest/defaults/main.yml", ROLE / "defaults/main.yml", ROLE / "vars/main.yml")],
        "tasks": [{"ansible.builtin.copy": {"content": "{{ loadtest_overload_settings | to_json }}", "dest": f"{root}/settings"}}],
    }]))
    env = {name: value for name, value in os.environ.items() if not name.startswith("ANSIBLE_")}
    (root / "ansible.cfg").write_text("")
    # The version comes from the repo that the playbook is in.
    subprocess.run(["git", "init", "--quiet"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test", "commit", "--quiet", "--allow-empty", "--message=test"], cwd=root, check=True)

    def settings(**changed):
        done = subprocess.run(["ansible-playbook", "play.yml", "-e", json.dumps(changed)], cwd=root, env=env, text=True, capture_output=True, check=False)
        assert done.returncode == 0, done.stdout + done.stderr
        return json.loads((root / "settings").read_text())

    return settings


def test_one_some_or_all(settings):
    everything = settings()
    assert list(everything["overloads"]) == [
        "cpu", "memory", "processes", "disk_speed", "disk_space", "network", "db_connections", "creating_containers", "everything", "backup"]
    assert list(settings(overloads="memory,cpu")["overloads"]) == ["memory", "cpu"]
    assert everything["server"] == "root@homeserver"
    # The rest of a load test's settings, with less data.
    assert everything["loadtest"]["db"]["scale"] == 10
    assert everything["loadtest"]["db"]["container"] == "db"
    assert everything["loadtest"]["garage"]["small"] == {"kib": 128, "count": 512}


def test_the_overloads_stay_within_the_rules(settings):
    overloads = settings()["overloads"]
    for name, what in overloads.items():
        assert set(what) <= KNOWN, name
        # Preparing takes a while, and everything on the server ends by then.
        assert what["seconds"] + 180 <= what["minutes"] * 60, name
        # The kernel has room for about 11,700 on the laptop.
        assert what.get("containers", 0) * what.get("processes", 0) <= 10_000, name
    # A session fits between the end of one nightly backup and the start of the next, and the load itself in half an hour.
    assert sum(what["minutes"] for what in overloads.values()) <= 120
    assert sum(what["seconds"] for what in overloads.values()) <= 1800
    # It makes a real one, and can fail.
    assert list(overloads)[-1] == "backup"


def test_the_program_takes_them(settings, tmp_path):
    server = Server(tmp_path / "server")
    server.set("load-takes", "0")
    given = settings(overloads="cpu,disk_space")
    server.settings = given | {name: server.settings[name] for name in ("sessions", "results", "psql", "probe_every_s", "write_every_s")}
    server.session()
    assert server.status == 0, server.output
    assert json.loads((server.root / "started-2").read_text())["overload"]["fill_gib"] == 5
