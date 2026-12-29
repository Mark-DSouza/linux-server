"""roles/loadtest/files/homeserver-loadtest: what a load test finds out, and when it doesn't start.

test_loadtest_stops.py and test_loadtest_clean_up.py have the rest.
"""

import re
import sys

import pytest
from loadtest_server import CALM, Server, together


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path / "server")


def test_a_run_finds_the_saturation_point_of_db(server):
    server.all_loads()
    results = server.run()
    assert results["outcome"] == "finished", server.output
    db = results["results"]["db"]
    # 6, 8 and 12 clients do no more than 10% more than 4 do. After two such steps it's clear.
    assert [step["load"] for step in db["steps"]] == [1, 2, 3, 4, 6, 8]
    assert db["steps"][0]["throughput"] == 100
    assert db["steps"][0]["response_ms"] == {"read": {"average": 2.0, "p95": 3.0}, "write": {"average": 40.0, "p95": 40.0}}
    assert (db["saturation"]["load"], db["saturation"]["throughput"], db["saturation"]["reached"]) == (4, 300, True)
    assert server.things() == server.before


def test_the_results_are_written_for_reading_too(server):
    server.all_loads()
    server.measure({**CALM, "disk_busy": 0.97})
    server.run()
    assert "**The test finished**" in server.report
    assert "Everything that the test created is gone." in server.report
    assert "**Saturation point:** 4 clients, 300 transactions/s. More clients added no more work." in server.report
    assert "**Ran out:** disk" in server.report
    assert re.search(r"^\| 4 \| 300 \| 2 / 3 \| 40 / 40 \| 5% \| 97% \| 0% \| 2048 \| 57.5 \| 0.7 \| 0.00 \|$", server.report, re.MULTILINE)


RAN_OUT = [
    ({"disk_busy": 0.97}, ["disk"]),
    ({"cpu_busy": 0.95}, ["CPU"]),
    ({"cpu_busy": 0.95, "disk_busy": 1}, ["CPU", "disk"]),
    ({"memory_waiting": 0.3, "disk_busy": 0.99}, ["disk", "memory"]),
    # A limit in the service itself.
    ({"cpu_busy": 0.5, "disk_busy": 0.4}, []),
]


def test_the_resource_that_ran_out(tmp_path):
    def run(server, case):
        server.settings["db"]["clients"] = [4, 6]
        server.measure({**CALM, **case[0]})
        return server.run()["results"]["db"]["saturation"]["ran_out"]

    assert together(tmp_path, RAN_OUT, run) == [ran_out for _, ran_out in RAN_OUT]


# Transactions per second for each number of clients that is tried, the saturation point, and whether it was reached.
SATURATION = [
    # One step without a gain, such as a checkpoint, isn't the end.
    ({1: 100, 2: 190, 3: 185, 4: 300, 6: 310, 8: 305}, 4, True),
    # Several small gains make one.
    ({1: 100, 2: 105, 3: 111, 4: 116, 6: 118}, 3, True),
    # More load than the test can give.
    ({1: 100, 2: 200, 3: 300, 4: 400, 6: 600, 8: 800, 12: 1200}, 12, False),
]


def test_the_saturation_point(tmp_path):
    def run(server, case):
        throughput, point, reached = case
        server.all_loads()
        server.throughput(throughput)
        db = server.run()["results"]["db"]
        assert [step["load"] for step in db["steps"]] == list(throughput), server.output
        assert (db["saturation"]["load"], db["saturation"]["reached"]) == (point, reached)
        assert ("not reached" in server.report) is not reached

    together(tmp_path, SATURATION, run)


def test_other_clients_of_postgres_keep_a_connection(server):
    server.all_loads()
    server.set("connections", "3")
    assert [step["load"] for step in server.run()["results"]["db"]["steps"]] == [1, 2, 3]


# --- Start and stop

def test_start_hands_the_run_and_its_clean_up_to_systemd(server):
    started = server.call("start")
    assert started.returncode == 0, started.stdout
    arguments = (server.root / "systemd-run-calls").read_text().splitlines()
    program = str((server.root / "program/loadtest").resolve())
    assert arguments[-2:] == [program, "run"]
    assert f"--property=ExecStopPost={program} clean-up" in arguments
    assert "--unit=homeserver-loadtest" in arguments


def test_only_one_test_runs_at_a_time(server):
    server.set("unit", "active")
    refused = server.call("start")
    assert refused.returncode == 1
    assert "already running" in refused.stdout
    assert not (server.root / "systemd-run-calls").exists()


def test_stop_stops_the_unit(server):
    server.set("unit", "active")
    stopped = server.call("stop")
    assert stopped.returncode == 0
    assert "The load test was stopped" in stopped.stdout
    assert "stop homeserver-loadtest" in (server.root / "systemctl-calls").read_text()


def test_an_unknown_test_is_refused(server):
    for tests, why in ((["nonsense"], "There is no load test 'nonsense'. There are: db"), ([], "No load test was chosen")):
        server.settings["tests"] = tests
        refused = server.call("start")
        assert refused.returncode == 1
        assert why in refused.stdout


def test_a_server_whose_temperature_is_unknown_is_refused(server):
    server.measure({**CALM, "cpu_temp_c": None})
    refused = server.call("start")
    assert refused.returncode == 1
    assert "temperature can't be read" in refused.stdout
    server.settings["require_temperature"] = False
    assert server.run()["outcome"] == "finished"


def test_a_server_that_can_not_be_measured_is_refused(server):
    (server.root / "program/measure").write_text(f"#!{sys.executable}\nraise FileNotFoundError('proc/stat')\n")
    refused = server.call("start")
    assert refused.returncode == 1
    assert "The server can't be measured" in refused.stdout
    assert "proc/stat" in refused.stdout


# The backup is at 02:30 and gets an hour, and a test can take one.
@pytest.mark.parametrize(("clock", "allowed"), [
    ("01:29", True), ("01:30", False), ("02:29", False), ("02:30", False), ("03:29", False), ("03:30", True), ("14:00", True),
])
def test_no_start_around_the_nightly_backup(server, clock, allowed):
    server.set("clock", clock)
    started = server.call("start")
    assert (started.returncode == 0) is allowed, started.stdout
    if not allowed:
        assert "Too close to the nightly backup at 02:30" in started.stdout
        server.settings["during_backup"] = True
        assert server.call("start").returncode == 0


def test_around_midnight(server):
    server.settings["backup"]["time"] = "00:15"
    for clock, allowed in (("23:14", True), ("23:15", False), ("00:14", False), ("01:15", True)):
        server.set("clock", clock)
        assert (server.call("start").returncode == 0) is allowed, clock


def test_no_start_during_a_backup_at_another_time(server):
    server.set("backup", "activating")
    refused = server.call("start")
    assert refused.returncode == 1
    assert "A backup is running" in refused.stdout
