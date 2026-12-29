"""db, garage and Incus under load at the same time, next to each of them alone with the same load."""

import mixed

from tests import db


def run(run):
    figures = []
    result = run.result("combined", {"title": "Everything together: load on db and garage, while containers are launched and deleted", "figures": figures})
    for service in (mixed.DB, mixed.GARAGE, mixed.INCUS):
        figures += mixed.put_on(run, service, run.settings["combined"]["seconds"], "service alone")
        run.save()
        # Archiving what db has written is load on garage.
        db.wait_for_archive(run)
    result["figures"] += mixed.together(run)
    run.save()
