"""roles/loadtest/files/watch-run: waits in WSL for a load test, and tells the server how long each SSH login takes."""

import json
import os
import re
import subprocess
import time
from pathlib import Path

import pytest
from render import REPO

WATCH = REPO / "roles/loadtest/files/watch-run"


@pytest.fixture
def watch(tmp_path):
    """watch(*logins): the result of a run in which ssh behaves like this, one after another, and what the server was told.

    A login is the unit's state, `refused`, `slow` (active, but after a second), `network` (a test wants
    it measured, for 1 second in each direction), `no-network` (the same, but it can't be), or something else that a test wants.
    """
    def watch(*logins, **env):
        (tmp_path / "logins").write_text("\n".join(logins) + "\n")
        (tmp_path / "ssh").write_text(f"""#!/bin/sh
cd {tmp_path}
case $* in
  *ssh-login*) ;;
  # What measure-network does on the server, and its answer.
  *) for command; do :; done; exec bash -c "$(printf %s "$command" | sed 's|/run/homeserver-loadtest|{tmp_path}|g')" ;;
esac
printf '%s\\n' "$*" >>calls
login=$(head -n 1 logins)
[ "$(wc -l <logins)" -eq 1 ] || sed -i 1d logins
case $login in
  refused) echo "ssh: connect to host homeserver port 22: Network is unreachable" >&2; exit 255 ;;
  slow) sleep 1; echo active ;;
  network) printf 'active\\nnetwork 1\\n' ;;
  no-network) printf 'active\\nnetwork nonsense\\n' ;;
  "db "* | "reboot "*) printf 'active\\n%s\\n' "$login" ;;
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


def test_it_measures_the_network_when_a_test_wants_it(watch, tmp_path):
    run, told = watch("network", "active", "inactive")
    assert run.returncode == 0, run.stderr
    assert len(told) == 3
    measured = json.loads((tmp_path / "wsl-answer").read_text())
    assert 0 < measured["delay_ms"]["average"] < 100
    assert measured["delay_ms"]["average"] <= 2 * measured["delay_ms"]["p95"]
    # This machine talks to itself.
    assert measured["to_server_mbit"] > 100
    assert measured["to_wsl_mbit"] > 100


def test_a_network_that_can_not_be_measured_gives_an_empty_answer(watch, tmp_path):
    run, _ = watch("no-network", "inactive")
    assert run.returncode == 0
    assert (tmp_path / "wsl-answer").read_text().strip() == ""


def test_it_ends_with_the_playbook_it_belongs_to(watch, tmp_path):
    """Ansible runs it in a session of its own, so it survives a closed terminal or a killed ansible-playbook."""
    run, _ = watch("inactive")
    assert run.returncode == 0
    (tmp_path / "logins").write_text("active\n")
    playbook = tmp_path / "ansible-playbook"
    playbook.write_text(f"#!/bin/bash\nsetsid bash -c '{WATCH} root@homeserver; echo $? >ended' & wait\n")
    playbook.chmod(0o755)
    with subprocess.Popen([playbook], cwd=tmp_path, env=os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}", "WATCH_EVERY": "0.1"},
                          stderr=subprocess.DEVNULL) as process:
        time.sleep(1)
        assert not (tmp_path / "ended").exists()
        process.kill()
    until = time.monotonic() + 20
    while not (tmp_path / "ended").exists() or not (tmp_path / "ended").read_text():
        assert time.monotonic() < until, "it goes on alone"
        time.sleep(0.05)
    assert (tmp_path / "ended").read_text() == "1\n"


def test_it_gives_up_when_the_server_stays_away(watch):
    run, _ = watch("active", "refused", WATCH_GIVE_UP="1", WATCH_EVERY="0.3")
    assert run.returncode == 1
    assert "stops and cleans up by itself" in run.stderr
    assert "--tags results" in run.stderr


def test_it_puts_load_on_a_service_when_a_test_wants_it(watch, tmp_path):
    (tmp_path / "wsl-wanted").write_text("")
    run, told = watch('db {"seconds": 1}', "active", "inactive", PSQL="/bin/false")
    assert run.returncode == 0, run.stderr
    # It couldn't, and says so. test_loadtest_from_wsl.py has what it does when it can.
    assert (tmp_path / "wsl-answer").read_text().strip() == ""
    assert not (tmp_path / "wsl-wanted").exists()
    assert len(told) == 3


def test_the_server_can_not_make_wsl_do_anything_else(watch, tmp_path):
    run, _ = watch("reboot now", "inactive")
    assert run.returncode == 0
    assert "doesn't know" in run.stderr
    assert (tmp_path / "wsl-answer").read_text().strip() == ""


def test_the_load_from_wsl_ends_with_the_playbook(watch, tmp_path):
    run, _ = watch("inactive")
    assert run.returncode == 0
    settings = {"host": "", "port": 1, "database": "", "user": "", "password": "", "scale": 1, "seconds": 60}
    (tmp_path / "logins").write_text(f"db {json.dumps(settings)}\n")
    # One that goes on until it's told to stop.
    (tmp_path / "psql").write_text(f"#!/bin/bash\necho $$ >{tmp_path}/load\nexec sleep 60\n")
    (tmp_path / "psql").chmod(0o755)
    playbook = tmp_path / "ansible-playbook"
    playbook.write_text(f"#!/bin/bash\nsetsid {WATCH} root@homeserver & wait\n")
    playbook.chmod(0o755)
    env = os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}", "WATCH_EVERY": "0.1", "PSQL": str(tmp_path / "psql")}
    until = time.monotonic() + 20
    with subprocess.Popen([playbook], cwd=tmp_path, env=env, stderr=subprocess.DEVNULL) as process:
        try:
            while not (tmp_path / "load").exists() or not (tmp_path / "load").read_text().strip():
                assert time.monotonic() < until, "the load doesn't start"
                time.sleep(0.05)
            load = Path(f"/proc/{(tmp_path / 'load').read_text().strip()}")
            assert load.exists()
        finally:
            process.kill()  # also when the test fails, or it would wait for it for ever
    while load.exists():
        assert time.monotonic() < until, "the load goes on alone"
        time.sleep(0.05)
