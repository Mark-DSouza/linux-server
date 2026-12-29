"""roles/loadtest/files/homeserver-loadtest: the server's part of an overload. test_overload_session.py has WSL's part."""

import json
import signal

import pytest
from loadtest_server import CALM, GIB, Server, at_the_same_time


@pytest.fixture
def server(tmp_path):
    server = Server(tmp_path / "server")
    server.settings |= {"tests": ["overload"], "ignore": ["ssh", "memory"]}
    server.overload = lambda **what: server.settings.update(
        overload={"name": "practice", "seconds": 1, "begin_s": 20, "minutes": 5, **what})
    return server


def kept(server):
    return {name.partition("/")[0] for name in set(server.things()) - set(server.before)}


def overload(server):
    results = server.run()
    assert results["outcome"] == "finished", server.output
    return results["results"]["overload"]


def test_containers_get_their_load_and_only_the_write_checks_data_is_kept(server):
    server.overload(containers=2, loops=3, memory_mib=512, processes=1000, writers=4)
    result = overload(server)
    launches = [call for call in server.calls() if call.startswith("launch")]
    assert len(launches) == 2
    for launch in launches:
        assert "limits.memory=256MiB" in launch
        assert "privileged" not in launch
    [load] = {call.partition("cat >/root/load ")[2] for call in server.calls() if "cat >/root/load" in call}
    for part in ("seq 3", "1..512", "< 1000", "seq 4"):
        assert part in load
    # It ends by itself, also when nobody is left to end it.
    assert sum("timeout --kill-after=5 1 sh /root/load" in call for call in server.calls()) == 2
    assert result["server"]["cpu_busy"] > 0
    # The write check still has to compare.
    assert kept(server) == {"databases", "logins", "keys", "buckets"}
    assert server.call("stop").returncode == 0
    assert server.things() == server.before


def test_the_load_goes_on_in_a_new_container_when_one_dies(server):
    server.overload(containers=1, memory_mib=512)
    server.settings["overload"]["seconds"] = 8
    server.set("dying", "1")
    assert overload(server)["noticed"] == {"A whole container stopped under its load": 1}
    calls = server.calls()
    assert len([call for call in calls if call.startswith("launch")]) == 2
    assert sum("cat >/root/load" in call for call in calls) == 2
    assert sum("sh /root/load" in call for call in calls) == 2
    assert not [name for name in kept(server) if name == "containers"]


def test_a_load_that_fails_in_a_running_container_is_an_error(server):
    server.overload(containers=1, memory_mib=512)
    server.set("fail", "sh /root/load")
    assert server.run()["outcome"] == "failed"


def test_the_logins_for_wsl(server):
    server.overload(from_wsl={"connections": 60})
    server.set("no-begin")
    server.begin()
    handed_over = server.root / "run/homeserver-loadtest/overload.json"
    server.until(handed_over.exists)
    logins = json.loads(handed_over.read_text())
    assert handed_over.parent.stat().st_mode & 0o77 == 0
    assert logins["id"] == json.loads((server.root / "var/lib/homeserver-loadtest/current.json").read_text())[0]["id"]
    # The load has a login of its own, so that it can't reach what the write check wrote.
    assert logins["check"]["db"]["user"] != logins["load"]["db"]["user"]
    assert logins["check"]["garage"]["bucket"] != logins["load"]["garage"]["bucket"]
    assert not at_work(server)
    (handed_over.parent / "overload-begin").touch()
    results = server.finish()
    assert results["outcome"] == "finished", server.output
    assert not handed_over.exists()
    for secret in (logins["check"]["db"]["password"], logins["load"]["garage"]["secret"]):
        assert secret not in json.dumps(results)


def at_work(server):
    return any("/root/load" in call for call in server.calls())


def test_without_wsl_nothing_begins(server):
    server.overload(containers=1, loops=1, begin_s=0.5)
    server.set("no-begin")
    results = server.run()
    assert results["outcome"] == "failed"
    assert "WSL didn't say that it was ready" in results["why"]
    assert not any("timeout" in call for call in server.calls())


def test_as_many_containers_as_the_container_total_allows(server):
    server.overload(containers=8, memory_mib=512)
    # db, garage and somebody's own are there already.
    server.set("container-total", "5")
    result = overload(server)
    assert result["containers"] == 2
    assert result["noticed"] == {"The container total had room for 2 of the 8 containers": 1}


def test_disk_space_ends_at_the_quota(server):
    server.overload(containers=1, fill_gib=5)
    server.set("pool-free", str(200 * GIB))
    server.set("quota", "3")
    assert overload(server)["noticed"] == {"A container was refused more disk space after 15 GiB: Disk quota exceeded": 1}


def test_disk_space_without_a_quota_ends_before_the_pool_is_full(server):
    server.overload(containers=1, fill_gib=5)
    server.set("pool-free", str(47 * GIB))
    # The stop condition's limit is 20 GiB.
    assert overload(server)["noticed"] == {
        "Nothing stopped a container from taking 25 GiB of disk space. This test did, with 22 GiB left in the Incus pool": 1}


def test_db_and_garage_get_load_and_a_failure_is_noticed(server):
    server.overload(services=True)
    server.set("load-takes", "1")
    server.set("errors", "3")
    result = overload(server)
    assert {"db", "upload", "download"} in at_the_same_time(server)
    assert result["noticed"]["garage: 3 requests to garage failed"] >= 1


def test_containers_are_created_quickly(server):
    server.overload(launches=3)
    overload(server)
    calls = server.calls()
    assert len([call for call in calls if call.startswith("launch")]) >= 3
    assert not [name for name in kept(server) if name == "containers"]


def test_load_from_wsl_next_to_load_on_the_server(server):
    server.overload(services=True, from_wsl={"connections": 40})
    overload(server)
    # One scratch database for both, and one for the write check.
    assert sum("create database" in call for call in server.calls()) == 2
    assert sum("CreateBucket" in call for call in server.calls()) == 2


def test_an_overload_only_runs_from_its_own_playbook(server):
    refused = server.call("start")
    assert refused.returncode == 1
    assert "overload.yml" in refused.stdout


def test_a_full_server_refuses_new_containers_and_that_is_noticed(server):
    server.overload(launches=2)
    server.set("container-total", "3")
    noticed = overload(server)["noticed"]
    assert list(noticed) == ["Incus refused a container that doesn't fit in the container total"]


def test_a_backup_during_an_overload(server):
    server.overload(backup=True, containers=1, loops=1)
    server.set("backups", "[]")
    server.set("backups-after", "[]")
    server.set("backup-takes", "2")
    assert overload(server)["noticed"] == {"The backup finished": 1}
    assert (server.root / "var/lib/homeserver-loadtest/backups-under-load").read_text().strip()


def test_a_backup_that_fails(server):
    server.overload(backup=True)
    server.set("backup-fails", "\n")
    [noticed] = overload(server)["noticed"]
    assert noticed.startswith("The backup FAILED: P00  ERROR: [082]")


def test_no_full_backup_by_accident(server):
    server.overload(backup=True)
    server.set("day", "Sun")
    refused = server.call("start")
    assert refused.returncode == 1
    assert "The oldest full backup would expire" in refused.stdout


def test_a_load_that_does_not_run_is_no_overload(server):
    server.overload(containers=1, loops=1)
    server.set("fail", "sh /root/load")
    results = server.run()
    assert (results["outcome"], "fake failure" in results["why"]) == ("failed", True)


@pytest.mark.parametrize(("number", "result"), [(signal.SIGTERM, "success"), (signal.SIGKILL, "signal")])
def test_a_stop_ends_the_load(server, number, result):
    server.overload(containers=2, loops=1, services=True)
    server.set("hang", "sh /root/load")
    results = server.run(number, result)
    assert results["left_behind"] == {}
    assert "containers" not in kept(server)


def test_the_temperature_ends_it_but_slow_logins_and_little_memory_do_not(server):
    low = CALM | {"memory_available": 10 * 1024**2, "ssh_silent_s": 500, "ssh_login_s": 60}
    server.overload(containers=1, loops=1)
    server.measure(low, low)
    overload(server)


def test_too_hot(server):
    server.overload(containers=1, loops=1, seconds=30)
    server.measure(*[CALM] * 5, CALM | {"cpu_temp_c": 85.0})
    results = server.run()
    assert (results["outcome"], results["why"]) == ("stopped", "the CPU reached 85 °C (limit: 85)")


def test_the_check_before_a_session_starts_nothing(server):
    server.overload(containers=1, loops=1)
    checked = server.call("check")
    assert checked.returncode == 0, checked.stdout
    assert not (server.root / "systemd-run-calls").exists()
    server.set("clock", "01:30")
    refused = server.call("check")
    assert refused.returncode == 1
    assert "Too close to the nightly backup" in refused.stdout


def test_what_there_is_to_read(server):
    server.overload(containers=1, fill_gib=5)
    server.set("pool-free", str(200 * GIB))
    server.set("quota", "1")
    overload(server)
    assert "## Overload: practice" in server.report
    assert "- A container was refused more disk space after 5 GiB: Disk quota exceeded" in server.report
