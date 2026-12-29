"""The server, as seen from WSL: each question is a new SSH login."""

import json
import os
import shlex
import signal
import subprocess
import time

import records

LOADTEST = "/usr/local/lib/homeserver-loadtest/loadtest"
UNIT = "homeserver-loadtest"
# How long a login may take, in seconds. After that it counts as missed.
LOGIN = 30
# The clean-up on the server keeps trying for 5 minutes for each thing it can't remove.
CLEAN_UP = 20 * 60


class NoAnswerError(Exception):
    """The server could not be reached, or didn't answer in time."""


def call(command, limit, stdin="", env=None):
    """Run a command for at most `limit` seconds, and everything that it starts. Its status (None: cut off), stdout and stderr."""
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, errors="replace", env=os.environ | (env or {}), start_new_session=True)
    try:
        out, err = process.communicate(stdin, timeout=limit)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        return None, "", f"no answer within {limit} s"
    return process.returncode, out, err


def last_line(text, otherwise="failed without saying why"):
    return (text.strip().splitlines() or [otherwise])[-1][-300:]


class Server:
    def __init__(self, address):
        self.address = address

    def login(self, command, limit):
        """Run a command on the server with a new login: what `call` returns."""
        return call(["ssh", "-o", "BatchMode=yes", "-o", "ControlMaster=no", "-o", "ControlPath=none", "-o", f"ConnectTimeout={LOGIN}",
                     "-o", "ServerAliveInterval=15", self.address, command], limit)

    def ask(self, command, limit=60):
        """The status and output of a command. NoAnswerError if the server wasn't reached or was too slow."""
        status, out, err = self.login(command, limit)
        # 255 is ssh's own.
        if status in (None, 255):
            raise NoAnswerError(last_line(err))
        return status, out if status == 0 else out + err

    def keep_asking(self, command, seconds, limit=60):
        """`ask` again and again until there is an answer, or for so many seconds."""
        until = time.monotonic() + seconds
        while True:
            try:
                return self.ask(command, limit)
            except NoAnswerError:
                if time.monotonic() > until:
                    raise
                time.sleep(min(5, seconds / 10))

    def boot_id(self):
        """What a login of the probe asks: next to no work, and different after each restart."""
        return self.login("cat /proc/sys/kernel/random/boot_id", LOGIN)

    def attack_is_over(self):
        _, state = self.ask(f"systemctl is-active {UNIT}", LOGIN)
        return state.split()[:1] in (["inactive"], ["failed"], ["unknown"], ["deactivating"])

    def logins(self, seconds):
        """The logins that the attack on the server has made (roles/loadtest, tests/attack.py), or None if they aren't there yet."""
        status, out = self.keep_asking("cat /run/homeserver-loadtest/attack.json", seconds)
        return json.loads(out) if status == 0 else None

    def health(self):
        """The health line's result, from a check that runs now."""
        status, out = self.ask("homeserver-health check --json", 180)
        if status:
            raise NoAnswerError(f"homeserver-health: {last_line(out)}")
        return json.loads(out)

    def results(self, session_id):
        """What the attack on the server has measured, or None."""
        folder = "/var/lib/homeserver-loadtest/results"
        status, out = self.ask(f"cat $(grep -l {shlex.quote(session_id)} {folder}/*-attack.json) </dev/null")
        if status or not out:
            return None
        self.ask(f"rm -f {folder}/*-attack.json {folder}/*-attack.md")
        return json.loads(out)


def probe(server, path, stop, every):
    """Log in again and again until `stop` is set, and record each login. One that doesn't work is a record like any other."""
    while not stop.is_set():
        at = time.time()
        status, out, err = server.boot_id()
        took = round(time.time() - at, 2)
        ok = status == 0 and bool(out.strip())
        records.append(path, {
            "at": round(at, 2), "took": took, "ok": ok, "why": "" if ok else last_line(err or out), "boot_id": out.strip() if ok else ""})
        stop.wait(max(0, at + every - time.time()))
