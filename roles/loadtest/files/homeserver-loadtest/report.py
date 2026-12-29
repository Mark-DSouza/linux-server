"""The results file of a load test: <date>-<time>-<tests>.json, and the same for reading in .md."""

import json
from datetime import datetime

import state
from stop_conditions import GB, MIB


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
        if result.get("steps"):
            yield from ramp(result)
        elif result.get("figures"):
            yield from figures(result["figures"])
        else:
            yield "The test ended before the first measurement."


def ramp(result):
    """A result of Run.ramp."""
    point = result["saturation"]
    amount = f"{point['load']} {result['load']}, {point['throughput']:g} {result['work']}"
    if point["reached"]:
        what = " and ".join(point["ran_out"]) or "nothing on the server itself, so look for a limit in the service"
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
            yield f"- **{figure['what']}:** the {figure['where']} does {share:.0%} of what the {other['where']} does."
    if len(first) < len(measured):
        yield ""
    head = ["", "where", "result", "average / 95% within (ms)", "CPU busy", "disk busy", "waiting for memory", "memory available (MiB)",
            "CPU (°C)", "written (GB)"]
    yield f"| {' | '.join(head)} |"
    yield "|---|---|" + "---:|" * (len(head) - 2)
    for figure in measured:
        server = figure["server"]
        times = figure.get("response_ms")
        row = [figure["what"], figure["where"] or "-", f"{figure['figure']:.10g} {figure['unit']}",
               f"{times['average']:g} / {times['p95']:g}" if times else "-",
               f"{server['cpu_busy']:.0%}", f"{server['disk_busy']:.0%}", f"{server['memory_waiting']:.0%}",
               f"{server['memory_available'] / MIB:.0f}", known(server["cpu_temp_c"]), f"{server['disk_written'] / GB:.2f}"]
        yield f"| {' | '.join(row)} |"


def known(number):
    return "-" if number is None else f"{number:g}"
