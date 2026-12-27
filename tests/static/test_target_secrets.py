"""Commands of the test target that use or could print the throwaway secrets."""

import pytest
from conftest import CI

SECRETS = {
    "vault_garage_wsl_key_id": "GKwsl",
    "vault_garage_wsl_secret_key": "wsl-secret",
    "vault_garage_pgbackrest_key_id": "GKpgbackrest",
    "vault_garage_pgbackrest_secret_key": "pgbackrest-secret",
}


@pytest.fixture
def target(run, fake, tmp_path):
    """Run a script of tests/target with these secrets, and fakes for sudo and the AWS CLI."""

    def target(script, *args, sudo="", aws=""):
        state = tmp_path / "homeserver"
        state.mkdir()
        (state / "secrets").write_text("".join(f"{name} {value}\n" for name, value in SECRETS.items()))
        cli = tmp_path / ".local" / "bin" / "aws"
        cli.parent.mkdir(parents=True)
        cli.write_text(f"#!/bin/bash\n{aws}\n")
        cli.chmod(0o755)
        fake("id", "echo runner")
        env = fake("sudo", sudo)
        return run(f"target/{script}", *args, env=env | CI | {"HOME": str(tmp_path)})

    return target


def test_a_diagnosis_names_the_secrets_it_hides(target):
    result = target("diagnose", sudo="echo '(key GKwsl) GET /general'; echo pgbackrest-secret wsl-secret >&2")
    assert "(key <vault_garage_wsl_key_id>) GET /general" in result.stdout
    assert "<vault_garage_pgbackrest_secret_key> <vault_garage_wsl_secret_key>" in result.stdout
    for value in SECRETS.values():
        assert value not in result.stdout


SHOW_CALL = 'echo "$AWS_ACCESS_KEY_ID $AWS_SECRET_ACCESS_KEY $AWS_ENDPOINT_URL $*"'


@pytest.mark.parametrize(("key", "credentials"), [
    ("wsl", "GKwsl wsl-secret"),
    ("pgbackrest", "GKpgbackrest pgbackrest-secret"),
])
def test_s3_uses_the_named_key(target, key, credentials):
    result = target("s3", key, "s3", "ls", "s3://a bucket", aws=SHOW_CALL)
    assert result.returncode == 0, result.stdout
    assert result.stdout == f"{credentials} http://10.77.0.10:3900 s3 ls s3://a bucket\n"


def test_s3_refuses_a_key_that_does_not_exist(target):
    result = target("s3", "wls", "s3", "ls", aws=SHOW_CALL)
    assert result.returncode != 0
    assert "No Garage key named wls" in result.stdout


def test_a_failed_s3_command_fails_and_hides_the_key(target):
    result = target("s3", "wsl", "s3", "ls", aws="echo 'No such key: GKwsl' >&2; exit 254")
    assert result.returncode == 254
    assert result.stdout == "No such key: <vault_garage_wsl_key_id>\n"
