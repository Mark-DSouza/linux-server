"""roles/loadtest/files/homeserver-loadtest: the combined load during a real backup."""

import json
import re
import shutil
import signal
import time

import pytest
import yaml
from loadtest_server import PROGRAM, Server, at_the_same_time
from render import REPO


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path / "server")


NIGHT = 1798425032  # 2026-12-28 02:30:32


def backups(*made):
    """What `pgbackrest info` prints. Each is a type, when it began, how many seconds it took, and how many MB were copied."""
    return json.dumps([{"name": "main", "backup": [
        {"label": f"{start}{kind[0].upper()}", "type": kind, "timestamp": {"start": start, "stop": start + seconds},
         "info": {"delta": mb * 1000**2, "size": 700 * 1000**2}}
        for kind, start, seconds, mb in made]}])


@pytest.fixture
def with_backups(server):
    server.settings["tests"] = ["backup"]
    before = [("full", NIGHT - 86400, 36, 32), ("incr", NIGHT - 3600, 8, 2), ("diff", NIGHT, 5, 3)]
    server.set("backups", backups(*before))
    server.set("backups-after", backups(*before, ("diff", int(time.time()), 300, 600)))
    return server


def test_only_a_run_that_asks_for_it_makes_a_backup():
    """An extra backup can make the oldest differential one expire early."""
    default = yaml.safe_load((REPO / "roles/loadtest/defaults/main.yml").read_text())["loadtest_tests"]
    every = {path.stem for path in (PROGRAM / "tests").glob("*.py")}
    # overload.yml runs that one.
    assert every - set(default) == {"backup", "overload"}


def test_a_backup_during_the_combined_load(with_backups):
    server = with_backups
    server.set("load-takes", "1")
    server.set("backup-takes", "2.5")
    results = server.run()
    assert results["outcome"] == "finished", server.output
    # The caches, then everything without the backup. During the backup, the load goes on until it has finished.
    everything = {"db", "upload", "download"}
    [caches, without, *during] = at_the_same_time(server)
    assert (caches, without, set.union(*during)) == ({"db"}, everything, {*everything, "backup"})
    assert (server.root / "loads").read_text().count("begin db") >= 4
    assert "- **The backup finished** in 300 s, and copied 600 MB." in server.report
    assert ("- **Without this load:** the backup of 2026-12-28 02:30 UTC, of the same type (diff), took 5 s and copied 3 MB. "
            "So this one took 295 s longer (60.0 times as long). It also had more to copy, so not all of that is because of the load.") in server.report
    assert "- **db: reads and writes, 4 clients:** the run during a backup does 100% of what the combined run does." in server.report
    assert server.things() == server.before


def test_a_backup_is_compared_with_the_one_of_the_same_size_without_load(with_backups):
    """An earlier test made one without load. The one that a test made under load doesn't count."""
    server = with_backups
    first = json.loads((server.root / "backups").read_text())
    now = int(time.time())
    server.settings["backup"]["load"] = False
    after = json.loads(backups(("diff", now, 40, 590)))[0]["backup"]
    server.set("backups-after", json.dumps([{"backup": first[0]["backup"] + after}]))
    server.run()
    assert at_the_same_time(server) == [{"backup"}]
    assert "- **The backup finished** in 40 s, and copied 590 MB." in server.report
    assert "Without this load" not in server.report

    server.settings["backup"]["load"] = True
    for seconds in (200, 100):
        shutil.rmtree(server.root / "var/lib/homeserver-loadtest/results")
        # The test starts it a moment before.
        after.append(json.loads(backups(("diff", int(time.time()) + 10, seconds, 600)))[0]["backup"][0])
        server.set("backups-after", json.dumps([{"backup": first[0]["backup"] + after}]))
        server.run()
        assert f"took 40 s and copied 590 MB. So this one took {seconds - 40} s longer" in server.report


def test_a_backup_that_fails_under_load_is_made_again_without(with_backups):
    server = with_backups
    server.set("backup-fails", "yes\n")
    results = server.run()
    assert results["outcome"] == "finished", server.output
    assert "- **The backup FAILED** under this load: P00  ERROR: [082]: WAL segment was not archived" in server.report
    assert "- Without the load, the next try finished in 300 s." in server.report
    assert (server.root / "loads").read_text().splitlines()[-2:] == ["begin backup", "end backup"]


def test_a_backup_that_also_fails_without_load_fails_the_run(with_backups):
    server = with_backups
    server.set("backup-fails", "yes\nyes\n")
    results = server.run()
    assert results["outcome"] == "failed"
    assert "the backup also failed without load: P00  ERROR: [082]" in results["why"]


def test_the_load_ends_before_a_backup_that_takes_too_long(with_backups):
    server = with_backups
    server.settings["backup"]["load_minutes"] = 0
    server.set("backup-takes", "3")
    server.run()
    assert (server.root / "loads").read_text().splitlines()[-1] == "end backup"
    assert re.search(r"- The load stopped after \d+ s, before the backup had finished\.", server.report)


def test_a_backup_goes_on_when_the_run_is_stopped(with_backups):
    server = with_backups
    server.set("hang", "systemctl start pgbackrest-backup.service")
    results = server.run(signal.SIGTERM)
    assert (results["outcome"], results["why"]) == ("stopped", "it was told to stop")
    assert not any("systemctl stop" in call for call in server.calls())
    assert "- The backup was still running when the test ended. It goes on by itself" in server.report
    assert server.things() == server.before


@pytest.mark.parametrize(("day", "clock", "allowed"), [
    ("Sat", "22:59", True), ("Sat", "23:00", False), ("Sun", "00:30", False), ("Sun", "23:59", False), ("Mon", "04:00", True)])
def test_no_extra_full_backup(server, day, clock, allowed):
    """It would make the oldest full backup expire, and with it a week in which db can be restored to any moment."""
    server.set("day", day)
    server.set("clock", clock)
    assert server.call("start").returncode == 0
    server.settings["tests"] = ["db", "backup"]
    started = server.call("start")
    assert (started.returncode == 0) is allowed, started.stdout
    if not allowed:
        assert "The nightly backup is a full one on Sun" in started.stdout


def test_a_service_that_fails_during_the_backup_does_not_hide_how_the_backup_ended(with_backups):
    server = with_backups
    server.set("backup-takes", "3")
    server.set("errors-during-backup", "3")
    results = server.run()
    assert (results["outcome"], results["why"]) == ("failed", "RuntimeError: 3 requests to garage failed")
    assert "- **The backup finished** in 300 s, and copied 600 MB." in server.report
    assert server.things() == server.before
