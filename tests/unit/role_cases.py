"""Run a role for many cases in one playbook, because starting a playbook per case is slow.

Each case is a host of its own (this machine every time), with its own directory for
fake commands and its own settings. So a case that fails doesn't stop the others, and
has its own result.
"""

import json
import os
import subprocess
import sys
from typing import NamedTuple

import yaml
from render import REPO


# Python runs this first in each module. Ansible sends a module with its libraries as a zip
# file, and Python compiles those anew every time, which takes half of a module's time. This
# keeps the compiled code for the next one. Without it the tests are only slower.
COMPILE_ONCE = """
import hashlib, marshal, os, zipimport

def compile_once(path, source, compile_source=zipimport._compile_source):
    kept = os.path.join(os.path.dirname(__file__), hashlib.sha256(source).hexdigest())
    try:
        with open(kept, "rb") as file:
            return marshal.load(file)
    except FileNotFoundError:
        code = compile_source(path, source)
        with open(f"{kept}.{os.getpid()}", "wb") as file:
            marshal.dump(code, file)
        os.replace(file.name, kept)
        return code

zipimport._compile_source = compile_once
"""


class Case(NamedTuple):
    directory: object  # its bin/ comes first on the PATH
    settings: dict  # to change


class Result(NamedTuple):
    error: str | None  # the message of the task that failed
    changed: bool


def output(root, role, cases, *arguments, before=(), again=(), **env):
    """Run a role (import_role's arguments) for each of {name: Case}, and then once more for the names in `again`.

    Tasks in `before` run ahead of the role. Commands see which run it is, first or again, in $RUN.
    """
    compiled = root / "compiled"
    compiled.mkdir()
    (compiled / "sitecustomize.py").write_text(COMPILE_ONCE)
    hosts = {}
    for number, (name, case) in enumerate(cases.items()):
        settings = root / f"case-{number}.yml"
        settings.write_text(yaml.safe_dump(case.settings))
        hosts[name] = f"case-{number}", {"directory": str(case.directory), "settings": str(settings)}
    inventory = {"all": {
        "hosts": dict(hosts.values()),
        "children": {"again": {"hosts": {hosts[name][0]: {} for name in again}}},
    }}
    (root / "inventory.yml").write_text(yaml.safe_dump(inventory))
    (root / "play.yml").write_text(yaml.safe_dump([{
        "hosts": group,
        "gather_facts": False,
        "vars_files": [str(REPO / "inventory/group_vars/all/vars.yml")],
        "environment": {
            "PATH": f"{{{{ directory }}}}/bin:{os.environ['PATH']}", "PYTHONPATH": str(compiled), "RUN": run},
        "tasks": [
            # Not as variables of the host, because vars_files would win from those.
            {"ansible.builtin.include_vars": "{{ settings }}"},
            *before,
            {"ansible.builtin.import_role": role},
        ],
    } for group, run in [("all", "first"), ("again", "again")]]))
    # Ansible waits this long, in seconds, each time it looks whether a module is done.
    (root / "ansible.cfg").write_text("[defaults]\ninternal_poll_interval = 0.001\n")

    env = {k: v for k, v in os.environ.items() if not k.startswith("ANSIBLE_")} | {
        "ANSIBLE_CONFIG": str(root / "ansible.cfg"), "ANSIBLE_ROLES_PATH": str(REPO / "roles"),
        "ANSIBLE_PIPELINING": "true"} | env
    run = subprocess.run(
        ["ansible-playbook", "-i", "inventory.yml", "-c", "local", "-e", f"ansible_python_interpreter={sys.executable}",
         "play.yml", *arguments],
        cwd=root, env=env, text=True, check=False, capture_output=True)
    assert run.returncode in (0, 2), run.stdout + run.stderr
    return run.stdout


def results(root, role, cases, *arguments, **options):
    """The same, but returns {name: [the Result of each run]}."""
    printed = output(root, role, cases, *arguments, **options, ANSIBLE_STDOUT_CALLBACK="ansible.posix.json")
    found = {f"case-{number}": [] for number in range(len(cases))}
    for play in json.loads(printed)["plays"]:
        tasks = {}
        for task in play["tasks"]:
            for host, result in task["hosts"].items():
                tasks.setdefault(host, []).append(result)
        for host, done in tasks.items():
            errors = [json.dumps(result.get("msg", result)) for result in done if result.get("failed")]
            found[host].append(Result(errors[0] if errors else None, any(result.get("changed") for result in done)))
    return dict(zip(cases, found.values(), strict=True))
