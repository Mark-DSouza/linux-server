"""roles/loadtest/files/homeserver-loadtest: the conditions that stop a load test, with recorded measurements."""

import shutil

import pytest
from loadtest_server import CALM, GIB, Server, together


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path / "server")


def slow(*logins):
    """A series in which SSH logins took so many seconds."""
    return [{**CALM, "ssh_login_s": s, "ssh_login_at": 1000.0 + 10 * i} for i, s in enumerate(logins) for _ in range(3)]


def writing(*gigabytes):
    return [{**CALM, "disk_written": 5 * GIB + int(gb * 1000**3)} for gb in gigabytes]


STOPS = {
    "temperature": ([CALM, {**CALM, "cpu_temp_c": 84.9}, {**CALM, "cpu_temp_c": 85.0}], "the CPU reached 85 °C (limit: 85)"),
    "written": (writing(0, 30, 60.5), "the load tests have written 100 GB in total (limit: 100)"),
    "disk space": ([CALM, {**CALM, "disk_free": 19.9 * GIB}], "only 20 GiB of disk space is free (limit: 20)"),
    "slow logins": (slow(0.7, 6.2, 5.0), "two SSH logins in a row took 6.2 and 5.0 s (limit: 5)"),
    "no logins": ([CALM, {**CALM, "ssh_silent_s": 121}], "there was no SSH login from WSL for 121 s (limit: 120)"),
    "memory": ([CALM, {**CALM, "memory_available": 200 * 1024**2}], "only 200 MiB of memory is available (limit: 256)"),
}


def test_a_stop_condition_ends_the_run(tmp_path):
    def run(server, name):
        measurements, why = STOPS[name]
        server.measure(*measurements)
        (server.root / "var/lib/homeserver-loadtest").mkdir(parents=True)
        server.set("var/lib/homeserver-loadtest/written", str(40 * 1000**3))
        results = server.run()
        assert (results["outcome"], results["why"]) == ("stopped", why)
        assert f"**The test stopped: {why}**" in server.report
        assert server.things() == server.before

    together(tmp_path, STOPS, run)


GOES_ON = [
    # One slow login can be the Wi-Fi.
    slow(0.7, 9, 0.8, 9, 0.7),
    writing(0, 59),
    # The kernel counts from 0 after a restart.
    [*writing(50), {**CALM, "disk_written": 0}, {**CALM, "disk_written": 1000**3}],
    [{**CALM, "cpu_temp_c": 84.9, "memory_available": 256 * 1024**2, "disk_free": 20 * GIB, "ssh_silent_s": 119}],
    # Right after the start.
    [{**CALM, "ssh_login_s": None, "ssh_login_at": 1000.0}],
]


def test_nothing_else_ends_it(tmp_path):
    def run(server, measurements):
        server.measure(*measurements)
        assert server.run()["outcome"] == "finished", server.output

    together(tmp_path, GOES_ON, run)


def test_an_overload_ignores_slow_logins_and_low_memory_only(server):
    server.settings["ignore"] = ["ssh", "memory"]
    server.measure(*slow(20, 30, 30), {**CALM, "ssh_silent_s": 999, "memory_available": 0})
    assert server.run()["outcome"] == "finished", server.output
    for condition in ("temperature", "written", "disk", "nonsense"):
        server.settings["ignore"] = ["ssh", condition]
        refused = server.call("start")
        assert refused.returncode == 1
        assert f"can't be switched off: {condition}" in refused.stdout


def test_what_all_runs_wrote_adds_up(server):
    server.measure(*writing(0, 60))
    assert server.run()["written_in_total"] == 60 * 1000**3
    shutil.rmtree(server.root / "var/lib/homeserver-loadtest/results")
    results = server.run()
    assert "have written 120 GB in total" in results["why"]
    assert results["written"] == 60 * 1000**3
    refused = server.call("start")
    assert refused.returncode == 1
    assert "have written 120 GB in total, and the limit is 100" in refused.stdout


@pytest.mark.parametrize(("how", "limit", "why"), [
    ("measure-ends", 30, "the server can't be measured any more"),
    ("measure-hangs", 1, "there was no measurement for 1 s"),
])
def test_a_run_that_can_not_be_guarded_fails(server, how, limit, why):
    server.set(how)
    server.set("hang", "--initialize")
    server.settings["limits"]["measurement_s"] = limit
    results = server.run()
    assert (results["outcome"], results["why"]) == ("failed", f"RuntimeError: {why}")
    assert server.things() == server.before


def test_a_run_that_takes_too_long_stops(server):
    server.set("hang", "--initialize")
    server.settings["max_minutes"] = 0.02
    results = server.run()
    assert (results["outcome"], results["why"]) == ("stopped", "it took more than 0.02 minutes")
