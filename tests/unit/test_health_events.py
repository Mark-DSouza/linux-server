"""What a login says about things that are over: killed processes and restarts, until they are acknowledged."""

import shutil

import pytest
from health_server import (
    HOUR,
    POSTGRES,
    SHUTDOWN,
    STOPPED,
    Server,
    clock,
    kill,
    without_time,
)


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path)


# --- Processes killed for lack of memory

ACKNOWLEDGE = "What is over stays here until you acknowledge it: sudo homeserver-health ack"


def test_a_postgres_backend_that_was_killed_is_reported(server):
    """Postgres recovers by itself, so no service has failed: only the kernel's log tells."""
    server.check()
    kill(server, server.now, "postgres", POSTGRES, limit="/lxc.payload.db")
    assert server.problems() == [f"db: it reached its memory cap, and the kernel killed postgres, on {clock(server.now)}"]
    assert server.login()[-1] == ACKNOWLEDGE


@pytest.mark.parametrize(("name", "group", "limit", "uid", "said"), [
    ("perl", "/lxc.payload.web/user.slice", "/lxc.payload.web", 1000000, "web: it reached its memory cap"),
    ("perl", "/lxc.payload.db/system.slice/a.service", "/lxc.payload.db/system.slice/a.service", 1000000,
     "db: a part of it reached a memory cap of its own"),
    ("postgres", POSTGRES, None, 1000450, "db: the whole server ran out of memory"),
    ("fwupd", "/system.slice/fwupd.service", None, 0, "host: the whole server ran out of memory"),
    ("fwupd", "/system.slice/fwupd.service", "/system.slice/fwupd.service", 0, "host: fwupd.service reached its memory cap"),
])
def test_which_cap_was_reached(server, name, group, limit, uid, said):
    server.check()
    kill(server, server.now, name, group, limit=limit, uid=uid)
    assert server.problems() == [f"{said}, and the kernel killed {name}, on {clock(server.now)}"]


def test_many_kills_in_one_place_are_one_problem(server):
    """The kernel names the group for a few of them at most, when there are many at once."""
    server.check()
    start = server.now - 600
    for number in range(8):
        kill(server, start + number, "postgres" if number % 2 else f"worker{number}", POSTGRES, limit="/lxc.payload.db", pid=number)
    server.check()
    kill(server, server.now, "perl", POSTGRES, limit="/lxc.payload.db", pid=9)
    kill(server, server.now, "perl", POSTGRES, limit="/lxc.payload.db", pid=10, context=False)
    kill(server, server.now, "sshd", "/", limit="/", pid=11, uid=0, context=False)
    when = f"from {clock(start)} to {clock(server.now)}"
    assert server.problems() == [
        f"db: it reached its memory cap, and the kernel killed 9 processes (worker0, postgres, worker2, worker4, worker6, …), {when}"
        .replace("…", "..."),
        f"a container: it or a part of it reached a memory cap, and the kernel killed perl, on {clock(server.now)}",
        f"host: a part of it reached a memory cap, and the kernel killed sshd, on {clock(server.now)}",
    ]


def test_a_kill_without_its_group_still_says_if_the_whole_server_was_out_of_memory(server):
    server.check()
    kill(server, server.now, "perl", POSTGRES, limit=None, context=False)
    assert server.problems() == [f"a container: the whole server ran out of memory, and the kernel killed perl, on {clock(server.now)}"]


def test_a_kill_just_before_a_crash_is_not_missed(server):
    server.check()
    kill(server, server.now - 300, "postgres", POSTGRES, limit="/lxc.payload.db")
    server.boot("boot3", server.now - 200)
    assert any(problem.startswith("db: it reached its memory cap") for problem in server.problems())


def test_kills_from_before_the_first_check_are_not_reported(server):
    kill(server, server.now - HOUR, "postgres", POSTGRES, limit="/lxc.payload.db")
    assert server.problems() == []


def test_a_name_from_a_container_cannot_control_the_terminal(server):
    server.check()
    kill(server, server.now, "\x1b[2J)\n,pid=1", POSTGRES, limit="/lxc.payload.db")
    assert server.problems() == [f"db: it reached its memory cap, and the kernel killed ?[2J)?,pid=1, on {clock(server.now)}"]


# --- What is over, and acknowledging it

def test_what_is_over_stays_until_it_is_acknowledged(server):
    server.check()
    kill(server, server.now, "postgres", POSTGRES, limit="/lxc.payload.db")
    server.fail("host", "tailscaled.service", server.now - HOUR)
    service, killed = server.problems()
    assert server.problems() == [service, killed]

    result = server.health("ack")
    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout == f"Acknowledged:\n  - {killed}\n"
    # The login says so at once, not after the next check. A problem that is still there can't be acknowledged.
    assert [line.removeprefix("- ") for line in server.login()][1:] == [service]
    assert server.problems() == [service]

    kill(server, server.now, "perl", POSTGRES, limit="/lxc.payload.db", pid=5)
    assert any("killed perl" in problem for problem in server.problems()), "a new one is reported again"


def test_nothing_to_acknowledge(server):
    assert server.health("ack").stdout == "Nothing to acknowledge.\n"
    server.check()
    assert server.health("ack").stdout == "Nothing to acknowledge.\n"
    assert server.login()[0].startswith("Health: all OK")


# --- Restarts

def crash(server, *, last_sign=300, down=60):
    """The server stops without a shutdown, and has started again since. Returns the time of that start."""
    server.log("a last line before it", server.now - last_sign)
    server.boot(f"{server.booted}x", server.now - last_sign + down)
    return server.now - last_sign + down


def test_a_planned_restart_is_not_reported(server):
    server.check()
    server.log("System is rebooting.", server.now - 200, MESSAGE_ID=SHUTDOWN)
    server.log("Journal stopped", server.now - 180, MESSAGE_ID=STOPPED)
    server.boot("boot3", server.now - 150)
    assert server.problems() == []


def test_a_restart_without_a_shutdown_is_reported(server):
    server.check()
    started = crash(server)
    said = (f"host: it restarted and nobody asked for that: it hung and the watchdog restarted it, or it lost power, on {clock(started)}. "
            f"Its log before that stops at {clock(server.now - 300)}")
    assert server.problems() == [said]
    assert server.problems() == [said]
    server.health("ack")
    assert server.problems() == []


def test_a_restart_after_a_panic_is_reported(server):
    """systemd moves the kernel's last messages to this directory at the next start."""
    server.check()
    started = crash(server)
    server.write("var/lib/systemd/pstore/1798482000/001/dmesg.txt", "Kernel panic - not syncing: made up")
    assert server.problems() == [(f"host: it restarted after a kernel panic, on {clock(started)}. "
                                 "The kernel's last messages are in /var/lib/systemd/pstore")]


def test_an_older_panic_does_not_explain_a_new_restart(server):
    server.check()
    server.write("var/lib/systemd/pstore/1798000000/001/dmesg.txt", "Kernel panic - not syncing: made up")
    # Its time can't be set back, so the restarts move forward.
    server.now += HOUR
    crash(server)
    assert "it hung and the watchdog restarted it, or it lost power" in server.problems()[0]


def test_the_watchdog_says_that_it_was_the_cause(server):
    """Only the laptop's chip can. Its driver is loaded 5 minutes after a start, so the first check doesn't know yet."""
    server.check()
    started = crash(server)
    assert "or it lost power" in server.problems()[0]
    server.write("sys/class/watchdog/watchdog0/bootstatus", "32\n")
    said = f"host: it restarted because it hung: the watchdog did that, on {clock(started)}. Its log before that stops at {clock(server.now - 300)}"
    assert server.problems() == [said]
    # Loading the driver again clears it.
    server.write("sys/class/watchdog/watchdog0/bootstatus", "0\n")
    assert server.problems() == [said]
    server.health("ack")
    server.write("sys/class/watchdog/watchdog0/bootstatus", "32\n")
    assert server.problems() == []


def test_a_shutdown_that_hung_is_reported(server):
    server.check()
    server.log("System is rebooting.", server.now - 900, MESSAGE_ID=SHUTDOWN)
    started = crash(server)
    assert server.problems() == [(f"host: a shutdown hung, and the watchdog or a loss of power ended it, on {clock(started)}. "
                                 f"Its log before that stops at {clock(server.now - 300)}")]


def test_restarts_between_two_checks_are_all_counted(server):
    server.check()
    first = crash(server, last_sign=900)
    second = crash(server, last_sign=600)
    server.log("Journal stopped", server.now - 400, MESSAGE_ID=STOPPED)
    server.boot("planned", server.now - 350)
    [problem] = server.problems()
    assert problem.startswith("host: it restarted and nobody asked for that")
    assert f"2 times, from {clock(first)} to {clock(second)}" in problem


def test_a_restart_that_the_journal_does_not_list_yet_is_not_missed(server):
    server.check()
    server.log("a last line before it", server.now - 300)
    server.write("proc/sys/kernel/random/boot_id", "boot3\n")
    assert without_time(server.problems()) == ["host: the journal can't be read, so killed processes and restarts don't show up here"]
    server.boot("boot3", server.now - 240)
    assert "it restarted and nobody asked for that" in server.problems()[0]


def test_restarts_from_before_the_first_check_are_not_reported(server):
    crash(server)
    assert server.problems() == []


def test_a_damaged_state_file_does_not_hide_the_restart_that_damaged_it(server):
    server.check()
    crash(server)
    server.write("var/lib/homeserver-health/state.json", "")
    assert server.problems()[0].startswith("host: it restarted and nobody asked for that")
    assert server.problems()[0].startswith("host: it restarted and nobody asked for that")


@pytest.mark.parametrize("trouble", ["hangs", "fails"])
def test_a_journal_that_does_not_answer_is_a_problem_and_nothing_is_missed(server, trouble):
    server.check()
    kill(server, server.now, "postgres", POSTGRES, limit="/lxc.payload.db")
    crash(server)
    server.configure(command_seconds=1)
    server.write(f"host/journalctl.{trouble}", "")
    assert without_time(server.problems()) == ["host: the journal can't be read, so killed processes and restarts don't show up here"]
    (server.root / f"host/journalctl.{trouble}").unlink()
    server.configure()
    killed, restarted = server.problems()
    assert "killed postgres" in killed
    assert "it restarted" in restarted


def test_acknowledging_before_the_first_check_after_a_start(server):
    server.check()
    kill(server, server.now, "postgres", POSTGRES, limit="/lxc.payload.db")
    server.check()
    # A start leaves nothing in /run.
    shutil.rmtree(server.root / "run")
    assert server.health("ack").stdout.startswith("Acknowledged:")
    assert server.problems() == []
