"""The network between the server and WSL. WSL measures it over SSH, with files/measure-network, when watch-run sees that a test wants it."""

import json

import state


def run(run):
    result = run.result("network", {"title": "Network between the server and WSL, over SSH", "figures": []})
    state.NETWORK_MEASURED.unlink(missing_ok=True)
    with run.figure(result, "Delay, there and back") as delay:
        state.replace(state.NETWORK_WANTED, f"{run.settings['host_seconds']}\n")
        # Without WSL, a stop condition ends this.
        while not state.NETWORK_MEASURED.exists():
            run.guard.wait(0.5)
        state.NETWORK_WANTED.unlink()
        answer = state.NETWORK_MEASURED.read_text()
        if not answer.strip():
            raise RuntimeError("WSL could not measure the network")
        measured = json.loads(answer)
        delay |= {"figure": measured["delay_ms"]["average"], "unit": "ms", "response_ms": measured["delay_ms"]}
    # What the server did is known only for all of it together.
    for what, name in (("From WSL to the server", "to_server_mbit"), ("From the server to WSL", "to_wsl_mbit")):
        result["figures"].append({"what": what, "where": "", "figure": measured[name], "unit": "Mbit/s", "server": delay["server"]})
    run.save()
