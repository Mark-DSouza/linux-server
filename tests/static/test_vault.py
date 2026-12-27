"""The check that Vault files are encrypted."""

import os
import subprocess

import pytest

VAULT = "inventory/group_vars/all/vault.yml"
CHECK = "checks/static/vault-encrypted"
PLAIN = "vault_example: not-a-real-secret\n"


@pytest.fixture(scope="module")
def encrypted(tmp_path_factory):
    """Text encrypted by the real ansible-vault, with a throwaway password."""
    password = tmp_path_factory.mktemp("vault") / "password"
    password.write_text("throwaway\n")
    return subprocess.run(
        ["ansible-vault", "encrypt"], env=os.environ | {"ANSIBLE_VAULT_PASSWORD_FILE": str(password)},
        input=PLAIN, text=True, capture_output=True, check=True, cwd=password.parent,
    ).stdout


def test_an_encrypted_vault_passes(run, repo, encrypted):
    repo(VAULT, encrypted)
    result = run(CHECK)
    assert result.returncode == 0, result.stdout


def test_a_plaintext_vault_fails_without_being_printed(run, repo):
    repo(VAULT, PLAIN)
    result = run(CHECK)
    assert result.returncode == 1
    assert VAULT in result.stdout
    assert "not-a-real-secret" not in result.stdout


def test_plaintext_added_to_an_encrypted_vault_fails(run, repo, encrypted):
    repo(VAULT, encrypted + PLAIN)
    assert run(CHECK).returncode == 1


def test_a_plaintext_commit_fails_even_if_a_later_one_encrypts_it(run, repo, encrypted):
    repo(VAULT, PLAIN)
    repo(VAULT, encrypted)
    assert run(CHECK).returncode == 1


def test_an_uncommitted_plaintext_vault_fails(run, repo, encrypted, tmp_path):
    repo(VAULT, encrypted)
    (tmp_path / VAULT).write_text(PLAIN)
    assert run(CHECK).returncode == 1


def test_vault_files_elsewhere_are_checked_too(run, repo, encrypted):
    repo(VAULT, encrypted)
    repo("inventory/host_vars/db/vault.yml", PLAIN)
    assert run(CHECK).returncode == 1


def test_a_missing_vault_fails(run, repo):
    repo("README.md", "no vault here\n")
    assert run(CHECK).returncode == 1
