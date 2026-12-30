"""The combined load while the nightly backup's own service makes a real backup. It makes one, never two.

A stop doesn't cut the backup off: it goes on by itself, as at night. pgBackRest only counts a complete backup, so the
repository is all right however this ends. With loadtest_backup_load=false there is no load, for a backup to compare with.
"""

import json
import time
from concurrent.futures import ThreadPoolExecutor

import mixed
import state

from tests import db

# When this test started a backup under load, in seconds since 1970: one per line.
UNDER_LOAD = state.STATE / "backups-under-load"
# pgBackRest writes down when it began, which is a bit later.
BEGINS_WITHIN = 120


def inside(run, *command):
    return run.command("incus", "exec", run.settings["backup"]["container"], "--", *command)


def backups(run):
    """The backups in the repository, oldest first."""
    [stanza] = json.loads(inside(
        run, "runuser", "-u", "postgres", "--", "pgbackrest", f"--stanza={run.settings['backup']['stanza']}", "--output=json", "info"))
    return [{"label": b["label"], "type": b["type"], "start": b["timestamp"]["start"],
             "seconds": b["timestamp"]["stop"] - b["timestamp"]["start"], "bytes": b["info"]["delta"]} for b in stanza["backup"]]


def make_backup(run):
    """Start the nightly backup's service and wait for it. Returns "", or why it failed."""
    service = run.settings["backup"]["service"]
    try:
        inside(run, "systemctl", "start", service)
    except RuntimeError as error:
        log = inside(run, "journalctl", f"--unit={service}", "--lines=30", "--output=cat", "--no-pager").splitlines()
        return "\n".join([line for line in log if "ERROR" in line][-1:]) or str(error)
    return ""


def note_under_load():
    with UNDER_LOAD.open("a") as file:
        file.write(f"{time.time():.0f}\n")


def to_compare_with(backup, others):
    """Of the same type and without load, the one that copied about as much."""
    under_load = [float(line) for line in UNDER_LOAD.read_text().split()] if UNDER_LOAD.exists() else []
    alike = [b for b in others if b["type"] == backup["type"]
             and not any(began <= b["start"] <= began + BEGINS_WITHIN for began in under_load)]
    return min(alike, key=lambda b: abs(b["bytes"] - backup["bytes"]), default=None)


def run(run):
    settings = run.settings["backup"]
    seconds = run.settings["combined"]["seconds"]
    backup = {"under_load": settings["load"], "state": "not started"}
    figures = []
    run.result("backup", {
        "title": "A backup of db during the combined load" if settings["load"] else "A backup of db without other load",
        "backup": backup, "figures": figures})
    # The scratch database is part of the backup, so it has to be there in both cases.
    if settings["load"]:
        figures += mixed.together(run)
    else:
        db.prepare(run)
    db.wait_for_archive(run)

    before = backups(run)
    backup["state"] = "running"
    run.save()
    began = time.monotonic()
    if settings["load"]:
        note_under_load()
    failed = None
    with ThreadPoolExecutor() as pool:
        service = pool.submit(make_backup, run)
        try:
            if settings["load"]:
                figures += mixed.put_on(run, mixed.ALL, seconds, "run during a backup")
                run.save()
                while not service.done() and time.monotonic() - began < settings["load_minutes"] * 60:
                    mixed.put_on(run, mixed.ALL, min(seconds, 30), "")
        except RuntimeError as error:
            # How the backup ends is still worth knowing.
            failed = error
        if settings["load"] and not service.done():
            backup["load_stopped_after"] = round(time.monotonic() - began)
        why = service.result()

    backup |= {"state": "failed" if why else "finished", "why": why}
    run.save()
    if why:
        # So that the server isn't left with a failed backup. A failed one isn't in the repository.
        db.wait_for_archive(run)
        if again := make_backup(run):
            raise RuntimeError(f"the backup also failed without load: {again}")
    made = backups(run)[-1]
    backup |= {"made": made, "compared_with": None if why or not settings["load"] else to_compare_with(made, before)}
    run.save()
    if failed:
        raise failed
