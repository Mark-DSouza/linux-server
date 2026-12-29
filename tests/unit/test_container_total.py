"""roles/incus/tasks/settings.yml: the default limits, and the container total worked out from the RAM.

The tasks really run, against a fake `incus` with a few containers. Like Incus 6.0, it
refuses a total while a container has no cap, or while the caps add up to more.
tests/integration/incus does it with the real one.
"""

import json
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
import role_cases
from render import REPO

LAPTOP = 3046  # MiB of usable RAM, as Ansible reads it
SERVICES = {"db": "512MiB", "garage": "256MiB"}
OTHER_LIMITS = {"boot.autorestart": "true", "limits.processes": "500", "limits.cpu.allowance": "5%"}

# state.json: `containers` (name: cap, or null without one of its own), `default` (the default profile's cap),
# `limits` (its other limits) and `total`.
FAKE = """
import json, os, sys
from pathlib import Path

here = Path(__file__).parent
state = json.loads((here / "state.json").read_text())
args = sys.argv[1:]
caps = {name: cap or state["default"] for name, cap in state["containers"].items()}
used = sum(int(cap.removesuffix("MiB")) for cap in caps.values() if cap and not cap.endswith("%"))

def change(**new):
    with (here / ("changes-" + os.environ["RUN"])).open("a") as log:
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




def case(containers=SERVICES, default="256MiB", total="2022MiB", limits=OTHER_LIMITS, ram=LAPTOP, **settings):
    """A server with this state, and the settings to change."""
    return {"containers": containers, "default": default, "total": total, "limits": limits}, {"ram": ram} | settings


OLD_SERVER = case(SERVICES | {"old": None}, default=None, total=None)
CASES = {
    "no total yet": case(total=None),
    "another reserve": case(host_reserve_memory="768MiB"),
    "other RAM": case(ram=3366),
    "a container without a cap": OLD_SERVER,
    # From before these limits, or from a run that was cut off just after it wrote the preseed.
    "no other limits yet": case(limits={}),
    "another limit differs": case(limits=OTHER_LIMITS | {"limits.processes": "5000"}),
    "a setting that the role doesn't have": case(limits=OTHER_LIMITS | {"user.note": "mine"}),
    "too large": case(SERVICES | {"web": "1255MiB"}, default=None, total=None),
    # With the default of 256 MiB that it's about to get.
    "too large with the default": case(SERVICES | {"web": "1000MiB", "old": None}, default=None, total=None),
    "just fits": case(SERVICES | {"web": "1254MiB"}, total=None),
    "a cap in percent": case(SERVICES | {"web": "10%"}, total=None),
}
AGAIN = ["no total yet", "no other limits yet", "another limit differs"]

ROLE = {"name": "incus", "tasks_from": "settings.yml"}
RAM = {"ansible.builtin.set_fact": {"ansible_memtotal_mb": "{{ ram }}", "cacheable": True}}


def servers(root, cases):
    """The cases for role_cases, each with its fake incus."""
    made = {}
    for number, (name, (state, settings)) in enumerate(cases.items()):
        commands = root / str(number) / "bin"
        commands.mkdir(parents=True)
        (commands / "incus").write_text(f"#!{sys.executable}\n{FAKE}")
        (commands / "incus").chmod(0o755)
        (commands / "state.json").write_text(json.dumps(state))
        made[name] = role_cases.Case(commands.parent, {"incus_preseed": {"changed": False}} | settings)
    return made


def changes(server, run):
    """The commands that changed something in this run."""
    log = server.directory / f"bin/changes-{run}"
    return log.read_text().splitlines() if log.exists() else []


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    """All cases, and a dry run. That is an option of the whole playbook, so it has one of its own."""
    def real():
        root = tmp_path_factory.mktemp("total")
        made = servers(root, CASES)
        return made, role_cases.results(root, ROLE, made, before=[RAM], again=AGAIN)

    def dry():
        root = tmp_path_factory.mktemp("dry")
        made = servers(root, {"a dry run": OLD_SERVER})
        return made["a dry run"], role_cases.output(
            root, ROLE, made, "--check", before=[RAM], ANSIBLE_CALLBACK_PLUGINS=str(REPO / "callback_plugins"))

    with ThreadPoolExecutor() as pool:
        real, dry = pool.submit(real), pool.submit(dry)
    return real.result(), dry.result()


@pytest.fixture(scope="module")
def applied(runs):
    """applied(name, run): the error that stopped this run of a case, if any, and what it had changed."""
    (made, results), _ = runs
    return lambda name, run="first": (
        results[name][["first", "again"].index(run)].error, changes(made[name], run))


def test_the_total_is_the_ram_minus_the_host_reserve(applied):
    assert applied("no total yet") == (None, ["project set default limits.memory=2022MiB"])
    assert applied("no total yet", "again") == (None, [])


@pytest.mark.parametrize(("name", "total"), [("another reserve", "2278MiB"), ("other RAM", "2342MiB")])
def test_another_reserve_or_other_ram_changes_the_total(applied, name, total):
    assert applied(name) == (None, [f"project set default limits.memory={total}"])


def test_containers_without_a_cap_get_the_default_before_the_total_is_set(applied):
    assert applied("a container without a cap") == (
        None, ["admin init --preseed", "project set default limits.memory=2022MiB"])


@pytest.mark.parametrize("name", ["no other limits yet", "another limit differs"])
def test_another_limit_that_differs_is_applied(applied, name):
    assert applied(name) == (None, ["admin init --preseed"])
    assert applied(name, "again") == (None, [])


def test_a_setting_that_the_role_does_not_have_is_left_alone(applied):
    assert applied("a setting that the role doesn't have") == (None, [])


def test_a_dry_run_reports_both(runs):
    _, (server, printed) = runs
    assert "failed=0" in printed
    assert changes(server, "first") == []
    _, _, summary = printed.partition("DRY RUN: ")
    assert [line.rpartition(" : ")[2] for line in summary.strip().splitlines()[1:]] == [
        "Initialise Incus from the preseed", "Set the container total"]


@pytest.mark.parametrize("name", ["too large", "too large with the default"])
def test_the_run_stops_before_any_change_if_the_containers_dont_fit(applied, name):
    message, changed = applied(name)
    assert "container total of 2022MiB" in message
    for container, cap in CASES[name][0]["containers"].items():
        assert f"{container} {cap or 'none (gets 256MiB)'}" in message
    assert "host_reserve_memory" in message
    assert changed == []


def test_containers_that_just_fit_are_accepted(applied):
    assert applied("just fits")[0] is None


def test_the_run_stops_at_a_cap_in_percent(applied):
    """Incus can't add those up, and refuses the total."""
    message, changed = applied("a cap in percent")
    assert "web 10%" in message
    assert "percentage" in message
    assert changed == []
