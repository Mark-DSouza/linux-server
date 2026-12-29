"""The network between the server and WSL. WSL measures it over SSH, with files/measure-network."""


def run(run):
    result = run.result("network", {"title": "Network between the server and WSL, over SSH", "figures": []})
    with run.figure(result, "Delay, there and back") as delay:
        measured = run.ask_wsl("network", run.settings["host_seconds"])
        delay |= {"figure": measured["delay_ms"]["average"], "unit": "ms", "response_ms": measured["delay_ms"]}
    # What the server did is known only for all of it together.
    for what, name in (("From WSL to the server", "to_server_mbit"), ("From the server to WSL", "to_wsl_mbit")):
        result["figures"].append({"what": what, "where": "", "figure": measured[name], "unit": "Mbit/s", "server": delay["server"]})
    run.save()
