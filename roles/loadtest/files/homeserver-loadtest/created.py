"""Everything a load test creates, so that it can be removed however the test ends.

Each thing is written down before it is created. It carries a mark with the test's ID,
and only something with that mark is ever removed.
"""

import json
import math
import os
import subprocess
import time

import state
from s3 import S3

MARK = "user.loadtest"
# How long a whole clean-up keeps trying, in seconds: Postgres may be restarting. systemd ends it later than this
# (TimeoutStopSec in `loadtest`), so that there is time to write the results.
PATIENCE = float(os.environ.get("LOADTEST_PATIENCE", "600"))
# When the attempt to remove something has to end.
_deadline = math.inf


class NotRemovedError(Exception):
    pass


class NoTimeError(NotRemovedError):
    pass


def _seconds(most):
    """How long something may take now, at most so many seconds."""
    left = min(most, _deadline - time.monotonic())
    if left <= 0:
        raise NoTimeError("there was no time left")
    return left


def ask(*command, stdin=""):
    try:
        done = subprocess.run(command, input=stdin, capture_output=True, text=True, check=False, timeout=_seconds(120))
    except subprocess.TimeoutExpired as error:
        raise NoTimeError(f"{command[0]} {command[1]} takes more than {error.timeout:.0f} s") from error
    if done.returncode:
        raise NotRemovedError(done.stderr.strip()[-500:] or f"{' '.join(command)} failed")
    return done.stdout


# --- One class for each kind of thing. mark(name) returns the ID of the test that created it, "" if it was
# something else, or None if it isn't there. remove(name) removes it, whatever still uses it. Both also get the details
# that were given to create(), such as the container that Postgres or Garage runs in.

class Container:
    @staticmethod
    def mark(name):
        # Incus goes on creating a container when its client is gone.
        for operation in json.loads(ask("incus", "operation", "list", "--format=json")) or []:
            # It lists one for a few seconds after its end too. Below 200 it is still busy.
            names = [path.split("?")[0].rsplit("/", 1)[-1] for path in (operation["resources"] or {}).get("instances") or []]
            if operation["description"].startswith("Creating") and operation["status_code"] < 200 and name in names:
                raise NotRemovedError("Incus is still creating it")
        found = [i for i in json.loads(ask("incus", "list", "--format=json")) if i["name"] == name]
        return found[0]["config"].get(MARK, "") if found else None

    @staticmethod
    def remove(name):
        ask("incus", "delete", "--force", name)


def psql(container, name, statements):
    """Run SQL as the superuser in Postgres's container. `name` tells our own connections apart."""
    return ask("incus", "exec", container, "--", "runuser", "-u", "postgres", "--", "env", f"PGAPPNAME={name}",
               "psql", "-XAtq", "-F", " ", "-v", "ON_ERROR_STOP=1", stdin=statements)


class Login:
    """A role in Postgres. Its mark is its comment."""

    @staticmethod
    def mark(name, container):
        found = psql(container, name, f"select 'found', shobj_description(oid, 'pg_authid') from pg_roles where rolname = '{name}'").split()
        return " ".join(found[1:]) if found else None

    @staticmethod
    def remove(name, container):
        psql(container, name, f'drop role "{name}"')


class Database:
    """A database, whose mark is its owner: a login that the same test created, with the same name."""

    @staticmethod
    def mark(name, container):
        # One that is still being created can't be seen yet.
        psql(container, f"{name}-clean-up", f"select pg_terminate_backend(pid, 10000) from pg_stat_activity where application_name = '{name}'")
        found = psql(container, name, f"select 'found', pg_get_userbyid(datdba) from pg_database where datname = '{name}'").split()
        return (Login.mark(name, container) if found[1:] == [name] else "") if found else None

    @staticmethod
    def remove(name, container):
        psql(container, name, f'drop database "{name}" with (force)')


class HostFile:
    """A file for the disk test in our own directory. The ID is part of its name."""

    @staticmethod
    def mark(name):
        return name.removeprefix("disk-") if (state.STATE / name).exists() else None

    @staticmethod
    def remove(name):
        (state.STATE / name).unlink()


def garage(container, endpoint, missing=None, **payload):
    """Garage's answer from its admin API, or None if it answers with the error `missing`."""
    try:
        return json.loads(ask("incus", "exec", container, "--", "garage", "json-api", endpoint, "-", stdin=json.dumps(payload)))
    except NotRemovedError as error:
        if missing and missing in str(error):
            return None
        raise


class Key:
    """A key for Garage. Its name in this list is its ID, and its mark is its name in Garage: loadtest-<ID of the test>."""

    @staticmethod
    def info(container, key_id, **options):
        return garage(container, "GetKeyInfo", missing="NoSuchAccessKey", id=key_id, **options)

    @staticmethod
    def mark(name, container):
        found = Key.info(container, name)
        return test_of(found["name"]) if found else None

    @staticmethod
    def remove(name, container):
        # Without its key, nothing would show whose the bucket is.
        if Key.info(container, name)["buckets"]:
            raise NotRemovedError("its bucket is still there")
        garage(container, "DeleteKey", id=name)


class Bucket:
    """A bucket in Garage. Its mark is its key, which gets access when the bucket is created."""

    @staticmethod
    def mark(name, container, **_):
        found = garage(container, "GetBucketInfo", missing="NoSuchBucket", globalAlias=name)
        return max([test_of(key["name"]) for key in found["keys"]], default="") if found else None

    @staticmethod
    def remove(name, container, endpoint, region, key):
        # Garage only deletes an empty bucket.
        bucket = S3(endpoint, region, name, key, Key.info(container, key, showSecretKey=True)["secretAccessKey"])
        try:
            while names := bucket.names():
                _seconds(1)
                bucket.delete(names)
        except OSError as error:
            raise NotRemovedError(f"its objects can't be deleted: {error}") from error
        garage(container, "DeleteBucket", id=garage(container, "GetBucketInfo", globalAlias=name)["id"])


def test_of(name):
    """The ID of the test that something with this name belongs to, or ""."""
    return name.removeprefix("loadtest-") if name.startswith("loadtest-") else ""


KINDS = {
    "container": Container, "db_login": Login, "database": Database, "host_file": HostFile, "garage_key": Key, "bucket": Bucket,
}


# --- The list

def create(kind, name, test, make, keep=False, **details):
    """Write it down and create it with make(), unless something with that name is already there.

    With `keep` it survives the end of the test, for whoever still has to look at it. `loadtest stop`, or the start
    of the next test, removes it.
    """
    if KINDS[kind].mark(name, **details) is not None:
        raise RuntimeError(f"There already is a {kind} {name}")
    with state.CREATED.open("a") as file:
        file.write(json.dumps([kind, name, test, details, keep]) + "\n")
        file.flush()
        os.fsync(file.fileno())
    make()


def _remove(line):
    kind, name, test, details, *_ = json.loads(line)
    mark = KINDS[kind].mark(name, **details)
    if mark == test:
        KINDS[kind].remove(name, **details)
        print(f"Removed the {kind} {name}")
    elif mark is not None:
        print(f"Left the {kind} {name} alone: this test didn't create it")


def _remove_each(lines):
    """Remove what these lines of the list say, in this order. What fails is tried again after the others, until the
    time is up. Returns the lines of what is left, each with why."""
    global _deadline
    left = dict.fromkeys(lines, "")
    end = time.monotonic() + PATIENCE
    try:
        while True:
            for number, line in enumerate(list(left)):
                # One that hangs only gets its share of the time, so that each of the others gets a turn.
                now = time.monotonic()
                _deadline = now + (end - now) / (len(left) - number)
                try:
                    _remove(line)
                    left[line] = None
                except NoTimeError as error:
                    # An earlier attempt may know more.
                    left[line] = left[line] or str(error)
                except NotRemovedError as error:
                    left[line] = str(error)
                except Exception as error:  # noqa: BLE001 - whatever it is, it mustn't stop the rest
                    left[line] = f"{type(error).__name__}: {error}"
            left = {line: why for line, why in left.items() if why is not None}
            if not left or time.monotonic() + PATIENCE / 200 >= end:
                return left
            time.sleep(PATIENCE / 200)
    finally:
        _deadline = math.inf


def _lines():
    text = state.CREATED.read_text() if state.CREATED.exists() else ""
    # Without its end, the last one was cut off while it was written: before anything was created.
    return text[:text.rfind("\n") + 1].splitlines()


def _keep(lines):
    state.replace(state.CREATED, "".join(f"{line}\n" for line in lines))


def _what(line):
    kind, name, *_ = json.loads(line)
    return f"{kind} {name}"


def listed():
    """Everything on the list, as remove_all names it."""
    return [_what(line) for line in _lines()]


def remove(kind, name):
    """Remove one thing on the list, while the test goes on."""
    lines = _lines()
    [line] = [line for line in lines if json.loads(line)[:2] == [kind, name]]
    if left := _remove_each([line]):
        raise NotRemovedError(left[line])
    _keep(other for other in lines if other != line)


def _is_kept(line):
    return any(json.loads(line)[4:])


def remove_all(keep=False):
    """Remove everything on the list: first the containers, which use the rest, then the newest first. What could not be removed stays on it, and is returned with why.

    So does, with `keep`, what was created to be kept, but that isn't returned.
    """
    lines = _lines()
    kept = [line for line in lines if keep and _is_kept(line)]
    newest_first = [line for line in reversed(lines) if line not in kept]
    left = _remove_each(sorted(newest_first, key=lambda line: json.loads(line)[0] != "container"))
    if state.CREATED.exists():
        _keep(line for line in lines if line in left or line in kept)
    return {_what(line): why for line, why in left.items()}
