"""roles/loadtest/files/homeserver-loadtest: load on db, garage and Incus together, and from WSL."""

import json
import re
import signal
import time

import pytest
from loadtest_server import Server, at_the_same_time


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path / "server")


def test_everything_together_next_to_each_service_alone(server):
    server.settings["tests"] = ["combined"]
    server.set("load-takes", "1")
    results = server.run()
    assert results["outcome"] == "finished", server.output
    # The first one only fills the caches.
    assert at_the_same_time(server) == [{"db"}, {"db"}, {"upload", "download"}, {"db", "upload", "download"}]
    figures = {(f["what"], f["where"]): (f["figure"], f["unit"]) for f in results["results"]["combined"]["figures"]}
    for where in ("service alone", "combined run"):
        assert figures["db: reads and writes, 4 clients", where] == (300, "transactions/s")
        assert figures["db: time for a write", where] == (40, "ms")
        assert figures["garage: uploads of small objects, 2 connections", where] == (190, "objects/s")
        assert figures["garage: downloads of small objects, 2 connections", where] == (190, "objects/s")
        assert figures["Incus: launching a container", where][0] > 0
    assert "- **db: reads and writes, 4 clients:** the combined run does 100% of what the service alone does." in server.report
    assert "- **db: time for a write:** the combined run takes 1.0 times as long as the service alone." in server.report
    # Next to each other.
    assert re.search(r"^\| db: time for a write \| service alone \| .*\n\| db: time for a write \| combined run \|", server.report, re.MULTILINE)
    assert server.things() == server.before


def test_tests_share_the_scratch_database_and_bucket(server):
    server.settings["tests"] = ["db", "garage", "combined"]
    results = server.run()
    assert results["outcome"] == "finished", server.output
    assert sum("create database" in call for call in server.calls()) == 1
    assert sum("CreateBucket" in call for call in server.calls()) == 1
    assert server.things() == server.before


def test_a_service_that_fails_under_the_combined_load_fails_the_run(server):
    server.settings["tests"] = ["combined"]
    server.set("errors", "3")
    results = server.run()
    assert (results["outcome"], results["why"]) == ("failed", "RuntimeError: 3 requests to garage failed")
    assert server.things() == server.before


# --- From WSL

NETWORK = '{"delay_ms": {"average": 8.0, "p95": 12.5}, "to_server_mbit": 40.0, "to_wsl_mbit": 4000.0}'


def test_what_a_user_in_wsl_gets(server):
    server.settings["tests"] = ["wsl"]
    # The first answer never comes, for example because the Wi-Fi was away.
    server.set("wsl-network", f"\n{NETWORK}")
    server.set("wsl-db", '{"read": {"average": 10.0, "p95": 20.0}, "write": {"average": 60.0, "p95": 90.0}}')
    server.set("wsl-upload", '{"mbit": 30.0}')
    server.set("wsl-download", '{"mbit": 1000.0}')
    results = server.run()
    assert results["outcome"] == "finished", server.output
    asked = [line.split(maxsplit=1) for line in (server.root / "wsl-asked").read_text().splitlines()]
    assert [what for what, _ in asked] == ["network", "network", "db", "upload", "download"]
    _, _, on_db, upload, download = (json.loads(settings) for _, settings in asked)
    assert (on_db["seconds"], on_db["host"], on_db["scale"]) == (1, "10.77.0.20", 1)
    assert on_db["database"].startswith("loadtest_2")
    # What the network can do in a second, but at most 64 MiB.
    assert (upload["bytes"], download["bytes"]) == (5_000_000, 5_000_000)
    assert upload["bucket"].startswith("loadtest-2")
    assert "## From WSL" in server.report
    assert "- **WSL waits for an answer:** the read in db takes 1.2 times as long as the network alone." in server.report
    assert "- **WSL waits for an answer:** the write in db takes 7.5 times as long as the network alone." in server.report
    assert "- **From WSL to the server:** the upload to garage does 75% of what the network alone does." in server.report
    assert "- **From the server to WSL:** the download from garage does 25% of what the network alone does." in server.report
    assert server.things() == server.before


def test_the_logins_for_wsl_are_not_readable_by_others(server):
    server.settings["tests"] = ["wsl"]
    server.set("wsl-network", NETWORK)
    server.begin()
    wanted = server.root / "run/homeserver-loadtest/wsl-wanted"
    until = time.monotonic() + 20
    while not wanted.exists() or not wanted.read_text().startswith("db "):
        assert time.monotonic() < until
        time.sleep(0.01)
    assert wanted.parent.stat().st_mode & 0o77 == 0
    server.finish(signal.SIGTERM)
    assert not wanted.exists()
    # Nor in the results.
    assert "password" not in json.dumps(server.results())
    assert "secret" not in json.dumps(server.results())
