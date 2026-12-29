"""How many more containers fit, how long each one takes to launch, and how much memory it takes. They do nothing.

A server with a container total refuses the one that doesn't fit. One without a total would launch containers until its memory
runs out, so this stops while the next one could still use its whole cap.
"""

import itertools
import json

import state

MIB = 1024**2
REFUSED = "Reached maximum aggregate value"
NO_ROOM = "the container total has no room for another one"
READY = """
for try in $(seq 240); do
  case $(systemctl is-system-running --wait 2>/dev/null) in running | degraded) exit ;; esac
  sleep 0.5
done
exit 1"""
number = itertools.count(1)


def launch(run):
    """Launch a container and wait until all of its services have started. Its name and the seconds for both, or None if it doesn't fit."""
    name = f"loadtest-{run.id}-{next(number)}"
    try:
        clock = run.launch(name, f"{run.settings['containers']['memory_mib']}MiB")
    except RuntimeError as error:
        if REFUSED in str(error):
            return None
        raise
    launched = clock()
    run.inside(name, READY)
    return {"name": name, "launch_s": launched, "ready_s": clock()}


def own_memory(name):
    """The memory that a container's programs and its part of the kernel take, without files that the kernel can drop."""
    stat = state.ROOT / f"sys/fs/cgroup/lxc.payload.{name}/memory.stat"
    used = dict(line.split() for line in stat.read_text().splitlines())
    return sum(int(used[kind]) for kind in ("anon", "shmem", "kernel"))


def running(run):
    """The containers that run already, with their caps."""
    return {
        i["name"]: i["expanded_config"].get("limits.memory", "no cap")
        for i in json.loads(run.command("incus", "list", "--format=json")) if i["status"] == "Running"}


def run(run):
    settings = run.settings["containers"]
    cap, keep = settings["memory_mib"], settings["memory_left_mib"]
    launches = []
    result = run.result("containers", {
        "title": "Containers that do nothing", "memory_mib": cap, "next_to": running(run), "launches": launches, "ended": None})

    def available():
        return run.guard.next()["memory_available"]

    def why_not():
        """Why the test launches no other container, or None if it does."""
        if launches and launches[-1]["ready_s"] > settings["launch_s"]:
            return f"the last one took longer than {settings['launch_s']} s to launch"
        if len(launches) >= settings["most"]:
            return f"the test launches no more than {settings['most']}"
        left = available() // MIB
        if left - cap < keep:
            return f"{left} MiB of the server's memory was left. Another one can take {cap} MiB, and {keep} MiB has to stay available"
        return None

    why = why_not()
    if not why:
        # One that doesn't count, because Incus may have to download the image first.
        if first := launch(run):
            run.remove("container", first["name"])
        else:
            why = NO_ROOM
    result["available_before"] = available()
    while not (why := why or why_not()):
        mark = run.guard.mark()
        if launched := launch(run):
            launches.append({**launched, "memory": own_memory(launched["name"]), "memory_available": available(), "server": run.guard.since(mark)})
            run.save()
        else:
            why = NO_ROOM
    result["ended"] = why
    run.save()
    for launched in launches:
        run.remove("container", launched["name"])
