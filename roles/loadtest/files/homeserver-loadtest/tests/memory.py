"""How fast the memory is, with sysbench. It uses 32 MiB, far below the container's cap and more than the CPU's cache holds."""

import re


def run(run):
    result = run.result("memory", {"title": "Memory of the host", "figures": []})
    container = run.load_container("sysbench")
    for what, how in (("Reading", "read"), ("Writing", "write")):
        for threads in sorted({1, int(run.inside(container, "nproc"))}):
            with run.figure(result, f"{what}, {threads} thread{'s' if threads > 1 else ''}") as figure:
                # Without a total size it would stop after 100 GB.
                output = run.inside(container, f"""
                    sysbench memory --memory-block-size=32M --memory-total-size=1000T --memory-oper={how} \
                      --threads={threads} --time={run.settings['host_seconds']} run""")
                figure |= {"figure": round(float(re.search(r"\(([\d.]+) MiB/sec\)", output)[1])), "unit": "MiB/s"}
