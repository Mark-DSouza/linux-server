"""What the CPU can do, with sysbench: it looks for prime numbers. Only good for a comparison with another run."""


def run(run):
    result = run.result("cpu", {"title": "CPU of the host: looking for prime numbers", "figures": []})
    container = run.load_container("sysbench")
    for threads in sorted({1, int(run.inside(container, "nproc"))}):
        with run.figure(result, f"{threads} thread{'s' if threads > 1 else ''}") as figure:
            output = run.inside(container, f"sysbench cpu --cpu-max-prime=20000 --threads={threads} --time={run.settings['host_seconds']} run")
            figure |= {"figure": float(output.partition("events per second:")[2].split()[0]), "unit": "events/s"}
