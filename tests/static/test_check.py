"""tests/check, the command that runs the checks."""

import shutil

import pytest
from conftest import TESTS


@pytest.fixture
def checks(tmp_path, run):
    """A copy of tests/check with its own checks: checks({"group/name": script}, *args)."""
    (tmp_path / "tests").mkdir()
    shutil.copy(TESTS / "check", tmp_path / "tests/check")
    setup = tmp_path / "tests/setup"
    setup.write_text("#!/bin/sh\necho /nonexistent\n")
    setup.chmod(0o755)

    def checks(scripts, *args):
        for name, body in scripts.items():
            script = tmp_path / "tests/checks" / name
            script.parent.mkdir(parents=True, exist_ok=True)
            script.write_text(f"#!/bin/sh\n{body}\n")
            script.chmod(0o755)
        return run(tmp_path / "tests/check", *args)

    return checks


def test_passes_when_every_check_passes(checks):
    result = checks({"static/a": "true", "unit/b": "true"})
    assert result.returncode == 0
    assert "static/a" in result.stdout and "unit/b" in result.stdout


def test_one_failure_fails_the_run_and_shows_its_output(checks):
    result = checks({"static/a": "echo the reason; exit 3", "static/b": "true"})
    assert result.returncode == 1
    assert "FAILED static/a" in result.stdout
    assert "the reason" in result.stdout


def test_runs_only_the_named_group_or_check(checks):
    scripts = {"static/a": "true", "static/b": "exit 1", "unit/c": "exit 1"}
    assert checks(scripts, "static/a").returncode == 0
    assert checks(scripts, "static").returncode == 1


def test_an_unknown_name_is_an_error_not_an_empty_pass(checks):
    assert checks({"static/a": "true"}, "statik").returncode != 0


def test_a_check_that_is_not_executable_is_an_error(checks, tmp_path):
    checks({"static/a": "true"})
    (tmp_path / "tests/checks/static/a").chmod(0o644)
    assert checks({}).returncode != 0


def test_checks_never_see_the_real_vault_password(checks):
    result = checks({"static/a": 'cat "$ANSIBLE_VAULT_PASSWORD_FILE"; exit 1'})
    assert "not-the-real-password" in result.stdout
