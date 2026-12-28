"""What a dry run (site.yml --check --diff) says, and which tasks may really run in one."""

import os
import re
import subprocess
import sys

import pytest
import yaml
from render import REPO, walk

SECRET = "throwaway-secret"
WOULD_RUN = "a real run would also run these, which Ansible shows as skipped:"
NOTHING_ELSE = "a real run would run nothing else."


@pytest.fixture
def summary(tmp_path):
    """summary(tasks): the lines that callback_plugins/dry_run.py adds to the output of these tasks."""
    def summary(tasks, *arguments, handlers=()):
        (tmp_path / "play.yml").write_text(yaml.safe_dump(
            [{"hosts": "localhost", "gather_facts": False, "tasks": tasks, "handlers": list(handlers)}]))
        (tmp_path / "ansible.cfg").write_text("")
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANSIBLE_")}
        env |= {"ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg"), "ANSIBLE_CALLBACK_PLUGINS": str(REPO / "callback_plugins")}
        run = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", "-c", "local",
             "-e", f"ansible_python_interpreter={sys.executable}", "play.yml", *arguments],
            cwd=tmp_path, env=env, text=True, check=False, capture_output=True,
        )
        assert run.returncode == 0, run.stdout + run.stderr
        assert "callback" not in run.stderr, run.stderr
        assert SECRET not in run.stdout + run.stderr
        _, found, after = run.stdout.partition("DRY RUN: ")
        return after.strip().splitlines() if found else []

    return summary


def test_tasks_that_a_dry_run_leaves_out_are_listed(summary):
    assert summary([
        {"name": "A command", "ansible.builtin.command": "true", "changed_when": True},
        {"name": "A request", "ansible.builtin.uri": {"url": "http://127.0.0.1:1/", "method": "POST"}},
        {"name": "On the control node", "ansible.builtin.command": "true", "delegate_to": "localhost"},
        {"name": "Some of a list", "ansible.builtin.command": "echo {{ item }}", "loop": ["one", "two"],
         "when": "item == 'two'", "changed_when": True},
    ], "--check") == [
        WOULD_RUN,
        "  localhost: A command",
        "  localhost: A request",
        "  localhost -> localhost: On the control node",
        "  localhost: Some of a list (two)",
    ]


def test_tasks_that_a_real_run_skips_too_are_not_listed(summary):
    assert summary([
        {"name": "Not needed", "ansible.builtin.command": "true", "when": False},
        {"name": "Not needed, secret", "ansible.builtin.command": "true", "when": False, "no_log": True},
        {"name": "An empty list", "ansible.builtin.command": "true", "loop": []},
        {"name": "An empty secret list", "ansible.builtin.command": "true", "loop": [], "no_log": True},
        # It only waits for, or checks, what a real run did before it.
        {"name": "A check", "ansible.builtin.command": "true", "changed_when": False},
        {"name": "Really runs", "ansible.builtin.command": "true", "changed_when": False, "check_mode": False},
    ], "--check") == [NOTHING_ELSE]


def test_secrets_stay_hidden(summary):
    assert summary([
        {"name": "Log in", "ansible.builtin.command": f"echo {SECRET}", "no_log": True, "changed_when": True},
        {"name": "Import", "ansible.builtin.command": "echo {{ item }}", "loop": [SECRET, SECRET], "no_log": True,
         "changed_when": True},
    ], "--check") == [WOULD_RUN, "  localhost: Log in", "  localhost: Import", "  localhost: Import"]


def test_handlers_are_listed(summary):
    assert summary(
        [{"name": "Settings", "ansible.builtin.debug": {}, "changed_when": True, "notify": "Reload"}], "--check",
        handlers=[{"name": "Reload", "ansible.builtin.command": "true", "changed_when": True}],
    ) == [WOULD_RUN, "  localhost: Reload"]


def test_a_real_run_has_no_summary(summary):
    assert summary([{"name": "A command", "ansible.builtin.command": "true"}]) == []


# --- Which tasks run in a dry run

# What a task with `check_mode: false` may do: it runs for real in a dry run of the
# live server, from WSL. So it must not change anything there, in a container, in
# WSL or anywhere else. Look that up for a new command before adding it: `pgbackrest
# check`, for example, makes Postgres switch to a new WAL segment and archives it.
READS = {
    "ls -d /sys/bus/platform/drivers/ideapad_acpi/*/conservation_mode",
    "cat {{ base_conservation_switch.stdout_lines[0] }}",
    'test -e "/var/log/journal/$(cat /etc/machine-id)/system.journal"',
    # Asks `dpkg-query` and `apt-get --simulate`.
    ("purge-preview.sh {{ purge_packages | reject('in', purge_exceptions) | join(' ') | quote }} "
    "{{ purge_metapackages | join(' ') | quote }}"),
    "grep --quiet crashkernel= /boot/grub/grub.cfg",
    "ufw show added",
    # Asks `ss` and `ip`.
    "ssh_session_rules.py {{ ufw_rules_stale | to_json | quote }}",
    ("python3 -c import hashlib, sys, urllib.request with urllib.request.urlopen(sys.argv[1], timeout=60) as key: "
    "print(hashlib.sha256(key.read()).hexdigest()) {{ tailscale_apt_key_url }}"),
    "tailscale status --json",
    ("set -o pipefail; tailscale debug prefs | python3 -c 'import json,sys; "
    'print(json.dumps(json.load(sys.stdin).get("AdvertiseRoutes") or []))\''),
    "incus storage show {{ incus_pool_name }}",
    "incus profile get default limits.memory",
    "incus project get default limits.memory",
    "incus list --format=csv --columns=n,limits.memory",
    "incus query /1.0/projects/default/state",
    "incus storage volume show {{ garage_pool }} {{ garage_volume }}",
    "incus storage volume show {{ db_storage_pool }} {{ db_data_volume }}",
    "incus query /1.0/instances/{{ garage_instance }}",
    "incus query /1.0/instances/{{ db_instance }}",
    "{{ incus_client_bin }} --version",
    "{{ incus_client_bin }} remote list -f json",
    "{{ incus_client_bin }} query {{ incus_remote }}:/1.0",
    "{{ incus_client_bin }} remote get-default",
    "{{ db_client_bin }} --version",
    # Runs unused-settings.sql, one select.
    "psql -XAtq -v ON_ERROR_STOP=1",
    "psql -XAtc 'show data_directory'",
    "pgbackrest --stanza={{ pgbackrest_stanza }} --output=json info",
}
# Commands that change nothing worth reporting, and still don't run in a dry run.
LEFT_OUT = {
    # They change something: a unit, the WAL and the repository.
    "systemctl stop {{ ufw_rules_rollback_unit }}.timer {{ ufw_rules_rollback_unit }}.service",
    "pgbackrest --stanza={{ pgbackrest_stanza }} check",
    "systemctl reset-failed {{ restart_service }}",
    # They check or wait for what a real run did just before.
    ("ssh -o BatchMode=yes -o ConnectTimeout=30 -o ControlPath=none "
    "{{ ansible_user | default('root') }}@{{ ansible_host }} true"),
    "incus exec {{ garage_instance }} -- getent hosts garagehq.deuxfleurs.fr",
    ("incus exec {{ db_instance }} -- sh -c "
    "'systemctl is-system-running --wait >/dev/null; getent hosts archive.ubuntu.com'"),
    "sshd -t",
    ("/usr/lib/postgresql/{{ db_pg_version }}/bin/postgres -D {{ db_data_path }}/{{ db_pg_version }}/main -c "
    "config_file=/etc/postgresql/{{ db_pg_version }}/main/postgresql.conf -C config_file"),
    "pg_isready -q -h /var/run/postgresql -p {{ db_port }}",
    # It waits for the load test. loadtest.yml refuses a dry run.
    "{{ role_path }}/files/watch-run {{ ansible_user }}@{{ ansible_host }}",
    # In the handlers only: tasks/settings.yml asks the same, and that one runs.
    "psql -XAtq -v ON_ERROR_STOP=1",
}
COMMANDS = ("command", "shell", "script", "raw")


def role_tasks():
    """Every task and handler of every role, with its place."""
    for part in ("tasks", "handlers"):
        for path in sorted(REPO.glob(f"roles/*/{part}/**/*.yml")):
            for task in walk(yaml.safe_load(path.read_text())):
                yield f"{path.relative_to(REPO)}: {task.get('name')}", task


def module(task):
    """The task's module and arguments."""
    return next(((key.rpartition(".")[2], value) for key, value in task.items()
                 if re.fullmatch(r"(ansible\.builtin\.|\w+\.\w+\.)\w+", key)), (None, None))


def command(arguments):
    """A command task's command, on one line."""
    if isinstance(arguments, dict):
        arguments = arguments.get("cmd") or " ".join(map(str, arguments["argv"]))
    return " ".join(arguments.split())


def test_only_tasks_that_read_run_in_a_dry_run():
    runs = {}
    for place, task in role_tasks():
        # A block or an import would pass it on to tasks that this test doesn't judge.
        assert "check_mode" not in task or (task["check_mode"] is False and module(task)[0]), place
        if "check_mode" in task:
            name, arguments = module(task)
            if name == "uri":
                assert arguments.get("method", "GET") == "GET", f"{place} may change something"
                assert "dest" not in arguments, f"{place} writes a file"
            else:
                assert name in COMMANDS, f"{place}: Ansible knows itself what {name} would change"
                runs[command(arguments)] = place
    assert runs.keys() == READS


def test_a_command_that_reads_is_not_forgotten():
    """Skipped in a dry run, it would leave later tasks without its output."""
    left_out = {
        command(arguments) for place, task in role_tasks() for name, arguments in [module(task)]
        if name in COMMANDS and task.get("changed_when") is False and "check_mode" not in task
    }
    assert left_out == LEFT_OUT
