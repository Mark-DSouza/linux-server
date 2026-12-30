"""roles/loadtest/files/homeserver-loadtest: what a load test finds out, and when it doesn't start.

test_loadtest_stops.py and test_loadtest_clean_up.py have the rest.
"""

import re
import signal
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


def test_a_run_finds_the_saturation_points_of_garage(server):
    server.settings["tests"] = ["garage"]
    server.all_loads()
    results = server.run()
    assert results["outcome"] == "finished", server.output
    assert list(results["results"]) == ["garage small upload", "garage small download", "garage large upload", "garage large download"]
    small, large = results["results"]["garage small upload"], results["results"]["garage large download"]
    assert [step["load"] for step in small["steps"]] == [1, 2, 3, 4, 6, 8]
    assert (small["saturation"]["load"], small["saturation"]["throughput"]) == (4, 300)
    # 300 objects of 2 MiB.
    assert (large["saturation"]["load"], large["saturation"]["throughput"]) == (4, 629.1)
    assert large["steps"][0]["response_ms"] == {"download": {"average": 20.0, "p95": 35.0}}
    assert "## Uploads of small objects (1 KiB) to garage" in server.report
    assert "**Saturation point:** 4 connections, 300 objects/s." in server.report
    assert "**Saturation point:** 4 connections, 629.1 MB/s." in server.report
    assert server.things() == server.before


def test_a_refused_request_to_garage_fails_the_run(server):
    server.settings["tests"] = ["garage"]
    server.set("errors", "3")
    results = server.run()
    assert (results["outcome"], results["why"]) == ("failed", "RuntimeError: 3 requests to garage failed")
    assert server.things() == server.before


def test_the_hardware_of_the_host(server):
    server.settings["tests"] = ["cpu", "disk", "memory", "network"]
    server.set("wsl-network", '{"delay_ms": {"average": 8.1, "p95": 12.5}, "to_server_mbit": 41.5, "to_wsl_mbit": 55.2}')
    results = server.run()
    assert results["outcome"] == "finished", server.output
    figures = {
        test: [(f["what"], f["where"], f["figure"], f["unit"]) for f in result["figures"]] for test, result in results["results"].items()}
    assert figures["cpu"] == [("1 thread", "", 100.5, "events/s"), ("4 threads", "", 400.5, "events/s")]
    assert figures["memory"] == [
        ("Reading, 1 thread", "", 1000, "MiB/s"), ("Reading, 4 threads", "", 4000, "MiB/s"),
        ("Writing, 1 thread", "", 1000, "MiB/s"), ("Writing, 4 threads", "", 4000, "MiB/s"),
    ]
    assert figures["disk"] == [
        ("Large sequential writes", "host", 104.9, "MB/s"), ("Large sequential writes", "pool", 52.4, "MB/s"),
        ("Large sequential reads", "host", 104.9, "MB/s"), ("Large sequential reads", "pool", 52.4, "MB/s"),
        ("Small random reads", "host", 100, "reads/s"), ("Small random reads", "pool", 50, "reads/s"),
        ("Small random writes", "host", 100, "writes/s"), ("Small random writes", "pool", 50, "writes/s"),
    ]
    assert figures["network"] == [
        ("Delay, there and back", "", 8.1, "ms"), ("From WSL to the server", "", 41.5, "Mbit/s"), ("From the server to WSL", "", 55.2, "Mbit/s")]
    assert results["results"]["disk"]["figures"][7]["response_ms"] == {"average": 11.0, "p95": 25.0}
    assert "- **Small random writes:** the pool does 50% of what the host does." in server.report
    assert re.search(r"^\| Small random writes \| pool \| 50 writes/s \| 11 / 25 \| 5% \| 7% \| 0% \| 2048 \| 57.5 \| 0.00 \|$", server.report, re.MULTILINE)
    # One container for all of them.
    assert sum(call.startswith("launch") for call in server.calls()) == 1
    assert server.things() == server.before


def test_the_disk_test_can_only_write_a_file_of_its_own(server):
    server.settings["tests"] = ["disk"]
    server.set("hang", "--rw=write")
    server.begin(until_it_hangs=True)
    [file] = (server.root / "var/lib/homeserver-loadtest").glob("disk-*")
    assert file.stat().st_size == 1024**2
    server.finish(signal.SIGTERM)
    calls = " ".join(server.calls())
    assert f"device add loadtest-{file.name.removeprefix('disk-')} host-disk disk source={file} path=/mnt/host-disk" in calls
    # The shell counts 512 bytes.
    assert calls.count("ulimit -f 2048 ") == calls.count("fio --name") == 1
    assert not file.exists()


def test_a_network_that_wsl_can_not_measure_fails_the_run(server):
    server.settings["tests"] = ["network"]
    # It is asked twice, because one failure can be the Wi-Fi.
    server.set("wsl-network", "\n\n")
    results = server.run()
    assert (server.root / "wsl-asked").read_text() == "network 1\n" * 2
    assert (results["outcome"], results["why"]) == ("failed", "RuntimeError: WSL could not do this: network")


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
    for tests, why in ((["nonsense"], "There is no load test 'nonsense'. There are: backup, combined, containers, cpu, "), ([], "No load test was chosen")):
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
