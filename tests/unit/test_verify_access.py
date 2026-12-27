"""The verify checks of SSH access that need no real login, run with fake `ssh` and `sshd` commands."""

import pytest
from verify_check import run_check

SSH = ("-o ConnectTimeout=30 -o StrictHostKeyChecking=accept-new -o BatchMode=yes "
       "-o PubkeyAuthentication=no -o PreferredAuthentications=password root@localhost true")


def test_root_is_refused_without_a_key(tmp_path):
    """All that ssh can show without a password: whether sshd accepts one is up to the checks of sshd's config."""
    assert run_check(tmp_path, "access: root is refused without a key", [
        ([("ssh", SSH, output, status)], {}) for output, status in (
            ("root@localhost: Permission denied (publickey,password).", 255),
            ("", 0),
            ("ssh: connect to host localhost port 22: Connection timed out", 255),
        )
    ]) == [True, False, False]
