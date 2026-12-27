"""The verify check "access: sshd has loaded its current config", run with fake commands.

tests/integration/base tries the same check on a real sshd.
"""

import json
import os
import subprocess
import sys

import pytest
import yaml
from render import REPO, walk

NAME = "access: sshd has loaded its current config"

STARTED = "Sat 2026-12-26 10:00:00.500000 UTC"  # 1798279200.5
SSHD_CONFIG = "1798270000.000001"


def reload_at(time):
    return f"{time} homeserver sshd[812]: Received SIGHUP; restarting."


# case: what differs from the default below, and whether the check passes
DEFAULT = {"pid": "812", "started": STARTED, "changed": "1798270000.000002", "journal": "", "journal_status": 0,
           "stat_status": 0}
CASES = {
    "changed before the start": ({}, True),
    "changed after the start": ({"changed": "1798279200.500001"}, False),
    "changed at the same time as the start": ({"changed": "1798279200.500000"}, False),
    "reloaded after the change": (
        {"changed": "1798280000.000000", "journal": reload_at("1798280000.200000")}, True),
    "changed after the last of two reloads": (
        {"changed": "1798290000.000000",
         "journal": reload_at("1798280000.200000") + "\n" + reload_at("1798285000.200000")}, False),
    "changed between two reloads": (
        {"changed": "1798282000.000000",
         "journal": reload_at("1798280000.200000") + "\n" + reload_at("1798285000.200000")}, True),
    "reloaded, then started later": ({"journal": reload_at("1798270000.000001")}, True),
    "journal without the reload": ({"changed": "1798280000.000000", "journal": "-- No entries --"}, False),
    "journal can't be read, changed after the start": (
        {"changed": "1798280000.000000", "journal_status": 1}, False),
    "journal can't be read, changed before the start": ({"journal_status": 1}, True),
    "sshd isn't running": ({"pid": "0", "started": ""}, False),
    "no start time": ({"started": ""}, False),
    "the files can't be read": ({"stat_status": 1}, False),
}


@pytest.fixture(scope="module")
def passed(tmp_path_factory):
    """Whether the check passes, by case. One playbook runs them all, as this user on this machine."""
    root = tmp_path_factory.mktemp("sshd-reloaded")
    plays = yaml.safe_load((REPO / "verify.yml").read_text())
    [task] = [t for play in plays for t in walk(play.get("tasks")) if t.get("name", "").startswith(NAME)]

    cases = []
    for number, (differences, _) in enumerate(CASES.values()):
        case = DEFAULT | differences
        fakes = root / str(number)
        fakes.mkdir()
        for command, script in {
            "systemctl": f"""case "$*" in
                *MainPID*) echo "{case['pid']}" ;;
                *ExecMainStartTimestamp*) echo "{case['started']}" ;;
                *) exit 64 ;;
            esac""",
            # Only sshd's own process counts.
            "journalctl": f"""case " $* " in
                *" _PID=812 "*) printf '%s\\n' "{case['journal']}"; exit {case['journal_status']} ;;
                *) exit 64 ;;
            esac""",
            "stat": f"printf '%s\\n' {SSHD_CONFIG} {case['changed']} {SSHD_CONFIG}; exit {case['stat_status']}",
        }.items():
            (fakes / command).write_text(f"#!/bin/sh\n{script}\n")
            (fakes / command).chmod(0o755)
        cases.append({
            "hosts": "localhost",
            "gather_facts": False,
            "ignore_errors": True,
            "environment": {"PATH": f"{fakes}:{os.environ['PATH']}"},
            "tasks": [task],
        })
    (root / "check.yml").write_text(yaml.safe_dump(cases))
    (root / "ansible.cfg").write_text("")

    env = {k: v for k, v in os.environ.items() if not k.startswith("ANSIBLE_")}
    env |= {"ANSIBLE_CONFIG": str(root / "ansible.cfg"), "ANSIBLE_STDOUT_CALLBACK": "ansible.posix.json"}
    run = subprocess.run(
        ["ansible-playbook", "-i", "localhost,", "-c", "local", "-e", f"ansible_python_interpreter={sys.executable}",
         "check.yml"],
        cwd=root, env=env, text=True, check=False, capture_output=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    results = [play["tasks"][0]["hosts"]["localhost"] for play in json.loads(run.stdout)["plays"]]
    return {case: not result.get("failed", False) for case, result in zip(CASES, results, strict=True)}


@pytest.mark.parametrize("case", CASES)
def test_check(passed, case):
    assert passed[case] is CASES[case][1]
