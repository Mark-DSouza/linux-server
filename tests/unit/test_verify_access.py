"""The verify checks of SSH access that need no real login, run with fake `ssh` and `sshd` commands."""

import pytest
from verify_check import answer, run_check

SSH = ("-o ConnectTimeout=30 -o StrictHostKeyChecking=accept-new -o BatchMode=yes "
       "-o PubkeyAuthentication=no -o PreferredAuthentications=password root@localhost true")


def test_root_is_refused_without_a_key(tmp_path):
    """All that ssh can show without a password: whether sshd accepts one is up to the checks of sshd's config."""
    assert run_check(tmp_path, "access: root is refused without a key", [
        ({"ssh": answer(SSH, output, status)}, {}) for output, status in (
            ("root@localhost: Permission denied (publickey,password).", 255),
            ("", 0),
            ("ssh: connect to host localhost port 22: Connection timed out", 255),
        )
    ]) == [True, False, False]


@pytest.mark.parametrize(("name", "user", "right", "wrong"), [
    ("access: sshd does not permit root password login", "root", "permitrootlogin prohibit-password", "permitrootlogin yes"),
    ("access: sshd offers password login to mark", "mark", "passwordauthentication yes", "passwordauthentication no"),
])
def test_sshd_is_asked_about_a_client_on_the_home_network(tmp_path, name, user, right, wrong):
    """A Match block for that network counts, whichever network it is."""
    def sshd(address, setting):
        return {"sshd": answer(f"-T -C user={user},host=lan-client,addr={address}", f"port 22\n{setting}")}

    assert run_check(tmp_path, name, [
        (sshd("192.168.0.0", right), {}),
        (sshd("192.168.0.0", wrong), {}),
        (sshd("10.1.2.128", right), {"lan_subnet": "10.1.2.128/25"}),
    ]) == [True, False, True]
