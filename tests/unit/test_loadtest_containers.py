"""roles/loadtest/files/homeserver-loadtest: how many containers fit, and that the test stops before the server is short of memory."""

import re
import signal

import pytest
from loadtest_server import Server, together

MIB = 1024**2


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path / "server")


# What the server is like, how many containers the test then launches, and why it stops there.
FULL = {
    # Three were there before.
    "the container total": ({"container-total": 7}, {}, 4, "the container total has no room for another one"),
    # With 2048 MiB available and 200 MiB for each, 1048 MiB are left after 5. The next one's cap would leave less than 800.
    "a safe point": ({"container-uses": 200 * MIB}, {"memory_left_mib": 800, "most": 20}, 5,
                     "1048 MiB of the server's memory was left. Another one can take 256 MiB, and 800 MiB has to stay available"),
    "slow launches": ({}, {"launch_s": 0}, 1, "the last one took longer than 0 s to launch"),
    "the most to launch": ({}, {}, 5, "the test launches no more than 5"),
    "no room at all": ({"container-total": 3}, {}, 0, "the container total has no room for another one"),
    "no memory to begin with": ({"container-uses": 0}, {"memory_left_mib": 1800}, 0,
                                "2048 MiB of the server's memory was left. Another one can take 256 MiB, and 1800 MiB has to stay available"),
}


def test_how_many_containers_fit(tmp_path):
    def run(server, name):
        files, settings, fit, why = FULL[name]
        server.settings["tests"] = ["containers"]
        server.settings["containers"] |= settings
        for file, content in files.items():
            server.set(file, str(content))
        results = server.run()
        assert results["outcome"] == "finished", server.output
        containers = results["results"]["containers"]
        assert (len(containers["launches"]), containers["ended"]) == (fit, why), name
        assert server.things() == server.before
        assert f"- **Containers that fit:** {fit}, with a memory cap of 256 MiB each, next to db (256MiB), garage (256MiB), loadtest-mine (256MiB)" in server.report
        assert f"- **No more, because** {why}." in server.report

    together(tmp_path, FULL, run)


def test_what_a_container_takes(server):
    server.settings["tests"] = ["containers"]
    server.set("container-uses", str(70 * MIB))
    launches = server.run()["results"]["containers"]["launches"]
    # Without what the kernel can drop.
    assert [launch["memory"] for launch in launches] == [31 * MIB] * 5
    assert [launch["memory_available"] // MIB for launch in launches] == [1978, 1908, 1838, 1768, 1698]
    assert all(0 < launch["launch_s"] <= launch["ready_s"] < 10 for launch in launches)
    assert "- **Memory:** each one takes 70 MiB of the server's" in server.report
    assert re.search(r"^\| 5 \| [\d.]+ \| [\d.]+ \| 31 \| 1698 \| 5% \| 7% \| 0% \| 57.5 \| 0.00 \|$", server.report, re.MULTILINE)


def test_another_failure_to_launch_fails_the_run(server):
    server.settings["tests"] = ["containers"]
    server.set("fail", "launch")
    results = server.run()
    assert results["outcome"] == "failed"
    assert "fake failure" in results["why"]


def test_a_stopped_run_says_how_many_containers_there_were(server):
    server.settings["tests"] = ["containers"]
    server.set("hang", "-4 --ephemeral")
    server.run(signal.SIGTERM)
    assert "- **Containers that fit:** at least 2, with" in server.report
    assert server.things() == server.before
