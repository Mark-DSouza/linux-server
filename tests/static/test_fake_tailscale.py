"""The fake `tailscale` that stands in for joining the tailnet (tests/target/fake/tailscale)."""

import json

import pytest

# As the role calls it. The key is not a real one.
KEY = "not-a-real-key"
UP = ["up", f"--auth-key={KEY}", "--hostname=homeserver", "--accept-dns=false",
      "--advertise-routes=10.77.0.0/24", "--timeout=120s"]

# A logged-out node: `set` works, and `debug prefs` shows the name it was given.
REAL = """#!/bin/bash
case "$*" in
  "status --json") echo '{"BackendState": "NeedsLogin", "Version": "1", "Self": {"HostName": "runner"}}' ;;
  "debug prefs") echo "{\\"Hostname\\": \\"$(cat name)\\"}" ;;
  set\\ *) echo "$*" >>set; for arg; do case $arg in --hostname=*) echo -n "${arg#*=}" >name ;; esac; done ;;
  *) echo "real: $*"; exit 3 ;;
esac
"""


@pytest.fixture
def tailscale(run, tmp_path):
    """tailscale(args...): call the fake, on top of the real command above."""
    real = tmp_path / "real"
    real.write_text(REAL)
    real.chmod(0o755)
    env = {"FAKE_TAILSCALE_REAL": str(real), "FAKE_TAILSCALE_STATE": str(tmp_path / "state")}
    return lambda *args: run("target/fake/tailscale", *args, env=env)


def status(tailscale):
    return json.loads(tailscale("status", "--json").stdout)


def test_a_node_starts_logged_out(tailscale):
    assert status(tailscale)["BackendState"] == "NeedsLogin"


def test_up_logs_the_node_in_with_its_settings(tailscale, tmp_path):
    result = tailscale(*UP)
    assert result.returncode == 0, result.stdout
    assert status(tailscale) == {"BackendState": "Running", "Version": "1", "Self": {"HostName": "homeserver"}}
    assert (tmp_path / "set").read_text() == (
        "set --hostname=homeserver --accept-dns=false --advertise-routes=10.77.0.0/24\n")


def test_a_joined_node_shows_a_changed_name(tailscale):
    tailscale(*UP)
    tailscale("set", "--hostname=other")
    assert status(tailscale)["Self"]["HostName"] == "other"


def test_calls_are_recorded_without_the_auth_key(tailscale, tmp_path):
    tailscale(*UP)
    tailscale("set", "--hostname=other")
    assert (tmp_path / "state" / "calls").read_text().splitlines() == [
        "up --auth-key=HIDDEN " + " ".join(UP[2:]),
        "set --hostname=other",
    ]
    assert (tmp_path / "state" / "auth-key").read_text() == KEY


def test_a_refused_key_leaves_the_node_logged_out(tailscale, tmp_path):
    status(tailscale)
    (tmp_path / "state" / "refuse").touch()
    result = tailscale(*UP)
    assert result.returncode == 1
    # As the real command may do; the role has to keep it out of the output.
    assert KEY in result.stdout
    assert status(tailscale)["BackendState"] == "NeedsLogin"


@pytest.mark.parametrize("args", [["up"], ["up", "--auth-key="], ["login", f"--auth-key={KEY}"]])
def test_other_ways_to_log_in_fail(tailscale, args):
    """They would wait for a person, or reach the real Tailscale service."""
    result = tailscale(*args)
    assert result.returncode == 1
    assert "real:" not in result.stdout
    assert status(tailscale)["BackendState"] == "NeedsLogin"


def test_any_other_command_is_the_real_one(tailscale):
    result = tailscale("version")
    assert (result.stdout, result.returncode) == ("real: version\n", 3)
