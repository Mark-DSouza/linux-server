"""When a load test has to stop, judged from the measurements that `measure` prints.

An attack session may ignore the conditions in CAN_BE_IGNORED, because slow logins and
low memory are what it tests. The others protect the laptop itself.
"""

GB = 1000**3
GIB = 1024**3
MIB = 1024**2
CAN_BE_IGNORED = {"ssh", "memory"}


class StopConditions:
    """`limits` are the settings loadtest_*_limit*, `written` the bytes that earlier tests wrote."""

    def __init__(self, limits, ignore=(), written=0):
        self.limits = limits
        self.ignore = set(ignore)
        # Written by all tests so far, this one included.
        self.written = written
        self._disk_written = None
        self._logins = []

    def check(self, measurement):
        """Why the test has to stop now, or None."""
        self._count(measurement)
        for condition in (self._temperature, self._written, self._disk, self._ssh, self._memory):
            if condition.__name__.strip("_") not in self.ignore and (why := condition(measurement)):
                return why
        return None

    def _count(self, m):
        # The kernel counts from its start, so a smaller number means that it restarted.
        if self._disk_written is not None:
            self.written += max(0, m["disk_written"] - self._disk_written)
        self._disk_written = m["disk_written"]
        # The same login shows up in several measurements.
        login = (m["ssh_login_at"], m["ssh_login_s"])
        if m["ssh_login_s"] is not None and login not in self._logins:
            self._logins = [*self._logins[-1:], login]

    def _temperature(self, m):
        limit = self.limits["temperature_c"]
        if m["cpu_temp_c"] is not None and m["cpu_temp_c"] >= limit:
            return f"the CPU reached {m['cpu_temp_c']:.0f} °C (limit: {limit})"
        return None

    def _written(self, _):
        limit = self.limits["written_gb"]
        if self.written >= limit * GB:
            return f"the load tests have written {self.written / GB:.0f} GB in total (limit: {limit})"
        return None

    def _disk(self, m):
        limit = self.limits["disk_free_gib"]
        if m["disk_free"] < limit * GIB:
            return f"only {m['disk_free'] / GIB:.0f} GiB of disk space is free (limit: {limit})"
        return None

    def _ssh(self, m):
        # One slow login can be the Wi-Fi. No login at all is also what the server
        # sees when WSL is gone, and then nobody is watching the test.
        limit = self.limits["ssh_login_s"]
        if len(self._logins) == 2 and all(seconds >= limit for _, seconds in self._logins):
            return f"two SSH logins in a row took {' and '.join(f'{seconds:.1f}' for _, seconds in self._logins)} s (limit: {limit})"
        if m["ssh_silent_s"] >= self.limits["ssh_silent_s"]:
            return f"there was no SSH login from WSL for {m['ssh_silent_s']:.0f} s (limit: {self.limits['ssh_silent_s']})"
        return None

    def _memory(self, m):
        limit = self.limits["memory_available_mib"]
        if m["memory_available"] < limit * MIB:
            return f"only {m['memory_available'] / MIB:.0f} MiB of memory is available (limit: {limit})"
        return None
