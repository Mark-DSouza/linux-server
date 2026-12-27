"""Run one check of verify.yml with fake commands supplying the server's state."""

import json
import os
import shlex
import subprocess
import sys

import yaml
from render import REPO, walk


def answer(args, output, status=0):
    """A fake command that expects exactly these arguments. If it fails, its output is on stderr."""
    return (f"[ \"$*\" = {shlex.quote(args)} ] || misused\n"
            f"printf %s {shlex.quote(output + chr(10) if output else '')} {'>&2' if status else ''}\nexit {status}")


def run_check(root, name, cases):
    """Whether the check whose name starts with `name` passes, for each case.

    A case is the fake commands, as {command: shell script}, and the settings to
    change. A script calls `misused` for arguments it doesn't expect, which fails
    the test. One playbook runs them all in `root`, as this user on this machine.
    """
    plays = yaml.safe_load((REPO / "verify.yml").read_text())
    [(play_vars, task)] = [
        (play.get("vars", {}), t) for play in plays for t in walk(play.get("tasks")) if t.get("name", "").startswith(name)]

    plays = []
    for number, (commands, settings) in enumerate(cases):
        fakes = root / str(number)
        fakes.mkdir()
        for command, script in commands.items():
            (fakes / command).write_text(f'#!/bin/sh\nmisused() {{ touch "$0.misused"; exit 64; }}\n{script}\n')
            (fakes / command).chmod(0o755)
        (fakes / "settings.yml").write_text(yaml.safe_dump(settings))
        plays.append({
            "hosts": "localhost",
            "gather_facts": False,
            "ignore_errors": True,
            "vars": play_vars,
            "vars_files": [str(REPO / "inventory/group_vars/all/vars.yml"), str(fakes / "settings.yml")],
            "environment": {"PATH": f"{fakes}:{os.environ['PATH']}"},
            "tasks": [task],
        })
    (root / "check.yml").write_text(yaml.safe_dump(plays))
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
    assert not list(root.glob("*/*.misused")), results
    return [not result.get("failed", False) for result in results]
