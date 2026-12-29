"""roles/loadtest/files/homeserver-loadtest: nothing of a load test is left, and nothing else is touched."""

import json
import re
import shutil
import signal

import pytest
from loadtest_server import Server, together


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path / "server")


# The commands during which a run ends, by a text in them: each that creates something, and some that only use it. A stop
# doesn't cut off the first two: see test_a_stop_waits_for_what_has_to_finish.
ENDS = {
    ("db", "stopped"): ["launch", "apt-get", "--initialize", "--client=2"],
    ("db", "fails"): ["create role", "create database", "launch", "pgpass", "--initialize", "--client=2"],
    ("db", "killed"): ["create role", "create database", "launch", "--client=2"],
    ("disk", "stopped"): ["device add", "--rw=write"],
    ("disk", "fails"): ["device add", "--rw=randwrite"],
    ("disk", "killed"): ["--rw=write"],
    ("garage", "stopped"): ["apt-get", "--connections=2"],
    ("garage", "fails"): ["ImportKey", "CreateBucket", "launch", "--connections=2"],
    ("garage", "killed"): ["ImportKey", "CreateBucket", "--connections=2"],
    # The first one doesn't count, and is deleted before the others are launched.
    ("containers", "stopped"): ["-3 --ephemeral", "is-system-running"],
    ("containers", "fails"): ["-3 --ephemeral"],
    ("containers", "killed"): ["-3 --ephemeral", "delete"],
    # Here the first one is launched while there is load on db and garage.
    ("combined", "stopped"): ["-1 --ephemeral", "--client=4"],
    ("combined", "fails"): ["-1 --ephemeral"],
    ("combined", "killed"): ["-1 --ephemeral", "delete"],
}


def test_nothing_is_left_wherever_a_run_ends(tmp_path):
    def end(server, case):
        test, moment, how = case
        server.settings["tests"] = [test]
        server.set("fail" if how == "fails" else "hang", moment)
        number, result = {"stopped": (signal.SIGTERM, "success"), "killed": (signal.SIGKILL, "signal"), "fails": (None, "exit-code")}[how]
        results = server.run(number, result)
        assert server.things() == server.before, (case, server.output)
        assert results["left_behind"] == {}
        assert results["outcome"] == ("stopped" if how == "stopped" else "failed"), case
        why = {"stopped": "it was told to stop", "fails": "fake failure", "killed": "without saying why (systemd: signal)"}[how]
        assert why in results["why"], case

    together(tmp_path, [(test, moment, how) for (test, how), moments in ENDS.items() for moment in moments], end)


def test_a_stop_waits_for_what_has_to_finish(server):
    """Nothing can remove a database that Postgres is still creating."""
    incus = server.root / "bin/incus"
    incus.write_text(incus.read_text().replace("sleep 60", "sleep 1"))
    server.set("hang", "create database")
    results = server.run(signal.SIGTERM)
    assert (results["outcome"], results["why"]) == ("stopped", "it was told to stop")
    assert not any(call.startswith("launch") for call in server.calls())
    assert server.things() == server.before


def test_a_container_that_incus_is_still_creating_is_removed(server):
    server.set("hang", "launch")
    server.set("slow-launch")
    server.run(signal.SIGKILL, "signal")
    assert "Removed the container loadtest-" in server.output
    assert server.things() == server.before


def test_what_can_not_be_removed_is_reported_and_removed_later(server):
    server.set("hang", "--client=1")
    server.set("no-drop")
    results = server.run(signal.SIGTERM)
    assert server.cleaned_up.returncode == 1
    [database, login] = sorted(results["left_behind"])
    assert f"**NOT removed:** {database}: ERROR: no" in server.report
    # The container is gone all the same.
    assert set(server.things()) - set(server.before) == {
        database.replace("database ", "databases/"), login.replace("db_login ", "logins/")}

    refused = server.call("start")
    assert refused.returncode == 1
    assert "could not be removed" in refused.stdout

    server.clear("no-drop")
    stopped = server.call("stop")
    assert stopped.returncode == 0
    assert "No load test was running" in stopped.stdout
    assert server.things() == server.before


def test_the_key_stays_as_long_as_its_bucket(server):
    """The key shows whose bucket it is, so a later clean-up needs it."""
    server.settings["tests"] = ["db", "garage"]
    server.set("hang", "--connections=2")
    server.set("no-drop")
    [bucket, _, _, key] = sorted(server.run(signal.SIGTERM)["left_behind"].items())
    assert bucket[0].startswith("bucket loadtest-2")
    assert "BucketNotEmpty" in bucket[1]
    assert key[1] == "its bucket is still there"
    server.clear("no-drop")
    assert server.call("stop").returncode == 0
    assert server.things() == server.before


def test_the_load_stops_before_anything_is_removed(server):
    """Otherwise more objects would arrive while the bucket is emptied. Here `db` launched the container before the bucket was there."""
    server.settings["tests"] = ["db", "garage"]
    server.set("hang", "--connections=2")
    server.run(signal.SIGKILL, "signal")
    assert re.findall(r"^Removed the (\w+)", server.output, re.MULTILINE) == ["container", "bucket", "garage_key", "database", "db_login"]
    assert server.things() == server.before


def test_the_clean_up_waits_for_postgres(server):
    server.set("hang", "--client=1")
    server.begin(until_it_hangs=True)
    server.set("down")
    server.finish(signal.SIGTERM)
    assert not (server.root / "down").exists()
    assert server.things() == server.before


def test_something_else_with_the_same_name_is_left_alone(server):
    """It took the name after the test had gone, for example."""
    server.set("hang", "--client=1")
    run = server.call("start")
    assert run.returncode == 0
    test = json.loads((server.root / "var/lib/homeserver-loadtest/current.json").read_text())[0]["id"]
    name = f"loadtest_{test.replace('-', '_')}"
    key = "GK03"
    created = [
        ["container", f"loadtest-{test}", test, {}], ["db_login", name, test, {}], ["database", name, test, {}], ["garage_key", key, test, {}],
        ["bucket", f"loadtest-{test}", test, {"endpoint": server.settings["garage"]["endpoint"], "region": "garage", "key": key}]]
    server.set("var/lib/homeserver-loadtest/created", "".join(json.dumps(c) + "\n" for c in created))
    server.set(f"containers/loadtest-{test}", "")
    server.set(f"databases/{name}", "app")
    server.set(f"logins/{name}", "somebody's")
    server.set(f"keys/{key}", "somebody's")
    server.set(f"buckets/loadtest-{test}", "GK01")
    server.set(f"objects/loadtest-{test}_mine", "mine")
    before = server.things()
    stopped = server.call("stop")
    assert stopped.returncode == 0, stopped.stdout
    assert stopped.stdout.count("this test didn't create it") == 5
    assert server.things() == before


def test_after_a_restart_of_the_server_stop_and_start_both_clean_up(server):
    for command in ("stop", "start"):
        server.set("hang", "--client=1")
        server.begin(until_it_hangs=True)
        server.finish(signal.SIGKILL, clean_up=False)
        assert server.things() != server.before
        assert server.call(command).returncode == 0
        assert server.things() == server.before
        assert "it was cut off, for example because the server restarted" in server.results()["why"]
        shutil.rmtree(server.root / "var/lib/homeserver-loadtest")
