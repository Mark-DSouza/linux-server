"""Load on db, garage and Incus, one of them or all at once. For the tests combined and backup.

The load is always the same, so that the results can be compared: some clients on db, some connections for uploads
and as many for downloads on garage, and containers that are launched and deleted one after another.
"""

import functools
import time
from concurrent.futures import ThreadPoolExecutor

from tests import containers, db, garage

DB, GARAGE, INCUS = ("db",), ("upload", "download"), ("containers",)
ALL = DB + GARAGE + INCUS


def clients(run):
    """How many clients db gets, and how many connections garage gets for uploads and again for downloads."""
    settings = run.settings["combined"]
    return settings["clients"], max(1, settings["connections"] // 2)


@functools.cache
def loads(run):
    """What puts load on a service for so many seconds, by part."""
    on_db, on_garage = db.prepare(run), garage.prepare(run)
    db_clients, connections = clients(run)
    # Fill the caches first.
    on_db(db_clients, run.settings["combined"]["seconds"])
    db.wait_for_archive(run)
    return {
        "db": functools.partial(on_db, db_clients),
        "upload": functools.partial(on_garage, "small", "upload", connections),
        "download": functools.partial(on_garage, "small", "download", connections),
    }


def launch_and_delete(run, seconds):
    """Launch and delete containers for so long, at least one. The seconds that each launch took."""
    took = []
    until = time.monotonic() + seconds
    while not took or time.monotonic() < until:
        launched = containers.launch(run)
        if not launched:
            raise RuntimeError(containers.NO_ROOM)
        took.append(launched["ready_s"])
        run.remove("container", launched["name"])
    return took


def put_on(run, parts, seconds, where):
    """Put load on these parts at the same time. Returns the figures (see Run.figure), marked with `where`."""
    ready = loads(run)
    mark = run.guard.mark()
    # Only this thread may create something: see run.py.
    with ThreadPoolExecutor() as pool:
        running = {part: pool.submit(ready[part], seconds) for part in parts if part in ready}
        launches = launch_and_delete(run, seconds) if "containers" in parts else []
    done = {part: load.result() for part, load in running.items()}
    server = run.guard.since(mark)
    return [{"what": what, "where": where, "figure": figure, "unit": unit, "response_ms": times, "server": server}
            for what, figure, unit, times in _figures(run, done, launches)]


def _figures(run, done, launches):
    db_clients, connections = clients(run)
    if "db" in done:
        yield f"db: reads and writes, {db_clients} clients", done["db"]["throughput"], "transactions/s", None
        for kind, times in done["db"]["response_ms"].items():
            yield f"db: time for a {kind}", times["average"], "ms", times
    for part in GARAGE:
        if part in done:
            yield (f"garage: {part}s of small objects, {connections} connections", done[part]["throughput"], "objects/s",
                   done[part]["response_ms"][part])
    if launches:
        yield "Incus: launching a container", round(sum(launches) / len(launches), 1), "s", None


@functools.cache
def together(run):
    """The figures for everything at once."""
    return put_on(run, ALL, run.settings["combined"]["seconds"], "combined run")
