"""Everything a load test creates, so that it can be removed however the test ends.

Each thing is written down before it is created. It carries a mark with the test's ID,
and only something with that mark is ever removed.
"""

import json
import os
import subprocess
import time

import state
from s3 import S3

MARK = "user.loadtest"
# How long the clean-up keeps trying, in seconds: Postgres may be restarting.
PATIENCE = float(os.environ.get("LOADTEST_PATIENCE", "300"))


class NotRemovedError(Exception):
    pass


def ask(*command, stdin=""):
    try:
        done = subprocess.run(command, input=stdin, capture_output=True, text=True, check=False, timeout=120)
    except subprocess.TimeoutExpired as error:
        raise NotRemovedError(f"{command[0]} {command[1]} takes more than {error.timeout:.0f} s") from error
    if done.returncode:
        raise NotRemovedError(done.stderr.strip()[-500:] or f"{' '.join(command)} failed")
    return done.stdout


# --- One class for each kind of thing. mark(name) returns the ID of the test that created it, "" if it was
# something else, or None if it isn't there. remove(name) removes it, whatever still uses it. Both also get the details
# that were given to create().

class Container:
    @staticmethod
    def mark(name):
        # Incus goes on creating a container when its client is gone.
        for operation in json.loads(ask("incus", "operation", "list", "--format=json")) or []:
            if operation["description"].startswith("Creating") and name in json.dumps(operation["resources"]):
                raise NotRemovedError("Incus is still creating it")
        found = [i for i in json.loads(ask("incus", "list", "--format=json")) if i["name"] == name]
        return found[0]["config"].get(MARK, "") if found else None

    @staticmethod
    def remove(name):
        ask("incus", "delete", "--force", name)


def psql(name, statements):
    """Run SQL as the superuser in the db container. `name` tells our own connections apart."""
    return ask("incus", "exec", "db", "--", "runuser", "-u", "postgres", "--", "env", f"PGAPPNAME={name}",
               "psql", "-XAtq", "-F", " ", "-v", "ON_ERROR_STOP=1", stdin=statements)


class Login:
    """A role in Postgres. Its mark is its comment."""

    @staticmethod
    def mark(name):
        found = psql(name, f"select 'found', shobj_description(oid, 'pg_authid') from pg_roles where rolname = '{name}'").split()
        return " ".join(found[1:]) if found else None

    @staticmethod
    def remove(name):
        psql(name, f'drop role "{name}"')


class Database:
    """A database, whose mark is its owner: a login that the same test created, with the same name."""

    @staticmethod
    def mark(name):
        # One that is still being created can't be seen yet.
        psql(f"{name}-clean-up", f"select pg_terminate_backend(pid, 10000) from pg_stat_activity where application_name = '{name}'")
        found = psql(name, f"select 'found', pg_get_userbyid(datdba) from pg_database where datname = '{name}'").split()
        return (Login.mark(name) if found[1:] == [name] else "") if found else None

    @staticmethod
    def remove(name):
        psql(name, f'drop database "{name}" with (force)')


class HostFile:
    """A file for the disk test in our own directory. The ID is part of its name."""

    @staticmethod
    def mark(name):
        return name.removeprefix("disk-") if (state.STATE / name).exists() else None

    @staticmethod
    def remove(name):
        (state.STATE / name).unlink()


def garage(endpoint, missing=None, **payload):
    """Garage's answer from its admin API, or None if it answers with the error `missing`."""
    try:
        return json.loads(ask("incus", "exec", "garage", "--", "garage", "json-api", endpoint, "-", stdin=json.dumps(payload)))
    except NotRemovedError as error:
        if missing and missing in str(error):
            return None
        raise


class Key:
    """A key for Garage. Its name in this list is its ID, and its mark is its name in Garage: loadtest-<ID of the test>."""

    @staticmethod
    def info(key_id, **options):
        return garage("GetKeyInfo", missing="NoSuchAccessKey", id=key_id, **options)

    @staticmethod
    def mark(name):
        found = Key.info(name)
        return test_of(found["name"]) if found else None

    @staticmethod
    def remove(name):
        # Without its key, nothing would show whose the bucket is.
        if Key.info(name)["buckets"]:
            raise NotRemovedError("its bucket is still there")
        garage("DeleteKey", id=name)


class Bucket:
    """A bucket in Garage. Its mark is its key, which gets access when the bucket is created."""

    @staticmethod
    def mark(name, **_):
        found = garage("GetBucketInfo", missing="NoSuchBucket", globalAlias=name)
        return max([test_of(key["name"]) for key in found["keys"]], default="") if found else None

    @staticmethod
    def remove(name, endpoint, region, key):
        # Garage only deletes an empty bucket.
        bucket = S3(endpoint, region, name, key, Key.info(key, showSecretKey=True)["secretAccessKey"])
        try:
            while names := bucket.names():
                bucket.delete(names)
        except OSError as error:
            raise NotRemovedError(f"its objects can't be deleted: {error}") from error
        garage("DeleteBucket", id=garage("GetBucketInfo", globalAlias=name)["id"])


def test_of(name):
    """The ID of the test that something with this name belongs to, or ""."""
    return name.removeprefix("loadtest-") if name.startswith("loadtest-") else ""


KINDS = {
    "container": Container, "db_login": Login, "database": Database, "host_file": HostFile, "garage_key": Key, "bucket": Bucket,
}


# --- The list

def create(kind, name, test, make, **details):
    """Write it down and create it with make(), unless something with that name is already there."""
    if KINDS[kind].mark(name, **details) is not None:
        raise RuntimeError(f"There already is a {kind} {name}")
    with state.CREATED.open("a") as file:
        file.write(json.dumps([kind, name, test, details]) + "\n")
        file.flush()
        os.fsync(file.fileno())
    make()


def _remove(kind, name, test, details):
    until = time.monotonic() + PATIENCE
    while True:
        try:
            mark = KINDS[kind].mark(name, **details)
            if mark == test:
                KINDS[kind].remove(name, **details)
                print(f"Removed the {kind} {name}")
            elif mark is not None:
                print(f"Left the {kind} {name} alone: this test didn't create it")
            return
        except NotRemovedError:
            if time.monotonic() > until:
                raise
            time.sleep(PATIENCE / 100)


def _lines():
    return state.CREATED.read_text().splitlines() if state.CREATED.exists() else []


def _keep(lines):
    state.replace(state.CREATED, "".join(f"{line}\n" for line in lines))


def remove(kind, name):
    """Remove one thing on the list, while the test goes on."""
    lines = _lines()
    [line] = [line for line in lines if json.loads(line)[:2] == [kind, name]]
    _remove(*json.loads(line))
    _keep(other for other in lines if other != line)


def remove_all():
    """Remove everything on the list: first the containers, which use the rest, then the newest first. What could not be removed stays on it, and is returned with why."""
    lines = _lines()
    left = {}
    kept = set()
    newest_first = lines[::-1]
    for line in sorted(newest_first, key=lambda line: json.loads(line)[0] != "container"):
        kind, name, test, details = json.loads(line)
        try:
            _remove(kind, name, test, details)
        except NotRemovedError as error:
            left[f"{kind} {name}"] = str(error)
            kept.add(line)
    if lines:
        _keep(line for line in lines if line in kept)
    return left
