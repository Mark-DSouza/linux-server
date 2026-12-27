"""Which handlers still run after something fails, and which must not.

The plays' settings, the last tasks of each play and the handlers' names, order
and conditions are the real ones. What a handler does is replaced by a command
that succeeds or fails as the test wants, and the roles' tasks by one that
notifies the handlers. tests/integration/base tries the base role for real.
"""

import json
import os
import subprocess
import sys

import pytest
import yaml
from render import REPO

# A task's settings that decide whether it runs and what its result means.
KEPT = {"name", "listen", "register", "when", "changed_when", "failed_when"}
# The handler that asks PostgreSQL what it doesn't use yet, and an answer.
ASK = "Ask which settings PostgreSQL doesn't use yet"
NEEDS_RESTART = "restart|10-homeserver.conf line 5: max_connections: setting could not be applied"

# Checks and what may only happen after them: play in site.yml, role, notified name, check, guarded handler.
GUARDS = {
    "sshd": (0, "base", "Reload sshd", "Check sshd configuration", "Reload ssh service"),
    "netplan": (0, "base", "Apply netplan", "Generate netplan config", "Reload networkd"),
    "postgres": (1, "database", "apply postgresql settings", "Check the PostgreSQL config", "Restart PostgreSQL"),
    "postgres's answer": (1, "database", "apply postgresql settings", ASK, "Restart PostgreSQL"),
}


@pytest.fixture
def handlers(tmp_path):
    """Run a play whose handlers were notified; returns the outcome of each handler that was reached."""

    def handlers(play, role, notify, *, failing=(), missing=(), flush=False, task_fails=False,
                 answer=NEEDS_RESTART):
        real = yaml.safe_load((REPO / "site.yml").read_text())[play]
        fakes = [
            {key: value for key, value in handler.items() if key in KEPT}
            | {"ansible.builtin.command": "/bin/false" if handler["name"] in failing
               else {"argv": ["echo", answer if handler["name"] == ASK else ""]}}
            for handler in yaml.safe_load((REPO / f"roles/{role}/handlers/main.yml").read_text())
            if handler["name"] not in missing
        ]
        tasks = [{"name": "Change settings", "ansible.builtin.command": "true", "notify": notify}]
        if flush:
            tasks.append({"name": "A role's own flush", "ansible.builtin.meta": "flush_handlers"})
        if task_fails:
            tasks.append({"name": "A later task", "ansible.builtin.command": "false"})
        tasks += [task for task in real.get("tasks", []) if "ansible.builtin.meta" in task]
        (tmp_path / "play.yml").write_text(yaml.safe_dump([{
            "hosts": "localhost",
            "gather_facts": False,
            "force_handlers": real.get("force_handlers", False),
            "tasks": tasks,
            "handlers": fakes,
        }], sort_keys=False))
        (tmp_path / "ansible.cfg").write_text("")

        env = {k: v for k, v in os.environ.items() if not k.startswith("ANSIBLE_")}
        env |= {"ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg"), "ANSIBLE_STDOUT_CALLBACK": "ansible.posix.json"}
        run = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", "-c", "local",
             "-e", f"ansible_python_interpreter={sys.executable}", "play.yml"],
            cwd=tmp_path, env=env, text=True, check=False, capture_output=True,
        )
        # The run itself must still end as failed.
        assert run.returncode == (2 if failing or task_fails or "invalid" in answer else 0), run.stdout + run.stderr
        names = {fake["name"] for fake in fakes}
        [results] = json.loads(run.stdout)["plays"]
        return {
            task["task"]["name"]: "failed" if result.get("failed") else "skipped" if result.get("skipped") else "ran"
            for task in results["tasks"] if task["task"]["name"] in names
            for result in task["hosts"].values()
        }

    return handlers


@pytest.mark.parametrize("guard", GUARDS)
def test_pending_handlers_run_after_a_task_fails(handlers, guard):
    play, role, notify, check, guarded = GUARDS[guard]
    outcome = handlers(play, role, [notify], task_fails=True)
    assert outcome[check] == outcome[guarded] == "ran"


@pytest.mark.parametrize(("guard", "when"), [
    ("sshd", {"flush": True}),
    ("netplan", {"flush": True}),
    ("postgres", {"flush": True}),
    ("postgres's answer", {"flush": True}),
    ("sshd", {"task_fails": True}),
    ("sshd", {}),
], ids=str)
def test_a_failed_check_stops_the_guarded_handler(handlers, guard, when):
    play, role, notify, check, guarded = GUARDS[guard]
    outcome = handlers(play, role, [notify], failing=[check], **when)
    assert outcome[check] == "failed"
    assert outcome.get(guarded, "not reached") in ("skipped", "not reached")


@pytest.mark.parametrize("guard", GUARDS)
def test_without_a_result_of_the_check_the_guarded_handler_does_not_run(handlers, guard):
    play, role, notify, check, guarded = GUARDS[guard]
    assert handlers(play, role, [notify], missing=[check])[guarded] == "skipped"


@pytest.mark.parametrize("flush", [True, False], ids=["in a role's own flush", "at the end of the play"])
@pytest.mark.parametrize("failing", ["Check sshd configuration", "Stop zram swap"])
def test_handlers_after_a_failed_one_still_run(handlers, failing, flush):
    outcome = handlers(0, "base", ["Reload sshd", "Restart zram swap", "Reload logind"], failing=[failing], flush=flush)
    assert outcome[failing] == "failed"
    assert outcome["Reload logind"] == "ran"


@pytest.mark.parametrize(("answer", "reload", "restart"), [
    ("", "ran", "skipped"),
    ("reload|10-homeserver.conf changed", "ran", "skipped"),
    (NEEDS_RESTART, "skipped", "ran"),
    (f"reload|10-homeserver.conf changed\n{NEEDS_RESTART}", "skipped", "ran"),
    (f"{NEEDS_RESTART}\ninvalid|pg_hba.conf line 9: invalid CIDR mask", "skipped", "skipped"),
], ids=["nothing", "a reload", "a restart", "both", "an invalid line"])
def test_postgres_is_restarted_only_when_a_setting_needs_it(handlers, answer, reload, restart):
    outcome = handlers(1, "database", ["apply postgresql settings"], answer=answer, flush=True)
    assert outcome["Reload PostgreSQL"] == reload
    assert outcome["Restart PostgreSQL"] == restart


def test_a_rejected_config_is_not_reloaded_either(handlers):
    outcome = handlers(1, "database", ["apply postgresql settings"], failing=["Check the PostgreSQL config"],
                       answer="reload|10-homeserver.conf changed", flush=True)
    assert outcome["Reload PostgreSQL"] == "skipped"
