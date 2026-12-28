"""roles/loadtest/files/watch-run: waits in WSL for a load test, and tells the server how long each SSH login takes."""

import os
import re
import subprocess

import pytest
from render import REPO

WATCH = REPO / "roles/loadtest/files/watch-run"


@pytest.fixture
def watch(tmp_path):
    """watch(*logins): the result of a run in which ssh behaves like this, one after another, and what the server was told.

    A login is the unit's state, `refused`, or `slow`: active, but after a second.
    """
    def watch(*logins, **env):
        (tmp_path / "logins").write_text("\n".join(logins) + "\n")
        (tmp_path / "ssh").write_text(f"""#!/bin/sh
cd {tmp_path}
printf '%s\\n' "$*" >>calls
login=$(head -n 1 logins)
[ "$(wc -l <logins)" -eq 1 ] || sed -i 1d logins
case $login in
  refused) echo "ssh: connect to host homeserver port 22: Network is unreachable" >&2; exit 255 ;;
  slow) sleep 1; echo active ;;
  *) echo "$login"; [ "$login" = active ] || exit 3 ;;
esac
""")
        (tmp_path / "ssh").chmod(0o755)
        run = subprocess.run(
            [WATCH, "root@homeserver"], env=os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}", "WATCH_EVERY": "0"} | env,
            text=True, capture_output=True, check=False, timeout=60)
        told = [re.search(r"echo '(.*?)' *>\S*ssh-login", call)[1] for call in (tmp_path / "calls").read_text().splitlines()]
        return run, told

    return watch


def test_it_waits_until_the_test_and_its_clean_up_are_done(watch):
    run, told = watch("active", "active", "deactivating", "inactive")
    assert run.returncode == 0
    assert len(told) == 4


def test_the_server_is_told_how_long_the_login_before_took(watch):
    _, told = watch("slow", "active", "inactive")
    assert told[0] == ""
    assert 1 <= float(told[1]) < 10
    assert float(told[2]) < float(told[1])


def test_a_login_that_failed_counts_as_a_very_slow_one(watch):
    run, told = watch("active", "refused", "active", "inactive")
    assert run.returncode == 0
    assert told[2] == "30"


def test_it_gives_up_when_the_server_stays_away(watch):
    run, _ = watch("active", "refused", WATCH_GIVE_UP="1", WATCH_EVERY="0.3")
    assert run.returncode == 1
    assert "stops and cleans up by itself" in run.stderr
    assert "--tags results" in run.stderr
