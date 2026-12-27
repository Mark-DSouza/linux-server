"""The check that no commit contains a key or token.

The bad examples are random and built here at run time, so they are never real
and this file doesn't trip the check itself.
"""

import secrets
import string

import pytest

CHECK = "checks/static/secrets"


def rand(alphabet, length):
    return "".join(secrets.choice(alphabet) for _ in range(length))


FAKES = {
    "tailscale auth key": lambda: "tskey-auth-" + rand(string.ascii_letters + string.digits, 17)
    + "-" + rand(string.ascii_letters + string.digits, 32),
    "github token": lambda: "ghp_" + rand(string.ascii_letters + string.digits, 36),
    "aws access key": lambda: "AKIA" + rand("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567", 16),
    "garage access key": lambda: "GK" + rand("0123456789abcdef", 24),
    "garage secret key": lambda: "garage_secret_key: " + rand("0123456789abcdef", 64),
    "private key": lambda: "-----BEGIN OPENSSH " + "PRIVATE KEY-----\n"
    + "\n".join(rand(string.ascii_letters + string.digits, 70) for _ in range(5))
    + "\n-----END OPENSSH PRIVATE KEY-----",
}


@pytest.mark.parametrize("kind", FAKES)
def test_a_committed_key_fails_without_being_printed(run, repo, kind):
    fake = FAKES[kind]()
    repo("notes.txt", f"{fake}\n")
    result = run(CHECK)
    assert result.returncode == 1, result.stdout
    assert "notes.txt" in result.stdout
    assert fake.split()[-1] not in result.stdout


def test_a_key_removed_by_a_later_commit_still_fails(run, repo):
    repo("notes.txt", FAKES["github token"]() + "\n")
    repo("notes.txt", "gone\n")
    assert run(CHECK).returncode == 1


def test_ordinary_files_pass(run, repo):
    repo("vars.yml", 'secret: "{{ vault_garage_wsl_secret_key }}"\n')
    result = run(CHECK)
    assert result.returncode == 0, result.stdout
