"""The same disk through the host's filesystem and through the Incus pool, which is a file on it, with fio.

fio runs in the container for both. The host's filesystem is only there as one file that
already has its full size, and fio may not write beyond that size.
"""

import json
import os

import state

HOST = "/mnt/host-disk"
POOL = "/root/pool-disk"
# No cache for reads or writes, on the way or on the disk itself. A small write is only done when it is safely on the disk, as
# for a commit in Postgres. The first one writes the whole file once, so that the others don't touch an empty one.
JOBS = {
    "Large sequential writes": "--rw=write --bs=1024k --end_fsync=1",
    "Large sequential reads": "--rw=read --bs=1024k --time_based",
    "Small random reads": "--rw=randread --bs=4k --time_based",
    "Small random writes": "--rw=randwrite --bs=4k --time_based --sync=dsync",
}


def make_file(path, size):
    with path.open("xb") as file:
        # For the container's root, which is nobody here.
        os.fchmod(file.fileno(), 0o666)
        os.posix_fallocate(file.fileno(), 0, size)


def run(run):
    mib = run.settings["disk"]["mib"]
    result = run.result("disk", {
        "title": f"Disk of the host, and the Incus pool on it: a file of {mib} MiB, large (1 MiB) and small (4 KiB) requests, one at a time",
        "figures": []})
    container = run.load_container("fio")
    file = state.STATE / f"disk-{run.id}"
    run.create("host_file", file.name, lambda: make_file(file, mib * 1024**2))
    run.command("incus", "config", "device", "add", container, "host-disk", "disk", f"source={file}", f"path={HOST}")
    run.inside(container, f"truncate --size={mib}M {POOL}")
    for what, job in JOBS.items():
        for where, path in (("host", HOST), ("pool", POOL)):
            with run.figure(result, what, where) as figure:
                # `ulimit` counts in 512 bytes.
                output = run.inside(container, f"""
                    ulimit -f {mib * 2048}
                    fio --name=loadtest --filename={path} --size={mib}M --allow_file_create=0 --direct=1 --ioengine=psync \
                      --output-format=json {job} --runtime={run.settings['host_seconds'] if '--time_based' in job else 0}""")
                how = "write" if "write" in job else "read"
                done = json.loads(output[output.index("{"):])["jobs"][0][how]
                seconds = done["runtime"] / 1000
                small = "--bs=4k" in job
                figure |= {
                    "figure": round(done["total_ios"] / seconds if small else done["io_bytes"] / seconds / 1000**2, 1),
                    "unit": f"{how}s/s" if small else "MB/s",
                    "response_ms": {"average": round(done["clat_ns"]["mean"] / 1e6, 2),
                                    "p95": round(done["clat_ns"]["percentile"]["95.000000"] / 1e6, 2)},
                }
