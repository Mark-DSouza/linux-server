"""test_every_template_has_a_test does its job, tried on a copy of the project."""

import shutil
import subprocess

import pytest
from render import REPO


@pytest.fixture
def check(tmp_path):
    """check(path): the coverage test's result once a role has a template at that path."""
    def check(path=None):
        shutil.copytree(REPO / "roles", tmp_path / "roles")
        shutil.copytree(REPO / "tests/unit", tmp_path / "tests/unit", ignore=shutil.ignore_patterns("__pycache__"))
        if path:
            (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / path).write_text("new\n")
        return subprocess.run(
            ["pytest", "-q", "-p", "no:cacheprovider", "-k", "test_every_template_has_a_test",
             "tests/unit/test_templates.py"],
            cwd=tmp_path, capture_output=True, text=True, check=False,
        )

    return check


def test_passes_when_every_template_has_a_test(check):
    result = check()
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(("path", "name"), [
    ("roles/base/templates/new.conf.j2", "base/new.conf.j2"),
    ("roles/base/templates/sub/new.conf.j2", "base/sub/new.conf.j2"),
    ("roles/base/templates/no-suffix.conf", "base/no-suffix.conf"),
    ("roles/newrole/templates/new.conf.j2", "newrole/new.conf.j2"),
    ("roles/base/files/new.conf.j2", "roles/base/files/new.conf.j2"),
])
def test_fails_for_a_template_without_a_test(check, path, name):
    result = check(path)
    assert result.returncode == 1
    assert f"Add a test marked @template(...) for {name}" in result.stdout
