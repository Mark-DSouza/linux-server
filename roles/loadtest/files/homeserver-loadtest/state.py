"""The files a load test keeps on the server, below LOADTEST_ROOT (/, except in the unit tests)."""

import contextlib
import fcntl
import json
import os
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(os.environ.get("LOADTEST_ROOT", "/"))
STATE = ROOT / "var/lib/homeserver-loadtest"
# The settings and results of the test that runs, until its clean-up.
CURRENT = STATE / "current.json"
# What it created, or was about to: one [kind, name, id, details, keep] per line. See created.py.
CREATED = STATE / "created"
# What all tests so far have written to the disk, in bytes.
WRITTEN = STATE / "written"
# Finished results, until WSL has fetched them.
RESULTS = STATE / "results"
# How long the last SSH login from WSL took, in seconds. WSL writes it with each new login.
LOGIN = ROOT / "run/homeserver-loadtest/ssh-login"
# What a test wants WSL to do, and the answer: see Run.ask_wsl.
WSL_WANTED = LOGIN.with_name("wsl-wanted")
WSL_ANSWER = LOGIN.with_name("wsl-answer")
# The logins that WSL needs for an overload, and its answer that the load may begin: see tests/overload.py.
OVERLOAD = LOGIN.with_name("overload.json")
OVERLOAD_BEGIN = LOGIN.with_name("overload-begin")


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def replace(path, content):
    """Write a file that is always complete, also when the writer is killed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_name(path.name + ".new")
    new.write_text(content)
    new.replace(path)


def save(settings, results):
    replace(CURRENT, json.dumps([settings, results]))


def load():
    """The settings and results of the current test, or None."""
    return json.loads(CURRENT.read_text()) if CURRENT.exists() else None


def forget():
    CURRENT.unlink()


def written():
    return int(WRITTEN.read_text()) if WRITTEN.exists() else 0


@contextlib.contextmanager
def lock():
    """One clean-up at a time."""
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "lock").open("w") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        yield
