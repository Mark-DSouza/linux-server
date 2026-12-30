"""roles/host_reserve/files/homeserver-disk-priority.sh: which disk and which groups it changes.

The kernel's files are made up. tests/integration/host-reserve does it on a real disk, and what it does for the host was
measured on the laptop (issue #37).
"""

import os
import subprocess

import pytest
from render import REPO

SCRIPT = REPO / "roles/host_reserve/files/homeserver-disk-priority.sh"
GROUPS = ("init.scope", "system.slice", "user.slice", "lxc.payload.db")
LVM = "ubuntu--vg-ubuntu--lv lvm\nsda3 part\nsda disk"


@pytest.fixture
def server(tmp_path):
    for disk in ("sda", "sdb"):
        (tmp_path / f"sys/block/{disk}/queue").mkdir(parents=True)
        (tmp_path / f"sys/block/{disk}/queue/scheduler").write_text("mq-deadline\n")
    for group in GROUPS:
        (tmp_path / "sys/fs/cgroup" / group).mkdir(parents=True)
    (tmp_path / "bin").mkdir()
    (tmp_path / "disks").write_text(LVM)

    def run():
        fakes = {
            "findmnt": "echo /dev/mapper/ubuntu--vg-ubuntu--lv",
            "lsblk": f'[ "${{!#}}" = /dev/mapper/ubuntu--vg-ubuntu--lv ] && cat "{tmp_path}/disks"',
            # The files for the weights come with the module.
            "modprobe": f'[ "$1" = bfq ] && [ ! -e "{tmp_path}/no-module" ] || {{ echo "modprobe: FATAL: Module bfq not found" >&2; exit 1; }}\n'
                        f'for group in "{tmp_path}"/sys/fs/cgroup/*; do echo 100 >"$group/io.bfq.weight"; done',
        }
        for name, script in fakes.items():
            (tmp_path / "bin" / name).write_text(f"#!/bin/bash\n{script}\n")
            (tmp_path / "bin" / name).chmod(0o755)
        env = os.environ | {"DISK_PRIORITY_SYSFS": str(tmp_path / "sys"), "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"}
        return subprocess.run([SCRIPT], env=env, text=True, check=False, capture_output=True, timeout=30)

    run.root = tmp_path
    run.scheduler = lambda disk: (tmp_path / f"sys/block/{disk}/queue/scheduler").read_text().strip()
    return run


def test_the_hosts_groups_go_first_on_its_own_disk(server):
    result = server()
    assert result.returncode == 0, result.stderr
    assert (server.scheduler("sda"), server.scheduler("sdb")) == ("bfq", "mq-deadline")
    weights = {group: (server.root / "sys/fs/cgroup" / group / "io.bfq.weight").read_text().strip() for group in GROUPS}
    assert weights == {"init.scope": "1000", "system.slice": "1000", "user.slice": "1000", "lxc.payload.db": "100"}


@pytest.mark.parametrize("problem", ["no module", "no disk"])
def test_it_fails_and_leaves_the_scheduler_alone(server, problem):
    if problem == "no module":
        (server.root / "no-module").touch()
    else:
        (server.root / "disks").write_text("root lvm")
    assert server().returncode != 0
    assert server.scheduler("sda") == "mq-deadline"
