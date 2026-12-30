"""What a login says about services, disks and backups, and what the health check does when it can't find out."""

import fcntl
import json
import os
import re
import subprocess
import sys
import time

import pytest
from health_server import HOUR, POSTGRES, SCRIPT, Server, clock, kill, without_time


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path)


def test_a_healthy_server_says_so_in_one_line_with_the_time(server):
    server.check()
    [line] = server.login()
    assert line in {f"Health: all OK (checked {clock(server.now + late)})" for late in (0, 10)}


# --- When there is no recent result

def test_an_outdated_result_is_a_problem_itself(server):
    server.check()
    login = server.root / "run/homeserver-health/login"
    checked = server.now - 3 * HOUR
    login.write_text(re.sub(r"^\d+ \d+", f"{checked} {checked + 900}", login.read_text()))
    first, see, last_result = server.login()
    assert first == "*** Health: unknown. The last check was 180 minutes ago ***"
    assert see == "See: systemctl status homeserver-health.timer homeserver-health.service. Its last result:"
    assert last_result.startswith("Health: all OK (checked ")


def test_a_result_from_the_future_does_not_count(server):
    """The clock was wrong when it was made, so its age isn't known."""
    server.check()
    login = server.root / "run/homeserver-health/login"
    login.write_text(re.sub(r"^\d+ \d+", f"{server.now + HOUR} {server.now + 2 * HOUR}", login.read_text()))
    assert server.login()[0] == "*** Health: unknown. The clock has changed since the last check ***"


@pytest.mark.parametrize("content", [None, "", "nonsense\n"])
def test_a_login_without_a_result_says_so(server, content):
    server.write("proc/uptime", "130.52 400.00\n")
    if content is not None:
        server.write("run/homeserver-health/login", content)
    assert server.login() == [
        "*** Health: unknown. No check has finished since the server started, 2 minutes ago ***",
        "The first one comes 3 minutes after a start. See: systemctl status homeserver-health.timer homeserver-health.service",
    ]


def test_a_login_does_not_wait_for_a_check(server):
    server.check()
    before = server.login()
    server.write("host/systemctl.hangs", "")
    env = os.environ | {"HEALTH_ROOT": str(server.root), "PATH": f"{server.root / 'host'}:{os.environ['PATH']}"}
    with subprocess.Popen([sys.executable, SCRIPT, "check"], env=env) as running:
        while not (server.root / "host/systemctl.calls").exists() and running.poll() is None:
            time.sleep(0.05)
        started = time.monotonic()
        assert server.login() == before
        assert time.monotonic() - started < 2
        assert running.poll() is None, "the check had finished, so this proves nothing"
        running.kill()


# --- Services

def test_a_failed_service_on_the_host_is_reported_until_it_works_again(server):
    failed = server.now - HOUR
    server.fail("host", "tailscaled.service", failed)
    assert server.problems() == [f"host: tailscaled.service has failed, since {clock(failed)}"]
    assert server.login()[0].startswith("*** Health: 1 problem (checked ")
    server.repair("host")
    assert server.problems() == []
    assert server.login()[0].startswith("Health: all OK")


@pytest.mark.parametrize("container", ["db", "garage"])
def test_a_failed_service_in_a_container_is_reported(server, container):
    failed = server.now - HOUR
    server.fail(container, "example.service", failed, result="oom-kill")
    assert server.problems() == [f"{container}: example.service has failed, since {clock(failed)}"]


def test_a_service_that_keeps_failing_is_reported_before_systemd_gives_up(server):
    server.main("db", "activating", "auto-restart", result="protocol", since=server.now - 5)
    assert server.problems() == [
        f"db: postgresql@18-main.service has failed, and systemd is about to start it again, since {clock(server.now - 5)}"]


def test_a_service_that_starts_again_after_a_normal_end_is_no_problem(server):
    server.fail("host", "serial-getty@ttyS0.service", server.now - 5, sub="auto-restart", result="success")
    assert server.problems() == []


@pytest.mark.parametrize(("container", "service"), [("db", "postgresql@18-main.service"), ("garage", "garage.service")])
def test_a_main_service_that_was_stopped_is_reported_until_it_runs(server, container, service):
    """By hand, or because it ended without an error. systemd calls neither a failure."""
    stopped = server.now - HOUR
    server.main(container, "inactive", "dead", since=stopped)
    assert server.problems() == [f"{container}: {service} isn't running, since {clock(stopped)}"]
    server.main(container)
    assert server.problems() == []


def test_a_main_service_that_is_not_there_is_reported(server):
    for container in ("db", "garage"):
        server.write(f"{container}/main", "")
    assert without_time(server.problems()) == ["db: postgresql@*.service isn't running", "garage: garage.service isn't running"]


def test_a_main_service_that_failed_is_reported_once(server):
    server.main("garage", "failed", "failed", result="exit-code", since=server.now - HOUR)
    server.main("db", "activating", "auto-restart", result="protocol", since=server.now - 5)
    assert without_time(server.problems()) == [
        "db: postgresql@18-main.service has failed, and systemd is about to start it again", "garage: garage.service has failed"]


@pytest.mark.parametrize(("state", "sub", "job"), [
    ("inactive", "dead", "17"), ("activating", "start", "17"), ("deactivating", "stop-sigterm", "17"), ("activating", "auto-restart", "")])
def test_a_main_service_that_is_just_starting_is_waited_for(server, state, sub, job):
    """After a boot or during a restart."""
    server.configure(start_seconds=20)
    server.main("db", state, sub, job=job, since=server.now - 1)
    server.main("db", then=True)
    assert server.problems() == []


@pytest.mark.parametrize(("state", "sub", "job", "what"), [
    ("inactive", "dead", "17", "is starting"), ("activating", "start", "17", "is starting"), ("deactivating", "stop-sigterm", "", "is stopping")])
def test_a_main_service_that_takes_long_to_start_or_stop_is_reported(server, state, sub, job, what):
    """Postgres may take minutes to recover, and until then nobody can use it."""
    server.main("db", state, sub, job=job, since=server.now - 60)
    assert server.problems() == [f"db: postgresql@18-main.service {what}, since {clock(server.now - 60)}"]


def test_a_reload_is_no_problem(server):
    server.main("db", "reloading", "reload", job="17")
    assert server.problems() == []


def test_a_container_that_does_not_run_is_reported_since_it_was_first_seen(server):
    server.containers(db="STOPPED", other="RUNNING")
    first = server.problems()
    assert [re.sub(r", since .*", "", problem) for problem in first] == ["db: the container is stopped", "garage: the container is gone"]
    # The time stays that of the first check that saw it.
    state = server.root / "var/lib/homeserver-health/state.json"
    saved = json.loads(state.read_text())
    saved["since"] = {problem: when - 2 * HOUR for problem, when in saved["since"].items()}
    state.write_text(json.dumps(saved))
    assert server.problems() != first
    assert server.problems()[0] in {f"db: the container is stopped, since {clock(server.now - 2 * HOUR + late)}" for late in (0, 10)}
    server.containers(db="RUNNING", garage="RUNNING")
    assert server.problems() == []


@pytest.mark.parametrize("trouble", ["hangs", "fails"])
@pytest.mark.parametrize(("command", "problems"), [
    ("host/systemctl", ["host: systemd doesn't answer, so failed services don't show up here"]),
    ("host/incus", ["host: Incus doesn't answer, so nothing is known about db, garage"]),
    ("host/df", ["host: the free disk space can't be read"]),
    ("garage/systemctl", ["garage: systemd in the container doesn't answer, so failed services don't show up here"]),
])
def test_what_cannot_be_checked_is_a_problem(server, command, problems, trouble):
    """An overloaded server must not look healthy, and one part that hangs must not hold up the others."""
    server.configure(command_seconds=1)
    server.write(f"{command}.{trouble}", "")
    server.fail("db", "example.service", server.now - HOUR)
    found = [re.sub(r", since .*", "", problem) for problem in server.problems()]
    assert found[-1] == problems[0] or found[0] == problems[0]
    assert ("db: example.service has failed" in found) is (command != "host/incus")


# --- Disks

def test_a_nearly_full_disk_is_reported(server):
    server.disks(("/dev/sda2", 84, "/boot"), ("/dev/mapper/root", 85, "/"), ("/dev/loop4", 97, "/var/lib/incus/storage-pools/default"))
    assert without_time(server.problems()) == [
        "host: / is nearly full. 85% of /dev/mapper/root is used",
        "host: /var/lib/incus/storage-pools/default is nearly full. 97% of /dev/loop4 is used",
    ]
    server.configure(disk_percent=90)
    assert without_time(server.problems()) == ["host: /var/lib/incus/storage-pools/default is nearly full. 97% of /dev/loop4 is used"]
    server.disks(("/dev/mapper/root", 89, "/"))
    assert server.problems() == []


def test_a_full_disk_does_not_keep_the_result_from_being_saved(server):
    server.disks(("/dev/mapper/root", 100, "/"))
    server.check()
    (server.root / "var/lib/homeserver-health").chmod(0o500)
    problems = without_time(server.problems())
    (server.root / "var/lib/homeserver-health").chmod(0o700)
    assert "host: / is nearly full. 100% of /dev/mapper/root is used" in problems
    assert "host: this check can't save what it knows, and may repeat or forget problems. Permission denied" in problems


# --- Backups

def test_a_failed_backup_is_reported_until_one_succeeds(server):
    failed = server.now - HOUR
    server.backups(server.now - 25 * HOUR)
    server.fail("db", "pgbackrest-backup.service", failed)
    assert server.problems() == [f"db: the backup has failed, since {clock(failed)}. The newest one is from {clock(server.now - 25 * HOUR)}"]
    # By hand, so systemd still has the nightly one as failed.
    server.backups(server.now - 25 * HOUR, server.now - 60)
    assert server.problems() == []


def test_an_overdue_backup_is_reported_until_one_succeeds(server):
    """Also if db has restarted, and systemd there knows nothing of a failure any more."""
    server.backups(server.now - 27 * HOUR)
    assert server.problems() == [
        f"db: the backup is overdue, since {clock(server.now - HOUR)}. The newest one is from {clock(server.now - 27 * HOUR)}"]
    server.backups(server.now - 27 * HOUR, server.now - 60)
    assert server.problems() == []


@pytest.mark.parametrize("code", [1, 2, 3])
def test_no_backup_at_all_is_reported(server, code):
    server.backups(code=code)
    assert without_time(server.problems()) == ["db: there is no backup"]


def test_backups_that_cannot_be_read_are_reported_once_one_is_due(server):
    """Garage may be down for a moment. pgBackRest then answers with a code of its own."""
    server.backups(code=99)
    assert without_time(server.problems()) == ["db: the backups can't be read"]
    server.backups(server.now - 25 * HOUR)
    assert server.problems() == []
    server.backups(code=99)
    assert server.problems() == []


def test_the_repository_is_only_read_when_a_new_backup_is_due(server):
    """It takes a request to Garage, on the same disk, so not at every check."""
    server.check()
    server.check()
    server.check()
    assert len((server.root / "db/pgbackrest.calls").read_text().splitlines()) == 1


def test_an_overdue_backup_is_reported_while_db_is_down(server):
    server.backups(server.now - 27 * HOUR)
    server.check()
    server.containers(garage="RUNNING")
    assert without_time(server.problems()) == [
        "db: the container is gone", f"db: the backup is overdue. The newest one is from {clock(server.now - 27 * HOUR)}"]


# --- One check at a time, and the machine-readable form

def test_checks_do_not_overlap(server):
    server.write("host/systemctl.hangs", "")
    server.configure(command_seconds=2)
    env = os.environ | {"HEALTH_ROOT": str(server.root), "PATH": f"{server.root / 'host'}:{os.environ['PATH']}"}
    with subprocess.Popen([sys.executable, SCRIPT, "check"], env=env) as first:
        while not (server.root / "host/systemctl.calls").exists():
            time.sleep(0.05)
        (server.root / "host/systemctl.hangs").unlink()
        server.check()
        assert first.poll() == 0, "the second check didn't wait for the first"
    assert server.login()[0].startswith("Health: all OK")


def test_a_check_that_waits_too_long_for_another_gives_up(server):
    server.configure(lock_seconds=0)
    server.write("run/homeserver-health/lock", "")
    with (server.root / "run/homeserver-health/lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = server.health("check")
    assert (result.returncode, result.stderr) == (1, "Another check is still running.\n")


def test_the_result_as_json(server):
    assert server.json == {"checked": None, "stale": True, "ok": False, "ongoing": None, "over": None, "problems": []}
    server.check()
    result = server.json
    assert {key: result[key] for key in ("stale", "ok", "ongoing", "over", "problems")} == {
        "stale": False, "ok": True, "ongoing": 0, "over": 0, "problems": []}
    assert server.now <= result["checked"] <= server.now + 10

    server.fail("host", "tailscaled.service", server.now - HOUR)
    for pid in (1, 2):
        kill(server, server.now - pid, "postgres", POSTGRES, limit="/lxc.payload.db", pid=pid)
    result = json.loads(server.health("check", "--json").stdout)
    assert {key: result[key] for key in ("stale", "ok", "ongoing", "over")} == {"stale": False, "ok": False, "ongoing": 1, "over": 1}
    service, killed = result["problems"]
    assert {key: service[key] for key in ("kind", "where", "over", "since")} == {
        "kind": "service", "where": "host", "over": False, "since": server.now - HOUR}
    assert {key: killed[key] for key in ("kind", "where", "over", "count")} == {"kind": "killed", "where": "db", "over": True, "count": 2}
    assert service["text"] == f"host: tailscaled.service has failed, since {clock(server.now - HOUR)}"


def test_an_outdated_json_result_is_marked(server):
    server.configure(valid_minutes=-1)
    server.check()
    assert (server.json["stale"], server.json["ok"]) == (True, False)


def test_without_arguments_it_prints_what_a_login_shows(server):
    server.check()
    assert [line for line in server.health().stdout.splitlines() if line] == server.login()


def test_a_long_list_is_cut_off_at_a_login(server):
    for number in range(14):
        server.fail("host", f"example{number}.service", server.now - HOUR)
    server.check()
    login = server.login()
    assert login[0].startswith("*** Health: 14 problems")
    assert len(login) == 12
    assert login[-1] == "- and 4 more: homeserver-health --json"


@pytest.mark.parametrize("arguments", [["checks"], ["ack", "all"], ["check", "--yaml"]])
def test_wrong_arguments(server, arguments):
    result = server.health(*arguments)
    assert result.returncode == 2
    assert "homeserver-health check" in result.stderr
    assert not (server.root / "run/homeserver-health").exists()
