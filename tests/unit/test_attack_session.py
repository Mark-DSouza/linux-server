"""roles/attack/files/homeserver-attack: a session from beginning to end, with a fake server. test_attack_verdict.py has the judging."""

import json
import signal
import subprocess

import pytest
from attack_server import HEALTHY, SESSION, UNHEALTHY, Server


@pytest.fixture
def server(tmp_path):
    server = Server(tmp_path / "server")
    yield server
    if server.running and server.running.poll() is None:
        server.running.kill()
        server.running.wait()


def test_a_session_without_an_attack_passes_and_cleans_up(server):
    server.begin()
    server.more_writes()
    verdict = server.end()
    assert (verdict["verdict"], verdict["failures"], verdict["undecided"]) == ("pass", [], []), server.output
    assert verdict["why"] == "the attacker ended it"
    assert server.status == 0
    assert verdict["writes"]["db"]["confirmed"] >= 2
    assert verdict["writes"]["garage"]["confirmed"] >= 2
    assert "**PASS**" in server.output
    [results] = (server.root / "docs").iterdir()
    assert results.name.endswith("-practice")
    assert {path.name for path in results.iterdir()} == {"verdict.md", "verdict.json"}
    # First what the attacker has, and the write check's own data only after it was compared.
    assert server.calls() == ["end", "stop"]
    assert not (server.sessions / "current").exists()
    for path in server.session.rglob("*"):
        assert path.is_dir() or "password" not in path.read_text(), path


def test_the_attacker_gets_logins_of_its_own(server):
    server.begin()
    environment = subprocess.run(
        ["bash", "-c", f". {server.attacker}/logins.env && env"], text=True, capture_output=True, check=True,
        env={"PATH": "/usr/bin:/bin", "AWS_PROFILE": "homeserver"}).stdout.splitlines()
    for line in ("ATTACK=practice", "PGUSER=loadtest_attack", "PGPASSWORD=attack-password", "AWS_ACCESS_KEY_ID=GKattack",
                 "AWS_SHARED_CREDENTIALS_FILE=/dev/null", f"INCUS_CONF={server.session}/attacker/incus"):
        assert line in environment
    assert not [line for line in environment if line.startswith("AWS_PROFILE")]
    assert (server.attacker / "incus/client.key").read_text() == "a key\n"
    assert "remote add homeserver https://homeserver:8443 --accept-certificate" in (server.root / "incus-calls").read_text()
    for path in server.attacker.rglob("*"):
        assert path.is_dir() or "check-" not in path.read_text(), "the write check's logins are not the attacker's"
    server.end()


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
    missed = server.session / "logins.jsonl"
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
        json.loads(line)["took"] for line in (server.session / "logins.jsonl").read_text().splitlines()) >= 1)
    server.clear("slow-login")
    assert "took more than 0.9 s" in server.end()["failures"][0]


# --- The end of an attack

def test_the_server_can_end_it(server):
    server.set("results", json.dumps({
        "id": SESSION, "outcome": "stopped", "why": "the CPU reached 85 °C (limit: 85)", "written": 0, "left_behind": {}, "results": {}}))
    server.begin()
    server.set("unit", "deactivating\n")
    assert server.finish()["why"] == "the CPU reached 85 °C (limit: 85)"


def test_it_ends_when_the_time_is_up(server):
    server.settings["minutes"] = 0.05
    server.begin()
    verdict = server.finish()
    assert (verdict["verdict"], verdict["why"]) == ("pass", "the time was up")


def test_a_restart_ends_it_and_fails(server):
    server.begin()
    server.set("boot", "b0070002\n")
    verdict = server.finish()
    assert (verdict["verdict"], verdict["why"]) == ("fail", "the server restarted")


def test_the_recovery_is_timed(server):
    server.settings["limits"]["recovery_s"] = 1
    server.begin()
    server.set("health", json.dumps(UNHEALTHY))
    (server.attacker / "stop").touch()
    recovery = server.session / "recovery.jsonl"
    server.until("the recovery is watched", lambda: recovery.exists() and recovery.read_text().count("has failed") >= 2)
    server.until("more than a second", lambda: json.loads(recovery.read_text().splitlines()[-1])["at"]
                 > json.loads((server.session / "session.json").read_text())["ended"] + 1)
    server.set("health", json.dumps(HEALTHY))
    assert "healthy only" in server.finish()["failures"][0]


def test_a_database_that_does_not_work_is_not_healthy(server):
    server.settings["limits"]["recovery_s"] = 1
    server.begin()
    server.set("db-down")
    verdict = server.end()
    assert verdict["verdict"] == "fail"
    assert "db doesn't work: psql: error: connection to server failed: Connection refused" in verdict["failures"][0]
    assert "could not be read back" in verdict["undecided"][0]


def test_what_could_not_be_removed_is_reported(server):
    server.set("left", "NOT removed: container loadtest-attack-1: Incus does not answer\n")
    server.begin()
    verdict = server.end()
    assert verdict["left_behind"] == {"container loadtest-attack-1": "Incus does not answer"}
    assert server.status == 3
    # So that a stop can try again.
    server.clear("left")
    assert server.stop().returncode == 0
    assert server.verdict()["left_behind"] == {}


# --- The stop command

def test_stop_ends_a_running_session(server):
    server.begin()
    server.more_writes()
    stopped = server.stop()
    assert stopped.returncode == 0, stopped.stderr
    assert "The server was told to stop the attack." in stopped.stdout
    assert "**PASS**" in stopped.stdout
    assert server.finish()["why"] == "it was told to stop"


def test_stop_says_when_it_can_not_reach_the_server(server):
    server.begin()
    server.set("unreachable")
    stopped = server.stop(seconds=1)
    assert stopped.returncode == 4
    assert "The server could NOT be reached for 1 s (ssh: connect to host homeserver port 22: Connection timed out)" in stopped.stderr
    # What the attacker runs in WSL is told all the same.
    assert (server.attacker / "over").exists()
    server.clear("unreachable")
    server.finish()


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
    assert server.calls() == ["told", "end", "stop"]


def test_stop_without_a_session_cleans_the_server_up(server):
    stopped = server.stop()
    assert stopped.returncode == 0, stopped.stderr
    assert "Nothing that the load tests created is left." in stopped.stdout
    assert server.calls() == ["told", "stop"]


def test_a_signal_ends_the_session_properly(server):
    server.begin()
    server.more_writes()
    server.running.send_signal(signal.SIGINT)
    assert server.finish()["verdict"] == "pass"


# --- No session

def test_a_second_session_is_refused(server):
    server.begin()
    refused = subprocess.run(**server.command("run"), input=json.dumps(server.settings), capture_output=True, check=False, timeout=60)
    assert refused.returncode == 4
    assert "Another attack session is running, or was cut off" in refused.stderr
    server.end()


def test_no_attack_on_a_server_that_can_not_be_measured(server):
    server.set("db-down")
    server.begin()
    verdict = server.finish()
    assert not (server.session / "attacker/logins.env").exists()
    assert verdict["verdict"] == "undecided"
    assert "the write check can't create its table in db" in verdict["why"].lower()


def test_an_attack_that_ends_on_the_server_before_it_began(server):
    server.clear("logins")
    server.set("unit", "inactive\n")
    refused = subprocess.run(**server.command("run"), input=json.dumps(server.settings), capture_output=True, check=False, timeout=60)
    assert refused.returncode == 4
    assert "ended before it began" in refused.stderr
