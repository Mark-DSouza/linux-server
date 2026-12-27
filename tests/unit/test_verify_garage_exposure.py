"""The verify check "garage: nothing is exposed on the host", run with fake `ufw` and `ss` commands."""

import json
import os
import subprocess
import sys

import pytest
import yaml
from render import REPO, walk

NAME = "garage: nothing is exposed on the host"

UFW = """Status: active

To                         Action      From
--                         ------      ----
22/tcp                     ALLOW       192.168.0.0/24             # base: SSH from LAN
13900/tcp                  ALLOW       Anywhere
39000/tcp                  ALLOW       Anywhere"""
LISTENER = "LISTEN 0      1024         0.0.0.0:3900      0.0.0.0:*"

# case: (ufw's output, its exit status, ss's output, its exit status), and whether the check passes
CASES = {
    "nothing found": ((UFW, 0, "", 0), True),
    "ufw is off": (("Status: inactive", 0, "", 0), True),
    "ufw rule": ((UFW + "\n3900/tcp                   ALLOW       Anywhere", 0, "", 0), False),
    "ufw rule on an interface": ((UFW + "\n3900/tcp on wlp2s0         ALLOW       Anywhere", 0, "", 0), False),
    "ufw rule for any protocol": ((UFW + "\n3900 (v6)                  ALLOW       Anywhere (v6)", 0, "", 0), False),
    "listener": ((UFW, 0, LISTENER, 0), False),
    "ufw rule and listener": ((UFW + "\n3900/tcp                   ALLOW       Anywhere", 0, LISTENER, 0), False),
    "ufw fails": (("", 1, "", 0), False),
    "ss fails": ((UFW, 0, "", 1), False),
    "both fail": (("", 1, "", 1), False),
}


@pytest.fixture(scope="module")
def passed(tmp_path_factory):
    """Whether the check passes, by case. One playbook runs them all, as this user on this machine."""
    root = tmp_path_factory.mktemp("exposure")
    plays = yaml.safe_load((REPO / "verify.yml").read_text())
    [task] = [t for play in plays for t in walk(play.get("tasks")) if t.get("name", "").startswith(NAME)]

    cases = []
    for number, ((ufw, ufw_status, ss, ss_status), _) in enumerate(CASES.values()):
        fakes = root / str(number)
        fakes.mkdir()
        for command, args, output, status in (
            ("ufw", "status", ufw, ufw_status),
            ("ss", "-Hltn sport = :3900", ss, ss_status),
        ):
            (fakes / f"{command}.out").write_text(output + "\n" if output else "")
            (fakes / command).write_text(
                f'#!/bin/sh\n[ "$*" = "{args}" ] || exit 64\ncat "$0.out"\nexit {status}\n')
            (fakes / command).chmod(0o755)
        cases.append({
            "hosts": "localhost",
            "gather_facts": False,
            "ignore_errors": True,
            "vars_files": [str(REPO / "inventory/group_vars/all/vars.yml")],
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
    # A fake called in an unexpected way exits with 64.
    assert not [r for r in results if r.get("rc") == 64], results
    return {case: not result.get("failed", False) for case, result in zip(CASES, results, strict=True)}


@pytest.mark.parametrize("case", CASES)
def test_check(passed, case):
    assert passed[case] is CASES[case][1]
