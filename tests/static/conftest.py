import os
import subprocess
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parents[1]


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
def repo(tmp_path):
    """An empty Git repo; repo(path, text) commits a file to it."""
    git_env = os.environ | {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, env=git_env, check=True, capture_output=True)

    def commit(path, text):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        git("add", "-A")
        git("commit", "-m", f"change {path}")

    git("init", "-b", "main")
    return commit
