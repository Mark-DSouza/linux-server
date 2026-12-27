"""Render the roles' templates and firewall rules with Ansible, without running the roles.

It builds a throwaway copy of the project in which each role keeps its real
defaults, vars and templates, but its tasks are replaced: they only print
its templates and the rules it passes to ufw_rules. A last play prints the
rules that verify.yml expects. The plays, hosts and settings are the real
ones, except that the Vault secrets are made up. It all happens in the
control node's memory: no host is contacted, so there are no facts and no
results of earlier tasks.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
# Variables that a role's tasks set from what they find on the server.
FOUND_ON_SERVER = {"pgbackrest_pg_data": "/var/lib/postgresql/18/main"}

INCLUDE_ROLE = {f"{prefix}{verb}_role" for prefix in ("", "ansible.builtin.") for verb in ("import", "include")}


def templates():
    """Every template in every role, as <role>/<path in templates/>."""
    found = {p for p in REPO.glob("roles/*/templates/**/*") if p.is_file()} | set(REPO.glob("roles/**/*.j2"))
    names = set()
    for path in found:
        role, _, *rest = path.relative_to(REPO / "roles").parts
        in_templates = path.is_relative_to(REPO / "roles" / role / "templates")
        # A template elsewhere in a role keeps its full path, and isn't rendered.
        names.add(str(Path(role, *rest)) if in_templates else str(path.relative_to(REPO)))
    return sorted(names)


def source(template):
    if template.startswith("roles/"):
        return REPO / template
    role, _, path = template.partition("/")
    return REPO / "roles" / role / "templates" / path


def secret(name):
    """The made-up value of a Vault variable."""
    return f"throwaway-{name}"


def walk(tasks):
    """Every task in a task list, including those in blocks."""
    for task in tasks or []:
        yield task
        for section in ("block", "rescue", "always"):
            yield from walk(task.get(section))


def included_role(task):
    """The name of the role a task imports or includes, if any."""
    for module in INCLUDE_ROLE & task.keys():
        return task[module]["name"]
    return None


def rules_in_verify():
    """A play that prints the ufw rules verify.yml expects, from the settings of its own play."""
    [play] = [play for play in yaml.safe_load((REPO / "verify.yml").read_text()) if play["name"] == "Verify: firewall"]
    return {
        "hosts": play["hosts"],
        "gather_facts": False,
        "vars": play["vars"],
        "tasks": [{"name": "Rules in verify", "ansible.builtin.debug": {"msg": "{{ declared_ufw_rules }}"}}],
    }


def role_name(entry):
    return entry if isinstance(entry, str) else entry.get("role") or entry["name"]


class Renderer:
    def __init__(self, root):
        self.root = root
        self._build()
        self.results = self._run()

    def template(self, name):
        """The path of a rendered template."""
        result = self.results.get(f"Render {name}")
        assert result, f"{name} is not a template of a role"
        assert not result.get("failed"), f"{name} doesn't render: {result['msg']}"
        path = self.root / "rendered" / name.removesuffix(".j2")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(result["msg"])
        path.chmod(0o600)
        return path

    def ufw_rules(self, **settings):
        """The final ufw rules by owner, with some settings changed."""
        results = self._run(settings) if settings else self.results
        prefix = "Rules of "
        return {name.removeprefix(prefix): r.get("msg", []) for name, r in results.items() if name.startswith(prefix)}

    def ufw_rules_in_verify(self, **settings):
        """The rules that verify.yml takes for declared, with some settings changed."""
        return (self._run(settings) if settings else self.results)["Rules in verify"]["msg"]

    def _build(self):
        roles = sorted(p.name for p in (REPO / "roles").iterdir() if p.is_dir())

        shutil.copytree(REPO / "inventory", self.root / "inventory", ignore=shutil.ignore_patterns("vault.yml"))
        code = [p for d in ("roles", "inventory") for p in (REPO / d).rglob("*") if p.is_file() and p.name != "vault.yml"]
        names = {name for p in code for name in re.findall(r"\bvault_\w*[^\W_]\b", p.read_text())}
        self._write("inventory/group_vars/all/vault.yml", {name: secret(name) for name in names})

        # The settings look some paths and files up in the home directory.
        self._write("home/.ssh/id_ed25519.pub", "ssh-ed25519 throwaway")
        self._write("ansible.cfg", "")

        for role in roles:
            for part in (REPO / "roles" / role).iterdir():
                if part.name not in ("tasks", "handlers", "meta"):
                    (self.root / "roles" / role).mkdir(parents=True, exist_ok=True)
                    (self.root / "roles" / role / part.name).symlink_to(part)
            self._write(f"roles/{role}/tasks/main.yml", self._tasks(role))
        self._write("site.yml", [*self._plays(roles), rules_in_verify()])

    def _write(self, path, content):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else yaml.safe_dump(content, sort_keys=False))

    def _tasks(self, role):
        if role == "ufw_rules":
            return [{"name": "Rules of {{ ufw_rules_owner }}", "ansible.builtin.debug": {"msg": "{{ ufw_rules }}"}}]
        tasks = [
            {
                "name": f"Render {name}",
                "ansible.builtin.debug": {"msg": f"{{{{ lookup('ansible.builtin.template', '{source(name)}') }}}}"},
                # So that a broken template fails only its own test.
                "ignore_errors": True,
            }
            for name in templates() if name.startswith(f"{role}/")
        ]
        for path in sorted((REPO / "roles" / role / "tasks").rglob("*.yml")):
            tasks += [t for t in walk(yaml.safe_load(path.read_text())) if included_role(t) == "ufw_rules"]
        return tasks

    def _plays(self, roles):
        """The plays of site.yml, reduced to their settings and roles."""
        plays = []
        for play in yaml.safe_load((REPO / "site.yml").read_text()):
            used = [role_name(entry) for entry in play.get("roles", [])]
            used += [name for task in walk(play.get("tasks")) if (name := included_role(task))]
            plays.append({
                "hosts": play["hosts"],
                "gather_facts": False,
                "vars": play.get("vars", {}),
                "roles": list(dict.fromkeys(used)),
            })
        reached = {role for play in plays for role in play["roles"]} | {"ufw_rules"}
        plays[0]["roles"] += [role for role in roles if role not in reached]
        return plays

    def _run(self, settings=None):
        """The result of each task, by name. If two plays use a role, the last one counts."""
        # Local, because loading the real connection plugin of `db` needs the incus client.
        variables = {"ansible_connection": "local"} | FOUND_ON_SERVER | (settings or {})
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANSIBLE_")}
        env |= {
            "HOME": str(self.root / "home"),
            "ANSIBLE_CONFIG": str(self.root / "ansible.cfg"),
            "ANSIBLE_ROLES_PATH": str(self.root / "roles"),
            "ANSIBLE_STDOUT_CALLBACK": "ansible.posix.json",
        }
        run = subprocess.run(
            ["ansible-playbook", "-i", "inventory/hosts.yml", "site.yml", "-e", json.dumps(variables)],
            cwd=self.root, env=env, text=True, check=False, capture_output=True,
        )
        assert run.returncode == 0, run.stdout + run.stderr
        return {
            task["task"]["name"].rpartition(" : ")[2]: result
            for play in json.loads(run.stdout)["plays"] for task in play["tasks"]
            for result in task["hosts"].values()
        }
