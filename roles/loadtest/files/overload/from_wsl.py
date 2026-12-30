"""The load that comes from WSL, with the scratch login that the server made for it (homeserver-loadtest/tests/overload.py).

connections   so many clients each keep a connection to db open, and make a new one every few seconds
transfers     so many clients each upload an object to garage and download it, over and over

Each command has a time limit of its own, so the load ends soon also when this program is killed.
"""

import os
import tempfile
import threading
import time
from pathlib import Path

from server import last_line
from writes import curl, sql

# How long a connection stays open, and how long one transfer may take, in seconds.
OPEN = 5
TRANSFER = 20


class Load:
    def __init__(self, wanted, logins, psql, seconds, stop):
        self.wanted = wanted
        self.logins = logins
        self.psql = psql
        self.seconds = seconds
        self.stop = stop
        # What was done, and what went wrong and how often.
        self.done = 0
        self.noticed = {}
        self._lock = threading.Lock()
        self._threads = []

    def start(self):
        self._until = time.monotonic() + self.seconds
        jobs = [self._connect] * self.wanted.get("connections", 0) + [self._transfer] * self.wanted.get("transfers", 0)
        self._threads = [threading.Thread(target=self._again, args=[job], daemon=True) for job in jobs]
        for thread in self._threads:
            thread.start()

    def join(self):
        for thread in self._threads:
            thread.join()

    def _again(self, job):
        while not self.stop.is_set() and time.monotonic() < self._until:
            why = job()
            with self._lock:
                if why is None:
                    self.done += 1
                else:
                    self.noticed[why] = self.noticed.get(why, 0) + 1
            if why is not None:
                self.stop.wait(1)

    def _connect(self):
        status, _, err = sql(self.psql, self.logins["db"], f"select pg_sleep({OPEN})", OPEN + 20)
        return None if status == 0 else f"a client of db: {last_line(err)}"

    def _transfer(self):
        """An object of its own each time: random, because Garage stores what is the same only once."""
        login = self.logins["garage"]
        with tempfile.TemporaryDirectory() as folder:
            there = f'url = "{login["endpoint"]}/{login["bucket"]}/{threading.get_ident()}"'
            given = Path(folder) / "object"
            given.write_bytes(os.urandom(self.wanted["object_kib"] * 1024))
            for direction in ([f'upload-file = "{given}"'], [f'output = "{folder}/back"']):
                status, out, err = curl(login, [there, *direction], TRANSFER, TRANSFER + 5)
                if status != 0 or out.split()[-3:-2] != ["200"]:
                    return f"a client of garage: {last_line(err or out)}"
        return None

