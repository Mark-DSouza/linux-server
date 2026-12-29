"""The results file of a load test: <date>-<time>-<tests>.json, and the same for reading in .md."""

import json
from datetime import UTC, datetime

import state
from stop_conditions import GB, MIB

MB = 1000**2
# Units of figures where less is better.
TIMES = ("s", "ms")


def write(results, folder):
    """Write both files, and return the name for reading."""
    started = datetime.fromisoformat(results["started"])
    path = folder / f"{started:%Y-%m-%d-%H%M%S}-{'-'.join(results['tests'])}.json"
    state.replace(path, json.dumps(results, indent=2) + "\n")
    state.replace(path.with_suffix(".md"), "\n".join(lines(results)) + "\n")
    return path.with_suffix(".md")


def lines(results):
    started = datetime.fromisoformat(results["started"])
    limit = results["settings"]["limits"]["written_gb"]
    yield f"# Load test of {started:%Y-%m-%d %H:%M} UTC: {', '.join(results['tests'])}"
    yield ""
    yield f"- **The test {results['outcome']}{': ' if results['why'] else ''}{results['why']}**"
    yield f"- Version of the configuration: {results['version']}"
    yield (f"- Written to the disk: {results.get('written', 0) / GB:.1f} GB, "
           f"and {results['written_in_total'] / GB:.1f} of {limit} GB by all load tests so far")
    if results["left_behind"]:
        yield from (f"- **NOT removed:** {what}: {why}" for what, why in results["left_behind"].items())
    else:
        yield "- Everything that the test created is gone."
    for result in results["results"].values():
        yield from ["", f"## {result['title']}", ""]
        if "backup" in result:
            yield from [*backup(**result["backup"]), ""]
        if result.get("steps"):
            yield from ramp(result)
        elif "overload" in result:
            yield from overload(result)
        elif "launches" in result:
            yield from containers(result)
        elif result.get("figures"):
            yield from figures(result["figures"])
        elif "backup" not in result:
            yield "The test ended before the first measurement."


def ramp(result):
    """A result of Run.ramp."""
    point = result["saturation"]
    amount = f"{point['load']} {result['load']}, {point['throughput']:g} {result['work']}"
    if point["reached"]:
        what = " and ".join(point["ran_out"]) or "nothing on the server itself, so look for the cause in the service"
        yield f"- **Saturation point:** {amount}. More {result['load']} added no more work."
        yield f"- **Ran out:** {what}"
    else:
        yield f"- **Saturation point:** not reached. The most was {amount}."
    yield ""
    kinds = list(result["steps"][0]["response_ms"])
    head = [result["load"], result["work"], *(f"{kind}: average / 95% within (ms)" for kind in kinds),
            "CPU busy", "disk busy", "waiting for memory", "memory available (MiB)", "CPU (°C)", "SSH login (s)", "written (GB)"]
    yield f"| {' | '.join(head)} |"
    yield "|" + "---:|" * len(head)
    for step in result["steps"]:
        server = step["server"]
        times = [step["response_ms"].get(kind) for kind in kinds]
        row = [step["load"], f"{step['throughput']:g}", *(f"{t['average']:g} / {t['p95']:g}" if t else "-" for t in times),
               f"{server['cpu_busy']:.0%}", f"{server['disk_busy']:.0%}", f"{server['memory_waiting']:.0%}",
               f"{server['memory_available'] / MIB:.0f}", known(server["cpu_temp_c"]), known(server["ssh_login_s"]),
               f"{server['disk_written'] / GB:.2f}"]
        yield f"| {' | '.join(map(str, row))} |"


def figures(measured):
    """Results of Run.figure."""
    first = {}
    for figure in measured:
        other = first.setdefault(figure["what"], figure)
        if other is not figure and other["figure"]:
            share = figure["figure"] / other["figure"]
            compared = (f"takes {share:.1f} times as long as the {other['where']}" if figure["unit"] in TIMES
                        else f"does {share:.0%} of what the {other['where']} does")
            yield f"- **{figure['what']}:** the {figure['where']} {compared}."
    if len(first) < len(measured):
        yield ""
    head = ["", "where", "result", "average / 95% within (ms)", "CPU busy", "disk busy", "waiting for memory", "memory available (MiB)",
            "CPU (°C)", "written (GB)"]
    yield f"| {' | '.join(head)} |"
    yield "|---|---|" + "---:|" * (len(head) - 2)
    order = list(first)
    for figure in sorted(measured, key=lambda figure: order.index(figure["what"])):
        server = figure["server"]
        times = figure.get("response_ms")
        row = [figure["what"], figure["where"] or "-", f"{figure['figure']:.10g} {figure['unit']}",
               f"{times['average']:g} / {times['p95']:g}" if times else "-",
               f"{server['cpu_busy']:.0%}", f"{server['disk_busy']:.0%}", f"{server['memory_waiting']:.0%}",
               f"{server['memory_available'] / MIB:.0f}", known(server["cpu_temp_c"]), f"{server['disk_written'] / GB:.2f}"]
        yield f"| {' | '.join(row)} |"


def containers(result):
    """The result of tests/containers.py."""
    launches = result["launches"]
    others = ", ".join(f"{name} ({cap})" for name, cap in result["next_to"].items())
    yield (f"- **Containers that fit:** {'' if result['ended'] else 'at least '}{len(launches)}, "
           f"with a memory cap of {result['memory_mib']} MiB each, next to {others}")
    yield f"- **No more, because** {result['ended'] or 'the test ended before it was clear how many fit'}."
    if not launches:
        return
    taken = (result["available_before"] - launches[-1]["memory_available"]) / len(launches)
    ready = [launch["ready_s"] for launch in launches]
    yield f"- **Memory:** each one takes {taken / MIB:.0f} MiB of the server's while it does nothing."
    yield f"- **Time to launch:** {min(ready):g} to {max(ready):g} s, until all of its services have started."
    yield ""
    head = ["container", "launched after (s)", "ready after (s)", "its own memory (MiB)", "memory available (MiB)",
            "CPU busy", "disk busy", "waiting for memory", "CPU (°C)", "written (GB)"]
    yield f"| {' | '.join(head)} |"
    yield "|" + "---:|" * len(head)
    for number, launch in enumerate(launches, 1):
        server = launch["server"]
        row = [number, f"{launch['launch_s']:g}", f"{launch['ready_s']:g}", f"{launch['memory'] / MIB:.0f}", f"{launch['memory_available'] / MIB:.0f}",
               f"{server['cpu_busy']:.0%}", f"{server['disk_busy']:.0%}", f"{server['memory_waiting']:.0%}",
               known(server["cpu_temp_c"]), f"{server['disk_written'] / GB:.2f}"]
        yield f"| {' | '.join(map(str, row))} |"


def overload(result):
    """The result of tests/overload.py. files/overload in WSL has the verdict."""
    settings = {name: value for name, value in result["overload"].items() if name != "name"}
    yield f"- Settings: {json.dumps(settings)}"
    if settings.get("containers"):
        yield f"- Containers with load: {result['containers']}"
    yield from (f"- {what}{f' ({times} times)' if times > 1 else ''}" for what, times in result["noticed"].items())
    if not result["server"]:
        yield "- The load was not on until its end."


def backup(state, under_load, why="", made=None, compared_with=None, load_stopped_after=None):
    """The result of tests/backup.py."""
    if state == "not started":
        yield "- The test ended before the backup was started."
    elif state == "running":
        yield "- The backup was still running when the test ended. It goes on by itself, and the health line says if it fails."
    elif state == "failed":
        yield f"- **The backup FAILED**{' under this load' if under_load else ''}: {' / '.join(why.splitlines())}"
        if made:
            yield f"- Without the load, the next try finished in {made['seconds']} s."
    elif made:
        yield f"- **The backup finished** in {made['seconds']} s, and copied {made['bytes'] / MB:.0f} MB."
    if load_stopped_after is not None:
        yield f"- The load stopped after {load_stopped_after} s, before the backup had finished."
    if compared_with:
        longer = made["seconds"] - compared_with["seconds"]
        times = f" ({made['seconds'] / compared_with['seconds']:.1f} times as long)" if compared_with["seconds"] else ""
        yield (f"- **Without this load:** the backup of {datetime.fromtimestamp(compared_with['start'], UTC):%Y-%m-%d %H:%M} UTC, "
               f"of the same type ({made['type']}), took {compared_with['seconds']} s and copied {compared_with['bytes'] / MB:.0f} MB. "
               f"So this one took {abs(longer)} s {'longer' if longer >= 0 else 'less'}{times}."
               + (" It also had more to copy, so not all of that is because of the load."
                  if made["bytes"] > 1.5 * compared_with["bytes"] else ""))
    elif made and under_load and state == "finished":
        yield f"- There is no other backup of the same type ({made['type']}) without load to compare it with."


def known(number):
    return "-" if number is None else f"{number:g}"
