"""The parts of the test target (tests/target) that can be tried without a server."""

import os
import re

import pytest
import yaml
from conftest import TESTS

CI = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}


# --- Only in CI

@pytest.fixture
def fake(tmp_path):
    """Put a fake command first on PATH; fake(name, script) returns the environment for it."""

    def fake(name, script):
        path = tmp_path / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!/bin/bash\n{script}\n")
        path.chmod(0o755)
        return {"PATH": f"{path.parent}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path)}

    return fake


@pytest.fixture
def guard(run, fake, tmp_path):
    """Source tests/target/lib.sh as this user, in this environment."""

    def guard(user, env):
        script = tmp_path / "script"
        script.write_text(f". {TESTS}/target/lib.sh\necho changing the machine\n")
        return run("/bin/bash", script, env=fake("id", f"echo {user}") | env)

    return guard


def test_a_script_runs_on_a_ci_runner(guard):
    result = guard("runner", CI)
    assert result.returncode == 0, result.stdout
    assert "changing the machine" in result.stdout


@pytest.mark.parametrize(("user", "env"), [
    ("mark", {"GITHUB_ACTIONS": "", "RUNNER_ENVIRONMENT": ""}),
    ("mark", CI),
    ("runner", {**CI, "RUNNER_ENVIRONMENT": "self-hosted"}),
    ("runner", {**CI, "GITHUB_ACTIONS": ""}),
])
def test_a_script_refuses_to_run_anywhere_else(guard, user, env):
    result = guard(user, env)
    assert result.returncode != 0
    assert "only in CI" in result.stdout
    assert "changing the machine" not in result.stdout


# Every script but the one that only reads files.
SCRIPTS = [
    path for folder in ("target", "integration", "e2e") for path in sorted((TESTS / folder).glob("*"))
    if path.is_file() and os.access(path, os.X_OK) and path.name != "checks-ran.py"
]


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: str(path.relative_to(TESTS)))
def test_every_script_starts_with_the_guard(script):
    commands = [
        line for line in script.read_text().splitlines()
        if line and not line.startswith(("#", "set "))
    ]
    assert re.fullmatch(r'\. "\$\(dirname "\$0"\)/(\.\./target/)?lib\.sh"', commands[0])


# --- Applying a layer, with a fake ansible-playbook

@pytest.fixture
def apply(run, fake, tmp_path):
    """Run tests/target/apply; each playbook run does the next of these scripts."""

    def apply(*args, runs):
        state = tmp_path / "homeserver"
        state.mkdir()
        (state / "secrets").write_text("vault_password s3cret-value\n")
        for number, script in enumerate(runs, 1):
            (tmp_path / f"run{number}").write_text(script)
        fake("id", "echo runner")
        env = fake("ansible-playbook", f"""
            printf 'ok\\thost\\t\\tGathering Facts\\n' >"$TARGET_RESULTS"
            echo x >>{tmp_path}/count
            . {tmp_path}/run$(wc -l <{tmp_path}/count)""")
        return run("target/apply", *args, env=env | CI)

    return apply


def outcome(status):
    return f"printf '{status}\\thost\\t\\tInstall ufw\\n' >>\"$TARGET_RESULTS\""


def test_a_layer_whose_second_run_changes_nothing_passes(apply):
    result = apply("--twice", "base", runs=[outcome("changed"), outcome("ok")])
    assert result.returncode == 0, result.stdout


def test_a_layer_whose_second_run_changes_something_fails(apply):
    result = apply("--twice", "base", runs=[outcome("changed"), outcome("changed")])
    assert result.returncode == 1
    assert "Install ufw" in result.stdout


@pytest.mark.parametrize("runs", [[outcome("ok") + "; exit 2"], [outcome("ok"), outcome("ok") + "; exit 2"]])
def test_a_failed_run_fails(apply, runs):
    assert apply("--twice", "base", runs=runs).returncode != 0


def test_a_printed_secret_fails(apply):
    result = apply("base", runs=[outcome("ok") + "; echo password: s3cret-value"])
    assert result.returncode == 1
    assert "contains vault_password" in result.stdout


def test_part_of_a_layer_can_be_left_out_of_both_runs(apply, tmp_path):
    run = outcome("ok") + f"; echo \"$@\" >>{tmp_path}/arguments"
    result = apply("--twice", "--skip", "pgbackrest", "database", runs=[run, run])
    assert result.returncode == 0, result.stdout
    assert (tmp_path / "arguments").read_text() == "site.yml --tags database --skip-tags pgbackrest\n" * 2


def test_a_tag_that_selects_no_task_fails(apply):
    assert apply("bsae", runs=["true"]).returncode == 1


# --- Which verify checks ran

VERIFY = [
    {"name": "Verify: host", "hosts": "all", "tags": ["base"], "tasks": [
        {"name": "read something", "command": "true", "register": "state"},
        {"name": "swap", "command": "true", "register": "check_swap"},
        {"name": "wifi", "command": "true", "register": "check_wifi", "tags": ["laptop"]},
        {"block": [{"name": "disk", "command": "true", "register": "check_disk"}]},
    ]},
    {"name": "Verify: other", "hosts": "all", "tags": "other", "tasks": [
        {"name": "rules", "command": "true", "register": "check_rules", "tags": "firewall"},
    ]},
]
RAN = {"check_swap": "ok", "check_wifi": None, "check_disk": "ok"}


@pytest.fixture
def checks_ran(run, tmp_path):
    """Judge a verify run that had these results, given the list of checks to skip."""

    def checks_ran(results, tags="base", skipped="check_wifi  no Wi-Fi card\n", left_out=()):
        (tmp_path / "verify.yml").write_text(yaml.safe_dump(VERIFY))
        (tmp_path / "skipped").write_text("# Skipped checks\n\n" + skipped)
        rows = [f"{status}\thost\t{name}\ta name\n" for name, status in results.items() if status]
        (tmp_path / "results").write_text("ok\thost\t\tGathering Facts\n" + "".join(rows))
        return run("target/checks-ran.py", tags, "verify.yml", "skipped", "results", *left_out)

    return checks_ran


def test_every_check_ran_except_the_listed_ones(checks_ran):
    result = checks_ran(RAN)
    assert result.returncode == 0, result.stdout
    assert "check_wifi: no Wi-Fi card" in result.stdout


@pytest.mark.parametrize("status", ["skipped", None])
def test_a_check_that_silently_stops_running_fails(checks_ran, status):
    result = checks_ran(RAN | {"check_disk": status})
    assert result.returncode == 1
    assert "check_disk" in result.stdout


def test_a_listed_check_that_runs_fails(checks_ran):
    result = checks_ran(RAN | {"check_wifi": "ok"})
    assert result.returncode == 1
    assert "check_wifi" in result.stdout


def test_a_failed_check_counts_as_run(checks_ran):
    assert checks_ran(RAN | {"check_disk": "failed"}).returncode == 0


def test_a_listed_check_that_verify_does_not_have_fails(checks_ran):
    result = checks_ran(RAN, skipped="check_wifi  no Wi-Fi card\ncheck_gone  renamed\n")
    assert result.returncode == 1
    assert "check_gone" in result.stdout


def test_a_listed_check_needs_a_reason(checks_ran):
    assert checks_ran(RAN, skipped="check_wifi\n").returncode != 0


@pytest.mark.parametrize("tags", ["other", "firewall"])
def test_a_check_is_expected_with_any_of_its_tags(checks_ran, tags):
    assert checks_ran({"check_rules": "ok"}, tags=tags).returncode == 0
    assert checks_ran({}, tags=tags).returncode == 1


def test_all_expects_every_check(checks_ran):
    assert checks_ran(RAN | {"check_rules": "ok"}, tags="all").returncode == 0
    assert checks_ran(RAN, tags="all").returncode == 1


def test_checks_the_test_leaves_out_by_tag_are_not_expected(checks_ran):
    result = checks_ran(RAN, tags="base,other", left_out=["firewall"])
    assert result.returncode == 0, result.stdout
    assert "check_rules" in result.stdout


def test_a_check_left_out_by_tag_that_runs_fails(checks_ran):
    assert checks_ran(RAN | {"check_rules": "ok"}, tags="base,other", left_out=["firewall"]).returncode == 1


def test_leaving_out_a_tag_no_check_has_fails(checks_ran):
    assert checks_ran(RAN, left_out=["firewal"]).returncode == 1


def test_a_tag_that_selects_no_check_fails(checks_ran):
    assert checks_ran({}, tags="bsae").returncode == 1


# --- The results of a playbook run

def test_results_give_each_task_its_outcome(run, tmp_path):
    playbook = [{"hosts": "localhost", "gather_facts": False, "tasks": [
        {"name": "same", "command": "true", "changed_when": False, "register": "check_same"},
        {"name": "changes {{ 1 + 1 }}", "command": "true"},
        {"name": "one of two changes", "command": "true", "loop": [1, 2], "changed_when": "item == 2"},
        {"name": "skipped", "command": "true", "when": False, "register": "check_skipped"},
        {"name": "fails", "command": "false", "ignore_errors": True, "register": "check_fails"},
    ]}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(playbook))
    ansible = next(p for d in os.environ["PATH"].split(":") if os.path.exists(p := f"{d}/ansible-playbook"))
    result = run(ansible, "-c", "local", "-i", "localhost,", "play.yml", env={
        "ANSIBLE_CALLBACK_PLUGINS": str(TESTS / "target" / "callback_plugins"),
        "ANSIBLE_CALLBACKS_ENABLED": "results",
        "TARGET_RESULTS": str(tmp_path / "results"),
    })
    assert result.returncode == 0, result.stdout
    assert [line.split("\t") for line in (tmp_path / "results").read_text().splitlines()] == [
        ["ok", "localhost", "check_same", "same"],
        ["changed", "localhost", "", "changes 2"],
        ["changed", "localhost", "", "one of two changes"],
        ["skipped", "localhost", "check_skipped", "skipped"],
        ["failed", "localhost", "check_fails", "fails"],
    ]
