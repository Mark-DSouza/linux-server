"""roles/incus/tasks/settings.yml: the default limits, and the container total worked out from the RAM.

The tasks really run, against a fake `incus` with a few containers. Like Incus 6.0, it
refuses a total while a container has no cap, or while the caps add up to more.
tests/integration/incus does it with the real one.
"""

import json
import os
import subprocess
import sys

import pytest
import yaml
from render import REPO

MIB = 1024 * 1024
LAPTOP = 3046  # MiB of usable RAM, as Ansible reads it
SERVICES = {"db": "512MiB", "garage": "256MiB"}
OTHER_LIMITS = {"limits.processes": "500", "limits.cpu.allowance": "5%"}

# state.json: `containers` (name: cap, or null without one of its own), `default` (the default profile's cap),
# `limits` (its other limits) and `total`.
FAKE = """
import json, sys
from pathlib import Path

here = Path(__file__).parent
state = json.loads((here / "state.json").read_text())
args = sys.argv[1:]
caps = {name: cap or state["default"] for name, cap in state["containers"].items()}
used = sum(int(cap.removesuffix("MiB")) for cap in caps.values() if cap and not cap.endswith("%"))

def change(**new):
    with (here / "changes").open("a") as log:
        log.write(" ".join(args) + "\\n")
    (here / "state.json").write_text(json.dumps(state | new))

match args:
    case ["storage", "show", "default"]:
        pass
    case ["query", "/1.0/projects/default/state"]:
        print(json.dumps({"resources": {"memory": {"Limit": -1, "Usage": used * 1024 * 1024}}}))
    case ["list", "--format=csv", "--columns=n,limits.memory"]:
        print("\\n".join(f"{name},{cap or ''}" for name, cap in caps.items()))
    case ["query", "/1.0/profiles/default"]:
        cap = {"limits.memory": state["default"]} if state["default"] else {}
        print(json.dumps({"name": "default", "config": state["limits"] | cap}))
    case ["project", "get", "default", "limits.memory"]:
        print(state["total"] or "")
    case ["admin", "init", "--preseed"]:
        import yaml
        [profile] = yaml.safe_load(sys.stdin)["profiles"]
        limits = profile["config"]
        change(default=limits.pop("limits.memory"), limits=limits)
    case ["project", "set", "default", setting]:
        total = setting.removeprefix("limits.memory=")
        if not all(caps.values()):
            sys.exit("Error: an instance has no limits.memory config, either directly or via a profile")
        if int(total.removesuffix("MiB")) < used:
            sys.exit("Error: limits.memory is too low")
        change(total=total)
    case _:
        sys.exit(f"unexpected: {args}")
"""


class Server:
    def __init__(self, root):
        self.root = root
        (root / "incus").write_text(f"#!{sys.executable}\n{FAKE}")
        (root / "incus").chmod(0o755)
        (root / "ansible.cfg").write_text("")

    def apply(self, *arguments, ram=LAPTOP, **settings):
        """Run the tasks, and return the output if they fail."""
        (self.root / "play.yml").write_text(yaml.safe_dump([{
            "hosts": "localhost", "gather_facts": False,
            "vars_files": [str(REPO / "inventory/group_vars/all/vars.yml")],
            "tasks": [
                {"ansible.builtin.set_fact": {"ansible_memtotal_mb": ram, "cacheable": True}},
                {"ansible.builtin.import_role": {"name": "incus", "tasks_from": "settings.yml"}},
            ],
        }]))
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANSIBLE_")} | {
            "ANSIBLE_CONFIG": str(self.root / "ansible.cfg"), "ANSIBLE_ROLES_PATH": str(REPO / "roles"),
            "ANSIBLE_CALLBACK_PLUGINS": str(REPO / "callback_plugins"), "PATH": f"{self.root}:{os.environ['PATH']}"}
        variables = {"ansible_python_interpreter": sys.executable, "incus_preseed": {"changed": False}} | settings
        run = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", "-c", "local", "-e", json.dumps(variables), "play.yml", *arguments],
            cwd=self.root, env=env, text=True, check=False, capture_output=True)
        assert run.returncode in (0, 2), run.stdout + run.stderr
        self.output = run.stdout
        return " ".join(run.stdout.split()) if run.returncode else None

    def changes(self):
        """The commands that changed something, since the last call."""
        log = self.root / "changes"
        lines = log.read_text().splitlines() if log.exists() else []
        log.unlink(missing_ok=True)
        return lines


@pytest.fixture
def server(tmp_path):
    """server(containers, default, total, limits): a server with this state."""
    def server(containers=SERVICES, default="256MiB", total="2022MiB", limits=OTHER_LIMITS):
        state = {"containers": containers, "default": default, "total": total, "limits": limits}
        (tmp_path / "state.json").write_text(json.dumps(state))
        return Server(tmp_path)

    return server


def test_the_total_is_the_ram_minus_the_host_reserve(server):
    server = server(total=None)
    assert server.apply() is None
    assert server.changes() == ["project set default limits.memory=2022MiB"]
    assert server.apply() is None
    assert server.changes() == []


@pytest.mark.parametrize(("ram", "settings", "total"), [
    (LAPTOP, {"host_reserve_memory": "768MiB"}, "2278MiB"),
    (3366, {}, "2342MiB"),
])
def test_another_reserve_or_other_ram_changes_the_total(server, ram, settings, total):
    server = server()
    assert server.apply(ram=ram, **settings) is None
    assert server.changes() == [f"project set default limits.memory={total}"]


def test_containers_without_a_cap_get_the_default_before_the_total_is_set(server):
    server = server(SERVICES | {"old": None}, default=None, total=None)
    assert server.apply() is None
    assert server.changes() == ["admin init --preseed", "project set default limits.memory=2022MiB"]


@pytest.mark.parametrize("limits", [
    # From before these limits, or from a run that was cut off just after it wrote the preseed.
    {},
    OTHER_LIMITS | {"limits.processes": "5000"},
])
def test_another_limit_that_differs_is_applied(server, limits):
    server = server(limits=limits)
    assert server.apply() is None
    assert server.changes() == ["admin init --preseed"]
    assert server.apply() is None
    assert server.changes() == []


def test_a_setting_that_the_role_does_not_have_is_left_alone(server):
    server = server(limits=OTHER_LIMITS | {"user.note": "mine"})
    assert server.apply() is None
    assert server.changes() == []


def test_a_dry_run_reports_both(server):
    server = server(SERVICES | {"old": None}, default=None, total=None)
    assert server.apply("--check") is None
    assert server.changes() == []
    _, _, summary = server.output.partition("DRY RUN: ")
    assert [line.rpartition(" : ")[2] for line in summary.strip().splitlines()[1:]] == [
        "Initialise Incus from the preseed", "Set the container total"]


@pytest.mark.parametrize("containers", [
    {"web": "1255MiB"},
    # With the default of 256 MiB that it's about to get.
    {"web": "1000MiB", "old": None},
])
def test_the_run_stops_before_any_change_if_the_containers_dont_fit(server, containers):
    server = server(SERVICES | containers, default=None, total=None)
    message = server.apply()
    assert "container total of 2022MiB" in message
    for name, cap in (SERVICES | containers).items():
        assert f"{name} {cap or 'none (gets 256MiB)'}" in message
    assert "host_reserve_memory" in message
    assert server.changes() == []


def test_containers_that_just_fit_are_accepted(server):
    assert server(SERVICES | {"web": "1254MiB"}, total=None).apply() is None


def test_the_run_stops_at_a_cap_in_percent(server):
    """Incus can't add those up, and refuses the total."""
    server = server(SERVICES | {"web": "10%"}, total=None)
    message = server.apply()
    assert "web 10%" in message
    assert "percentage" in message
    assert server.changes() == []
