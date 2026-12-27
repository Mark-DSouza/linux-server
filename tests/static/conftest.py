import os
import subprocess
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parents[1]
# How a script of the test target knows that it is on a CI runner.
CI = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}


@pytest.fixture
def run(tmp_path):
    """Run a script from tests/ in the temporary repo, as tests/check would in the real one."""

    def run(script, *args, **kwargs):
        env = os.environ | kwargs.pop("env", {})
        return subprocess.run(
            [TESTS / script, *args], cwd=tmp_path, env=env, text=True, check=False,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kwargs,
        )

    return run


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
def repo(tmp_path):
    """An empty Git repo; repo(path, text) commits a file to it, and repo.git(...) runs Git in it."""
    git_env = os.environ | {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }

    def git(*args):
        done = subprocess.run(["git", *args], cwd=tmp_path, env=git_env, check=True, capture_output=True, text=True)
        return done.stdout.strip()

    def commit(path, text):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        git("add", "-A")
        git("commit", "-m", f"change {path}")

    git("init", "-b", "main")
    commit.git = git
    return commit
