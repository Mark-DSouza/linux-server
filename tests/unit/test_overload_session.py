"""roles/loadtest/files/overload: a session from beginning to end, with a fake server. test_overload_verdict.py has the judging."""

import json
import os
import signal
import subprocess
import time

import pytest
from overload_server import HEALTHY, PROGRAM, UNHEALTHY, Server


@pytest.fixture
def server(tmp_path):
    server = Server(tmp_path / "server")
    yield server
    if server.running and server.running.poll() is None:
        server.running.kill()
        server.running.wait()


def test_an_overload_that_the_server_takes_passes_and_cleans_up(server):
    server.begin()
    server.more_writes()
    verdict = server.end()
    assert (verdict["verdict"], verdict["failures"], verdict["undecided"]) == ("pass", [], []), server.output
    assert verdict["why"] == "the server ended it"
    assert server.status == 0
    assert verdict["writes"]["db"]["confirmed"] >= 2
    assert verdict["writes"]["garage"]["confirmed"] >= 2
    assert verdict["noticed"] == {"db: too many clients": 3}
    assert "| practice | PASS |" in server.output
    names = sorted(path.name.partition("-overload")[2] for path in server.results.iterdir())
    assert names == ["-practice.json", "-practice.md", "s.md"]
    # First the load, and the write check's own data only after it was compared.
    assert server.calls() == ["start", "end", "stop"]
    assert not (server.sessions / "current").exists()
    for path in server.sessions.rglob("*"):
        assert path.is_dir() or "password" not in path.read_text(), path


def test_what_the_server_is_asked_to_do(server):
    server.set("load-takes", "0")
    server.settings["overloads"] = {"memory": {"seconds": 1, "minutes": 7, "containers": 8, "memory_mib": 512}}
    server.session()
    started = json.loads((server.root / "started-1").read_text())
    assert (started["tests"], started["max_minutes"]) == (["overload"], 7)
    # What an overload tests doesn't stop it. The conditions that protect the laptop do.
    assert started["ignore"] == ["ssh", "memory"]
    assert started["limits"] == {"temperature_c": 85}
    assert started["overload"] == {"name": "memory", "seconds": 1, "minutes": 7, "containers": 8, "memory_mib": 512, "begin_s": 20}


# --- Several overloads

def test_each_overload_has_its_own_verdict(server):
    server.set("load-takes", "1")
    server.settings["overloads"] = {name: {"seconds": 1, "minutes": 5} for name in ("cpu", "memory")}
    server.session()
    assert server.status == 0, server.output
    assert server.calls() == ["start", "end", "stop"] * 2
    assert "| cpu | PASS |" in server.output
    assert "| memory | PASS |" in server.output
    assert len(list(server.results.glob("*-overload-*.json"))) == 2


def test_after_a_failure_the_others_still_run(server):
    server.set("load-takes", "1")
    # Not 0: a quick login is rounded to that.
    server.settings["limits"]["login_s"] = -1
    server.settings["overloads"] = {name: {"seconds": 1, "minutes": 5} for name in ("cpu", "memory")}
    server.session()
    assert server.status == 1
    assert "| cpu | FAIL |" in server.output
    assert "| memory | FAIL |" in server.output


def test_after_a_restart_no_other_overload_runs(server):
    server.settings["overloads"] = {name: {"seconds": 1, "minutes": 5} for name in ("cpu", "memory")}
    server.begin()
    server.set("boot", "b0070002\n")
    verdict = server.finish()
    assert (verdict["verdict"], verdict["why"]) == ("fail", "the server restarted")
    assert "- **memory, not run:** the server restarted" in server.output
    assert server.status == 1


def test_after_a_stop_no_other_overload_runs(server):
    server.settings["overloads"] = {name: {"seconds": 5, "minutes": 5} for name in ("cpu", "memory")}
    server.begin()
    server.more_writes()
    stopped = server.stop()
    assert stopped.returncode == 0, stopped.stderr
    assert "The server was told to stop the load." in stopped.stdout
    verdict = server.finish()
    assert (verdict["why"], server.calls().count("start")) == ("it was told to stop", 1)
    assert "- **memory, not run:** it was told to stop" in server.output


# --- The load from WSL

def test_the_load_from_wsl_uses_its_own_login(server):
    server.set("load-takes", "1")
    server.settings["overloads"] = {"both": {"seconds": 1, "minutes": 5, "from_wsl": {"connections": 3, "transfers": 2, "object_kib": 16}}}
    server.set("connections-refused")
    verdict = server.session()
    assert verdict["verdict"] == "pass", server.output
    assert set(server.lines("connections")) == {"select pg_sleep(5)"}
    assert set(server.lines("uploads")) == {str(16 * 1024)}
    assert server.lines("downloads")
    assert verdict["noticed"]["a client of db: psql: error: FATAL:  sorry, too many clients already"] >= 3
    assert verdict["noticed"]["db: too many clients"] == 3


def test_the_load_from_wsl_ends_with_the_session(server):
    server.settings["overloads"] = {"connections": {"seconds": 300, "minutes": 5, "from_wsl": {"connections": 2}}}
    server.begin()
    server.until("connections", lambda: server.lines("connections"))
    assert server.stop().returncode == 0
    server.finish()
    before = len(server.lines("connections"))
    time.sleep(0.5)
    assert len(server.lines("connections")) == before


# --- The write check

def test_a_write_that_was_removed_is_found(server):
    server.begin()
    server.more_writes()
    server.set("forget-db", "1")
    server.set("forget-garage", "2")
    verdict = server.end()
    assert (verdict["verdict"], server.status) == ("fail", 1)
    assert [verdict["writes"][service]["lost"] for service in ("db", "garage")] == [[1], [2]]


def test_a_write_that_was_never_confirmed_is_not_lost(server):
    server.begin()
    server.set("no-answer")
    server.until("writes without an answer", lambda: len(server.writes("db", "unknown")) >= 2)
    server.clear("no-answer")
    server.more_writes()
    # They were written all the same. Now one of them is there, and another one isn't.
    server.set("forget-db", str(server.writes("db", "unknown")[0]))
    verdict = server.end()
    assert verdict["verdict"] == "pass", server.output
    assert verdict["writes"]["db"]["unknown"] >= 2
    assert verdict["writes"]["db"]["lost"] == []


# --- The SSH probe

def test_a_login_that_does_not_work_is_recorded_and_the_session_goes_on(server):
    server.begin()
    server.set("unreachable")
    missed = server.folder / "logins.jsonl"
    server.until("two missed logins", lambda: missed.read_text().count('"ok": false') >= 2)
    server.clear("unreachable")
    server.more_writes()
    assert server.running.poll() is None
    verdict = server.end()
    assert verdict["verdict"] == "fail"
    assert "SSH logins didn't work" in verdict["failures"][0]
    assert "Connection timed out" in verdict["failures"][0]


def test_a_slow_login_is_timed(server):
    server.settings["limits"]["login_s"] = 0.9
    server.begin()
    server.set("slow-login", "1")
    server.until("a slow login", lambda: max(
        json.loads(line)["took"] for line in (server.folder / "logins.jsonl").read_text().splitlines()) >= 1)
    server.clear("slow-login")
    assert "took more than 0.9 s" in server.end()["failures"][0]


# --- The end of a load

def test_a_stop_condition_on_the_server_gives_no_pass(server):
    server.set("outcome", '"outcome": "stopped", "why": "the CPU reached 85 °C (limit: 85)"')
    server.begin()
    verdict = server.end()
    assert verdict["why"] == "the CPU reached 85 °C (limit: 85)"
    assert verdict["verdict"] == "undecided"
    assert server.status == 2


def test_it_ends_when_the_time_is_up(server):
    server.settings["overloads"]["practice"]["minutes"] = 0.05
    assert server.session()["why"] == "the time was up"


def test_the_recovery_is_timed(server):
    server.settings["limits"]["recovery_s"] = 1
    server.begin()
    server.set("health", json.dumps(UNHEALTHY))
    server.set("unit", "inactive\n")
    recovery = server.folder / "recovery.jsonl"
    server.until("the recovery is watched", lambda: recovery.exists() and recovery.read_text().count("has failed") >= 2)
    server.until("more than a second", lambda: json.loads(recovery.read_text().splitlines()[-1])["at"]
                 > json.loads((server.folder / "overload.json").read_text())["ended"] + 1)
    server.set("health", json.dumps(HEALTHY))
    assert "healthy only" in server.finish()["failures"][0]


def test_a_database_that_does_not_work_is_not_healthy(server):
    server.settings["limits"]["recovery_s"] = 1
    server.settings["recovery_wait_s"] = 3
    server.begin()
    server.set("db-down")
    verdict = server.end()
    assert verdict["verdict"] == "fail"
    assert "db doesn't work: psql: error: connection to server failed: Connection refused" in verdict["failures"][0]
    assert "could not be read back" in verdict["undecided"][0]


def test_what_could_not_be_removed_is_reported(server):
    server.set("left", "NOT removed: container loadtest-1: Incus does not answer\n")
    server.begin()
    verdict = server.end()
    assert verdict["left_behind"] == {"container loadtest-1": "Incus does not answer"}
    assert server.status == 3
    # So that a stop can try again.
    server.clear("left")
    assert server.stop().returncode == 0
    assert server.verdict()["left_behind"] == {}


# --- The stop command

def test_stop_says_when_it_can_not_reach_the_server(server):
    server.begin()
    server.set("unreachable")
    stopped = server.stop(seconds=1)
    assert stopped.returncode == 4
    assert "The server could NOT be reached for 1 s (ssh: connect to host homeserver port 22: Connection timed out)" in stopped.stderr
    server.clear("unreachable")
    # The session was told all the same.
    assert server.finish()["why"] == "it was told to stop"


def test_stop_finishes_a_session_that_was_cut_off(server):
    server.begin()
    server.more_writes()
    server.running.kill()
    server.running.wait()
    confirmed = server.writes("db")
    server.set("forget-db", str(confirmed[0]))
    stopped = server.stop()
    assert stopped.returncode == 0, stopped.stderr
    verdict = server.verdict()
    assert verdict["writes"]["db"]["confirmed"] > len(confirmed)
    assert verdict["writes"]["db"]["lost"] == [confirmed[0]]
    assert server.calls() == ["start", "told", "end", "stop"]


def test_stop_without_a_session_cleans_the_server_up(server):
    stopped = server.stop()
    assert stopped.returncode == 0, stopped.stderr
    assert "Nothing that the load tests created is left." in stopped.stdout
    assert server.calls() == ["told", "stop"]


def test_a_signal_ends_the_session_properly(server):
    server.begin()
    server.more_writes()
    server.running.send_signal(signal.SIGINT)
    verdict = server.finish()
    assert (verdict["why"], verdict["failures"], verdict["left_behind"]) == ("it was told to stop", [], {})


def test_it_ends_with_the_playbook_that_started_it(server):
    """Ansible runs it in a session of its own, so it survives a closed terminal or a killed ansible-playbook."""
    playbook = server.root / "ansible-playbook"
    server.set("settings", json.dumps(server.settings))
    playbook.write_text(f"#!/bin/bash\nsetsid {PROGRAM} run <{server.root}/settings >{server.root}/output 2>&1 & wait\n")
    playbook.chmod(0o755)
    with subprocess.Popen([playbook], env=server.command("run")["env"] | {"PYTHONDONTWRITEBYTECODE": "1"}) as process:
        server.until("the load is on", lambda: (server.root / "begun").exists())
        process.kill()
    server.until("the verdict", lambda: "- **practice, not known:**" in (server.root / "output").read_text())
    assert server.verdict()["why"] == "ansible-playbook is gone"
    assert os.path.lexists(server.sessions / "current") is False


# --- No session

def test_a_second_session_is_refused(server):
    server.begin()
    assert "Another session is running, or was cut off" in server.refused()
    server.end()


def test_no_session_on_a_server_with_a_problem(server):
    server.set("health", json.dumps(HEALTHY | {"ok": False, "over": 1, "problems": [
        {"kind": "killed", "where": "db", "over": True, "last": 1, "text": "db: it reached its memory cap"}]}))
    why = server.refused()
    assert "The health line reports a problem" in why
    assert "db: it reached its memory cap" in why
    assert "homeserver-health ack" in why
    assert server.calls() == []


def test_no_session_when_a_backup_is_due(server):
    server.set("refuses-check", "Too close to the nightly backup at 02:30\n")
    server.settings["overloads"] = {name: {"seconds": 1, "minutes": 30} for name in ("cpu", "memory")}
    assert "Too close to the nightly backup" in server.refused()
    assert server.calls() == []


def test_the_whole_session_has_to_end_before_the_backup(server):
    server.set("load-takes", "0")
    server.settings["overloads"] = {name: {"seconds": 1, "minutes": 30} for name in ("cpu", "memory")}
    server.session()
    assert json.loads((server.root / "checked").read_text())["max_minutes"] == 60


def test_no_load_on_a_server_that_can_not_be_measured(server):
    server.set("db-down")
    server.settings["recovery_wait_s"] = 3
    verdict = server.session()
    assert not (server.root / "begun").exists()
    assert verdict["verdict"] == "undecided"
    assert "the write check can't create its table in db" in verdict["why"].lower()


def test_an_overload_that_ends_on_the_server_before_it_began(server):
    server.set("no-logins")
    server.settings["overloads"] = {name: {"seconds": 1, "minutes": 5} for name in ("cpu", "memory")}
    server.running = subprocess.Popen(**server.command("run"), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    server.running.stdin.write(json.dumps(server.settings))
    server.running.stdin.close()
    server.until("it has started", lambda: "start" in server.calls())
    server.set("unit", "inactive\n")
    output = server.running.stdout.read()
    assert server.running.wait(timeout=60) == 2
    assert "- **cpu, not run:** It ended on the server before it began" in output
    assert "- **memory, not run:**" in output
    assert server.calls() == ["start", "stop"]
