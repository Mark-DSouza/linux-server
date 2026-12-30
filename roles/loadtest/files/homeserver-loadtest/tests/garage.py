"""Uploads and downloads of small and large objects in a scratch bucket in the real `garage`, with wrk."""

import functools
import json
import os
import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from s3 import S3

MB = 1000**2
METHODS = {"upload": "PUT", "download": "GET"}


def admin(run, endpoint, **payload):
    """Change something through Garage's admin API."""
    # `finish`: for a request that has been sent it's too late.
    run.command("incus", "exec", run.settings["garage"]["container"], "--", "garage", "json-api", endpoint, "-",
                stdin=json.dumps(payload), finish=True)


@functools.cache
def scratch(run, suffix="", keep=False):
    """Create the scratch bucket, which all tests of a run share. For `suffix` and `keep` see db.login."""
    settings = run.settings["garage"]
    name = f"loadtest-{run.id}{suffix}"
    key, secret = f"GK{secrets.token_hex(12)}", secrets.token_hex(32)
    run.create("garage_key", key, lambda: admin(run, "ImportKey", accessKeyId=key, secretAccessKey=secret, name=f"loadtest-{run.id}"),
               keep, container=settings["container"])
    run.create("bucket", name, lambda: admin(
        run, "CreateBucket", globalAlias=name,
        localAlias={"accessKeyId": key, "alias": name, "allow": {"read": True, "write": True, "owner": True}}),
        keep, container=settings["container"], endpoint=settings["endpoint"], region=settings["region"], key=key)
    return S3(settings["endpoint"], settings["region"], name, key, secret)


@functools.cache
def prepare(run):
    """Fill the scratch bucket with objects.

    Returns load(objects, direction, connections, seconds), which puts load on it and returns what Run.ramp wants.
    `objects` is small or large, and `direction` upload or download.
    """
    settings = run.settings["garage"]
    bucket = scratch(run)
    container = run.load_container("wrk")
    run.inside(container, "cat >/root/garage.lua", stdin=Path(__file__).with_suffix(".lua").read_text())
    for objects in ("small", "large"):
        names = [f"{objects}/{number}" for number in range(settings[objects]["count"])]
        for direction, method in METHODS.items():
            requests = "".join(f"{bucket.signed(method, name)}\n" for name in names)
            run.inside(container, f"cat >/root/{objects}-{direction}", stdin=requests)

        # Something to download. Random, because Garage stores what is the same only once, and compresses.
        def fill(name, size=settings[objects]["kib"] * 1024):
            run.guard.check()
            bucket.request("PUT", name, os.urandom(size))

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(fill, names))

    def load(objects, direction, connections, seconds):
        size = settings[objects]["kib"] * 1024
        # One thread for large objects, because each keeps some of them in memory.
        output = run.inside(container, f"""
            wrk --threads={1 if objects == 'large' else min(connections, 2)} --connections={connections} --duration={seconds} \
              --timeout=60 --script=/root/garage.lua {settings['endpoint']} -- /root/{objects}-{direction} {direction} {size}""")
        done, microseconds, average, p95, failed = re.search(r"^result (\d+) (\d+) (\S+) (\S+) (\d+)$", output, re.MULTILINE).groups()
        if int(failed):
            raise RuntimeError(f"{failed} requests to garage failed")
        per_second = int(done) / int(microseconds) * MB
        return {
            "throughput": round(per_second * size / MB if objects == "large" else per_second, 1),
            "response_ms": {direction: {"average": round(int(average) / 1000, 2), "p95": round(int(p95) / 1000, 2)} if int(done) else None},
        }

    return load


def run(run):
    settings = run.settings["garage"]
    seconds = run.settings["step_seconds"]
    load = prepare(run)
    for objects in ("small", "large"):
        size = f"{settings['small']['kib']} KiB" if objects == "small" else f"{settings['large']['kib'] / 1024:g} MiB"
        for direction in METHODS:
            to = "to" if direction == "upload" else "from"
            result = run.result(f"garage {objects} {direction}", {
                "title": f"{direction.capitalize()}s of {objects} objects ({size}) {to} garage",
                "load": "connections", "work": "MB/s" if objects == "large" else "objects/s"})
            run.ramp(result, settings["connections"], lambda connections, on=(objects, direction): load(*on, connections, seconds))
