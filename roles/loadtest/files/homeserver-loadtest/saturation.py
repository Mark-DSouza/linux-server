"""Where more load stops adding work, and what ran out there."""

# The share of the time from which something counts as fully used.
BUSY = 0.9
# Programs that wait this share of the time for memory do little else.
MEMORY_WAITING = 0.1


def _point(steps, gain):
    """The index of the last step that did at least `gain` (0.1 is 10%) more work than the last such step before it."""
    point = 0
    for i, step in enumerate(steps):
        if step["throughput"] >= steps[point]["throughput"] * (1 + gain):
            point = i
    return point


def is_saturated(steps, gain):
    """Two steps without a gain. One could be chance, such as a checkpoint."""
    return len(steps) - _point(steps, gain) > 2


def saturation(steps, gain):
    """The saturation point so far. `reached` is false while no higher load has shown that it is one."""
    point = _point(steps, gain)
    beyond = steps[point + 1:]
    return {**steps[point], "reached": bool(beyond), "ran_out": ran_out(beyond) if beyond else []}


def ran_out(steps):
    """What the server had none left of during these steps. Empty if it had some of everything."""
    def average(name):
        return sum(step["server"][name] for step in steps) / len(steps)

    limits = {"CPU": ("cpu_busy", BUSY), "disk": ("disk_busy", BUSY), "memory": ("memory_waiting", MEMORY_WAITING)}
    return [what for what, (name, limit) in limits.items() if average(name) >= limit]
