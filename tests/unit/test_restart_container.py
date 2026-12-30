"""roles/incus/files/restart-container.sh: a container restarts only once its service has stopped cleanly.

`incus` is a fake with one container, whose state is in files. The test decides
how the service, the container's systemd and its shutdown behave.
tests/integration/backup does it with the real containers.
"""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
import yaml
from render import REPO

SCRIPT = REPO / "roles/incus/files/restart-container.sh"
MARK = "user.needs_restart"

# Files: `container` (RUNNING or STOPPED), `service` (yes or no: it has a process), `result` (systemd's last result for it),
# `marked`, and what the test wants: service-stop (clean, unclean, never), dead (its systemd doesn't answer), hangs, broken-start,
# no-units (only the listing of units fails), no-force (forcing it fails), lost (the container's stop fails, and Incus doesn't
# answer the next question about its state).
FAKE = f"""
cd "$SERVER"
echo "$*" >>calls
systemctl() {{
  [ ! -e dead ] || {{ echo "Transport endpoint is not connected" >&2; exit 1; }}
  case $1 in
    list-units)
      [ ! -e no-units ] || {{ echo "Failed to list units: Connection timed out" >&2; exit 1; }}
      if [ "$(cat service)" = yes ]; then echo "$(cat unit) loaded active running A service"; fi ;;
    stop)
      case $(cat service-stop) in
        clean) echo no >service; echo success >result ;;
        unclean) echo no >service; echo timeout >result ;;
        never) exit 124 ;;
      esac ;;
    start) [ ! -e broken-start ] || exit 1; echo yes >service; echo success >result ;;
    show) cat result ;;
  esac
}}
case $1 in
  list)
    if [ -e unreachable ]; then rm unreachable; exit 1; fi
    echo "other,RUNNING"; echo "db,$(cat container)" ;;
  config)
    case $2 in
      get) [ ! -e marked ] || echo true ;;
      unset) [ "$4" = {MARK} ] && rm marked ;;
    esac ;;
  start) [ "$(cat container)" = STOPPED ] && echo RUNNING >container && echo yes >service && rm -f dead hangs ;;
  stop)
    [ "$(cat container)" = RUNNING ] || exit 1
    if [ "$2" = --force ]; then
      [ ! -e no-force ] || exit 1
      echo "forced with service: $(cat service)" >forced
    elif [ -e refused ]; then exit 1
    elif [ -e lost ]; then touch unreachable; exit 1
    elif [ -e hangs ]; then sleep "${{3}}"; touch dead; exit 1; fi
    echo "service at the stop: $(cat service)" >stopped
    echo STOPPED >container ;;
  exec)
    [ "$(cat container)" = RUNNING ] && [ "$3 $4" = "-- timeout" ] || exit 1
    shift 5
    case $1 in
      systemctl) shift; systemctl "$@" ;;
      ps) [ ! -e no-answer ] || exit 1; echo "Ss"; if [ "$(cat service)" = yes ]; then echo "Ssl"; fi ;;
    esac ;;
esac
"""


class Server:
    def __init__(self, root):
        self.root = root
        (root / "bin").mkdir()
        (root / "bin/incus").write_text(f"#!/bin/bash\n{FAKE}")
        (root / "bin/incus").chmod(0o755)
        self.set(container="RUNNING", service="yes", result="success", marked="", unit="postgresql@18-main.service")
        self.set(**{"service-stop": "clean"})

    def set(self, **files):
        for name, text in files.items():
            (self.root / name).write_text(text + "\n")

    def get(self, name):
        path = self.root / name
        return path.read_text().strip() if path.exists() else None

    def restart(self, cut=None, limit=1):
        env = {"PATH": f"{self.root}/bin:/usr/bin:/bin", "SERVER": str(self.root), "RESTART_LOCKS": str(self.root)}
        if cut:
            (self.root / "count").unlink(missing_ok=True)
            (self.root / "cut").write_text(CUT_OFF)
            env |= {"BASH_ENV": str(self.root / "cut"), "CUT": str(cut), "COUNT": str(self.root / "count"),
                    "SCRIPT": str(SCRIPT)}
        return subprocess.run(
            [SCRIPT, "db", "postgresql@*.service", "postgres", str(limit), "5"], env=env, text=True, check=False,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
        )


# Run by bash before the script: kill it just before its command number $CUT.
CUT_OFF = """
[ "$0" = "$SCRIPT" ] || return 0
set -T
trap 'printf . >>"$COUNT"; read -r so_far <"$COUNT" || [ "${#so_far}" -ne "$CUT" ] || kill -KILL 0' DEBUG
"""


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path)


def is_done(server):
    return (server.get("container"), server.get("service"), server.get("marked")) == ("RUNNING", "yes", None)


def test_the_service_stops_before_the_container(server):
    result = server.restart()
    assert result.returncode == 0, result.stdout
    assert server.get("stopped") == "service at the stop: no"
    assert server.get("forced") is None
    assert is_done(server)


def test_a_container_that_is_not_marked_is_left_alone(server):
    (server.root / "marked").unlink()
    result = server.restart()
    assert result.returncode == 0, result.stdout
    assert server.get("stopped") is None


def test_a_shutdown_that_hangs_is_forced_with_the_service_stopped(server):
    server.set(hangs="")
    result = server.restart()
    assert result.returncode == 0, result.stdout
    assert server.get("forced") == "forced with service: no"
    assert "forced" in result.stdout
    assert is_done(server)


def test_a_stop_that_fails_before_its_time_is_not_forced(server):
    server.set(refused="")
    result = server.restart()
    assert result.returncode == 1
    assert server.get("forced") is None
    assert server.get("container") == "RUNNING"
    assert server.get("service") == "yes"


@pytest.mark.parametrize("how", ["unclean", "never"])
def test_a_service_that_does_not_stop_cleanly_keeps_its_container(server, how):
    server.set(hangs="", **{"service-stop": how})
    result = server.restart()
    assert result.returncode == 1
    assert "postgresql@18-main.service" in result.stdout
    assert "is running" in result.stdout
    assert server.get("stopped") is None
    assert server.get("forced") is None
    assert server.get("service") == "yes"
    # The next run tries again.
    assert server.get("marked") is not None


def test_it_says_so_when_the_service_does_not_start_again(server):
    server.set(**{"service-stop": "unclean", "broken-start": ""})
    result = server.restart()
    assert result.returncode == 1
    assert "is NOT running" in result.stdout
    assert server.get("container") == "RUNNING"


@pytest.mark.parametrize("state", [{"dead": ""}, {"no-answer": ""}, {"dead": "", "no-answer": ""}], ids=" ".join)
def test_not_knowing_whether_the_service_stopped_is_not_forced(server, state):
    server.set(hangs="", **state)
    result = server.restart()
    assert result.returncode == 1
    assert server.get("stopped") is None
    assert server.get("forced") is None


@pytest.mark.parametrize("state", [{}, {"no-answer": ""}], ids=["runs", "may-run"])
def test_a_service_whose_unit_is_unknown_is_not_stopped(server, state):
    """Nothing could start it again."""
    server.set(**{"no-units": ""}, **state)
    result = server.restart()
    assert result.returncode == 1
    assert "systemctl stop" not in server.get("calls")
    assert server.get("service") == "yes"
    assert server.get("stopped") is None
    assert "is still up" in result.stdout
    assert server.get("marked") is not None


@pytest.mark.parametrize("trouble", [{"lost": ""}, {"hangs": "", "no-force": ""}], ids=["lost", "no-force"])
def test_a_container_that_does_not_stop_gets_its_service_back(server, trouble):
    server.set(**trouble)
    result = server.restart()
    assert server.get("container") == "RUNNING"
    assert result.returncode == 1
    assert "systemctl start postgresql@18-main.service" in server.get("calls")
    # The next run tries again.
    assert server.get("marked") is not None


def test_nothing_is_stopped_while_incus_does_not_answer(server):
    server.set(unreachable="")
    result = server.restart()
    assert result.returncode == 1
    assert server.get("service") == "yes"
    assert server.get("marked") is not None


def test_a_service_that_had_failed_does_not_block_the_restart(server):
    """More memory may be just what it needs."""
    server.set(service="no", result="oom-kill")
    result = server.restart()
    assert result.returncode == 0, result.stdout
    assert is_done(server)


def test_a_container_left_half_shut_down_is_finished(server):
    server.set(service="no", hangs="", dead="")
    result = server.restart()
    assert result.returncode == 0, result.stdout
    assert is_done(server)


@pytest.mark.parametrize("hangs", [False, True])
def test_a_run_that_was_cut_off_anywhere_is_finished_by_the_next(tmp_path, hangs):
    def cut_off(cut):
        """Whether the script has a command number `cut`. If so, it ended there, and the next run is checked."""
        root = tmp_path / str(cut)
        root.mkdir()
        server = Server(root)
        if hangs:
            server.set(hangs="")
        if server.restart(cut=cut, limit=0).returncode == 0:
            return False
        result = server.restart(limit=0)
        assert result.returncode == 0, f"cut off before command {cut}: {result.stdout}"
        assert is_done(server), f"cut off before command {cut}"
        assert server.get("stopped"), f"cut off before command {cut}"
        return True

    cut = 1
    with ThreadPoolExecutor(4) as pool:
        while all(pool.map(cut_off, range(cut, cut + 8))):
            cut += 8
    assert cut > 15


# --- When the roles restart their container: their own tasks in a dry run, which lists what a real run would do

LIMITS = {"limits.processes": "1000"}
ROLES = {
    "garage": ("container.yml", "10.77.0.10", LIMITS | {"limits.memory": "256MiB", "limits.cpu.allowance": "50%"},
               {"type": "disk", "pool": "default", "source": "garage-data", "path": "/var/lib/garage"}),
    "db": ("instance.yml", "10.77.0.20", LIMITS | {"limits.memory": "512MiB", "limits.cpu.allowance": "100%"}, {}),
}


@pytest.fixture
def would_run(tmp_path):
    """The tasks that a run would run for a container that has this status and config."""
    def would_run(instance, status="Running", address=None, **config):
        tasks, right_address, limits, volume = ROLES[instance]
        role = "database" if instance == "db" else instance
        config = {"boot.autostart": "true", "security.nesting": "true"} | limits | config
        devices = {"eth0": {"ipv4.address": address or right_address}, "data": volume, "pgdata": {}}
        (tmp_path / "bin").mkdir()
        (tmp_path / "instance.json").write_text(json.dumps({"status": status, "config": config, "devices": devices}))
        (tmp_path / "bin/incus").write_text(f"#!/bin/sh\ncat {tmp_path}/instance.json\n")
        (tmp_path / "bin/incus").chmod(0o755)
        (tmp_path / "play.yml").write_text(yaml.safe_dump([{
            "hosts": "localhost", "gather_facts": False,
            "vars_files": [str(REPO / path) for path in (
                f"roles/{role}/defaults/main.yml", "roles/incus/defaults/main.yml", "inventory/group_vars/all/vars.yml")],
            "tasks": [{"ansible.builtin.import_tasks": str(REPO / "roles" / role / "tasks" / tasks)}],
        }]))
        (tmp_path / "ansible.cfg").write_text("")
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANSIBLE_")} | {
            "ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg"), "ANSIBLE_ROLES_PATH": str(REPO / "roles"),
            "ANSIBLE_CALLBACK_PLUGINS": str(REPO / "callback_plugins"), "PATH": f"{tmp_path}/bin:{os.environ['PATH']}"}
        run = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", "-c", "local", "--check",
             "-e", f"ansible_python_interpreter={sys.executable}", "play.yml"],
            cwd=tmp_path, env=env, text=True, check=False, capture_output=True)
        assert run.returncode == 0, run.stdout + run.stderr
        _, _, after = run.stdout.partition("DRY RUN: ")
        return [line.split(": ", 1)[1].removeprefix("incus : ") for line in after.strip().splitlines()[1:]]

    return would_run


@pytest.mark.parametrize("instance", ROLES)
def test_a_role_restarts_its_container_only_when_needed(would_run, instance):
    assert would_run(instance) == []


@pytest.mark.parametrize("instance", ROLES)
def test_a_role_sets_new_limits_without_a_restart(would_run, instance):
    limits = {"limits.memory": "100MiB", "limits.processes": "100", "limits.cpu.allowance": "10%"}
    changes = would_run(instance, **limits)
    assert len(changes) == 3
    assert all(any(limit in change for change in changes) for limit in limits)


@pytest.mark.parametrize("instance", ROLES)
def test_a_role_restarts_its_container_for_a_setting_that_incus_doesnt_apply_live(would_run, instance):
    changes = would_run(instance, **{"security.nesting": "false"})
    assert len(changes) == 2
    assert "security.nesting" in changes[0]
    assert changes[1] == f"Restart {instance} for its new settings"


@pytest.mark.parametrize("instance", ROLES)
def test_a_role_restarts_its_container_for_a_new_address(would_run, instance):
    changes = would_run(instance, address="10.77.0.99")
    assert len(changes) == 2
    assert changes[1] == f"Restart {instance} for its new settings"


@pytest.mark.parametrize("status", ["Running", "Stopped"])
@pytest.mark.parametrize("instance", ROLES)
def test_a_role_finishes_a_pending_restart(would_run, instance, status):
    assert would_run(instance, status, **{MARK: "true"}) == [f"Restart {instance} for its new settings"]


@pytest.mark.parametrize("instance", ROLES)
def test_a_role_starts_its_container_if_it_is_stopped(would_run, instance):
    assert would_run(instance, "Stopped") in (["Start the garage container"], ["Start db"])
