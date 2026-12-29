"""roles/loadtest/files/load-services: the load from WSL on db and garage, with fake psql and aws commands."""

import json
import os
import subprocess

import pytest
from render import REPO

PROGRAM = REPO / "roles/loadtest/files/load-services"
DB = {"host": "10.77.0.20", "port": 5432, "database": "loadtest_1", "user": "loadtest_1", "password": "s3cret", "scale": 2, "seconds": 0}
BUCKET = {"endpoint": "http://10.77.0.10:3900", "region": "garage", "bucket": "loadtest-1", "key_id": "GK1", "secret": "s3cret", "bytes": 3_000_000}


@pytest.fixture
def load(tmp_path):
    """load(what, settings, psql, aws): run it with these scripts as commands."""
    def load(what, settings, psql="exit 9", aws="exit 9"):
        env = {**os.environ, "AWS_PROFILE": "mine", "PGHOST": "mine", "PSQL": str(tmp_path / "psql"), "AWS": str(tmp_path / "aws")}
        for name, script in (("psql", psql), ("aws", aws)):
            (tmp_path / name).write_text(f"#!/bin/bash\ncd {tmp_path}\necho \"$*\" >>calls\nenv >env\n{script}\n")
            (tmp_path / name).chmod(0o755)
        return subprocess.run([PROGRAM, what], input=json.dumps(settings), env=env, text=True, capture_output=True, check=False, timeout=60)

    return load


# As psql answers: each statement's rows, and then how long it took.
PSQL = r"""
kind=
while read -r line; do
  case $line in
    '\echo '*) kind=${line#'\echo '}; echo "$kind" ;;
    select*) echo "$line" >>reads; echo 0; echo "Time: 12.500 ms" ;;
    update*) echo "$line" >>writes; echo "Time: 1040.000 ms (00:01.040)" ;;
  esac
done"""


def test_reads_and_writes_in_db(load, tmp_path):
    done = load("db", DB, psql=PSQL)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"read": {"average": 12.5, "p95": 12.5}, "write": {"average": 1040, "p95": 1040}}
    reads = (tmp_path / "reads").read_text().splitlines()
    rows = {int(read.partition("aid = ")[2].rstrip(";")) for read in reads}
    assert len(rows) > 1
    assert 1 <= min(rows) <= max(rows) <= 200_000
    env = (tmp_path / "env").read_text()
    assert "PGPASSWORD=s3cret" in env
    assert "PGHOST=10.77.0.20\n" in env
    assert "s3cret" not in (tmp_path / "calls").read_text()


def test_an_upload_and_a_download(load, tmp_path):
    aws = r"""
case $* in
  "s3 cp - s3://loadtest-1/from-wsl "*) cat >object; sleep 0.5 ;;
  "s3 cp s3://loadtest-1/from-wsl - "*) cat object; sleep 0.5 ;;
  *) exit 9 ;;
esac"""
    for what in ("upload", "download"):
        done = load(what, BUCKET, aws=aws)
        assert done.returncode == 0, done.stderr
        # 24 Mbit in at least half a second.
        assert 5 < json.loads(done.stdout)["mbit"] <= 48
    assert (tmp_path / "object").stat().st_size == 3_000_000
    env = (tmp_path / "env").read_text()
    assert "AWS_SECRET_ACCESS_KEY=s3cret" in env
    assert "AWS_ENDPOINT_URL=http://10.77.0.10:3900" in env
    # The user's own settings and credentials aren't used.
    assert "AWS_PROFILE" not in env
    assert "AWS_CONFIG_FILE=/dev/null" in env
    assert "s3cret" not in (tmp_path / "calls").read_text()


def test_a_failure_is_no_result(load):
    for what, settings in (("db", DB), ("upload", BUCKET), ("download", BUCKET)):
        done = load(what, settings)
        assert (done.returncode != 0, done.stdout) == (True, "")
        assert "s3cret" not in done.stderr
