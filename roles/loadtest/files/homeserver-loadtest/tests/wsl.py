"""What a user in WSL gets from db and garage, next to what the network does alone. WSL does the work, with files/load-services."""

from tests import db, garage

WAIT, TO_SERVER, TO_WSL = "WSL waits for an answer", "From WSL to the server", "From the server to WSL"


def run(run):
    seconds = run.settings["host_seconds"]
    result = run.result("wsl", {"title": "From WSL: what a user gets over the network", "figures": []})
    db.prepare(run)
    bucket = garage.scratch(run)
    db.wait_for_archive(run)

    mark = run.guard.mark()
    network = run.ask_wsl("network", seconds)
    server = run.guard.since(mark)
    for what, figure, unit, times in (
            (WAIT, network["delay_ms"]["average"], "ms", network["delay_ms"]),
            (TO_SERVER, network["to_server_mbit"], "Mbit/s", None), (TO_WSL, network["to_wsl_mbit"], "Mbit/s", None)):
        result["figures"].append(
            {"what": what, "where": "network alone", "figure": figure, "unit": unit, "response_ms": times, "server": server})
    run.save()

    mark = run.guard.mark()
    times = run.ask_wsl("db", {**db.login(run), "scale": run.settings["db"]["scale"], "seconds": seconds})
    server = run.guard.since(mark)
    result["figures"] += [
        {"what": WAIT, "where": f"{kind} in db", "figure": times[kind]["average"], "unit": "ms", "response_ms": times[kind], "server": server}
        for kind in ("read", "write")]
    run.save()

    # As much as the network needs that long for.
    size = min(run.settings["wsl"]["mib"] * 1024**2, int(network["to_server_mbit"] * seconds * 1_000_000 / 8))
    for what, where, how in ((TO_SERVER, "upload to garage", "upload"), (TO_WSL, "download from garage", "download")):
        with run.figure(result, what, where) as figure:
            figure |= {"figure": run.ask_wsl(how, {**bucket.login(), "bytes": max(1, size)})["mbit"], "unit": "Mbit/s"}
