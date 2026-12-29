"""An attack session, from WSL: hand the attacker its logins, measure, end it, and judge.

The server runs its own part (roles/loadtest, tests/attack.py): it made the logins, stops the
attack when the laptop is in danger or the time is up, and removes everything. So the attack
also ends if WSL goes away. `finish` picks up where a session was cut off.
"""

import contextlib
import fcntl
import os
import shlex
import shutil
import signal
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import records
import verdict
from server import CLEAN_UP, LOADTEST, NoAnswerError, Server, call, last_line, probe
from writes import Db, Garage, Writer

ATTACKER_FILES = Path(__file__).resolve().parent.parent / "attacker"


class SessionError(Exception):
    """The session can't go on, and why."""


def current(sessions):
    """The session that runs, or that was cut off, or None."""
    link = sessions / "current"
    return link.resolve() if (link / "session.json").exists() else None


@contextlib.contextmanager
def lock(sessions, seconds=0):
    """One process at a time works on a session. False if another one still does after so many seconds."""
    sessions.mkdir(parents=True, exist_ok=True, mode=0o700)
    until = time.monotonic() + seconds
    with (sessions / "lock").open("w") as file:
        while True:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if time.monotonic() >= until:
                    yield False
                    return
                time.sleep(0.2)
            else:
                yield True
                return


class Session:
    def __init__(self, folder):
        self.folder = folder
        self.settings = records.load(folder / "session.json")
        self.server = Server(self.settings["server"])
        self._stop = threading.Event()
        self._threads = []
        logins = records.load(folder / "check.json")
        self.writers = [
            Writer(service, folder, self._stop, self.settings["write_every_s"])
            for service in (Db(self.settings["id"], logins["db"], self.settings["psql"]), Garage(self.settings["id"], logins["garage"]))]

    @classmethod
    def create(cls, settings):
        """The folder of a new session, once the server has made the logins."""
        server = Server(settings["server"])
        until = time.monotonic() + settings["prepare_s"]
        while not (logins := server.logins(settings["prepare_s"])):
            if server.attack_is_over():
                raise SessionError("The attack on the server ended before it began. See there: journalctl -u homeserver-loadtest")
            if time.monotonic() > until:
                raise SessionError(f"The server didn't make the logins within {settings['prepare_s']} s")
            time.sleep(min(2, settings["prepare_s"] / 10))
        sessions = Path(settings["sessions"])
        folder = sessions / logins["id"]
        folder.mkdir(mode=0o700)
        # Before anything can go wrong, so that `stop` finds it.
        records.save(folder / "check.json", logins["check"])
        records.save(folder / "session.json", settings | {
            "id": logins["id"], "started": time.time(), "until": time.time() + settings["minutes"] * 60, "ended": None, "why": "", "boot_id": ""})
        link = sessions / "current.new"
        link.unlink(missing_ok=True)
        link.symlink_to(folder.name)
        link.replace(sessions / "current")
        return cls(folder), logins["attacker"]

    def update(self, **changes):
        self.settings |= changes
        records.save(self.folder / "session.json", self.settings)

    def say(self, text):
        line = f"{datetime.now(UTC):%H:%M:%S} {text}"
        with (self.folder / "log").open("a") as file:
            file.write(line + "\n")
        # Whoever started this may be gone.
        with contextlib.suppress(OSError):
            print(line, flush=True)

    # --- Measuring

    def measure(self):
        """Start the SSH probe and the write check, unless they run."""
        if self._threads:
            return
        jobs = [(probe, [self.server, self.folder / "logins.jsonl", self._stop, self.settings["probe_every_s"]]),
                *((writer.run, []) for writer in self.writers)]
        self._threads = [threading.Thread(target=job, args=arguments, daemon=True) for job, arguments in jobs]
        for thread in self._threads:
            thread.start()

    def _stop_measuring(self):
        """Returns when the last login and writes have their answer."""
        self._stop.set()
        for thread in self._threads:
            thread.join()

    def last_boot_id(self):
        return next((login["boot_id"] for login in reversed(records.lines(self.folder / "logins.jsonl")) if login["ok"]), "")

    # --- The attack

    def prepare(self, attacker):
        """Show that everything can be measured, and then hand the logins to the attacker."""
        for writer in self.writers:
            writer.service.prepare()
        self.measure()
        until = time.monotonic() + 60
        while not (self.last_boot_id() and all(writer.confirmed_at for writer in self.writers)):
            if time.monotonic() > until:
                why = "; ".join(f"{writer.service.name}: {writer.why}" for writer in self.writers if not writer.confirmed_at)
                raise SessionError(f"The server can't be measured, so there is no attack. {why or 'No SSH login worked'}")
            time.sleep(0.1)
        new = self.folder / "attacker.new"
        shutil.copytree(ATTACKER_FILES, new)
        (new / "breaking-points").mkdir()
        (new / "until").write_text(f"{self.settings['until']:.0f}\n")
        self._incus_client(new, attacker["incus"])
        records.save(new / "logins.env", self._environment(attacker))
        # The coordinator waits for this directory, so it appears as a whole, and is where its files say it is.
        self.update(started=time.time(), boot_id=self.last_boot_id())
        new.replace(self.folder / "attacker")
        self.say(f"The attack can begin. The attacker's directory: {self.folder / 'attacker'}")

    def _incus_client(self, folder, login):
        """The attacker's own incus client: a certificate of its own, and the server as its remote."""
        config = folder / "incus"
        config.mkdir(mode=0o700)
        (config / "client.crt").write_text(login["certificate"])
        (config / "client.key").touch(mode=0o600)
        (config / "client.key").write_text(login["key"])
        remote = self.settings["incus_remote"]
        for arguments in (["remote", "add", remote, self.settings["incus_url"], "--accept-certificate"], ["remote", "switch", remote]):
            status, out, err = call([self.settings["incus"], *arguments], 60, env={"INCUS_CONF": str(config)})
            if status != 0:
                raise SessionError(f"The attacker's Incus login doesn't work: {last_line(err or out)}")

    def _environment(self, attacker):
        db, garage = attacker["db"], attacker["garage"]
        programs = os.pathsep.join(dict.fromkeys(str(Path(self.settings[name]).parent) for name in ("psql", "incus", "aws")))
        values = {
            "ATTACK": self.settings["attack"],
            "SESSION_ENDS": f"{datetime.fromtimestamp(self.settings['until'], UTC):%Y-%m-%d %H:%M:%S} UTC",
            "PGHOST": db["host"], "PGPORT": db["port"], "PGDATABASE": db["name"], "PGUSER": db["name"], "PGPASSWORD": db["password"],
            "PGPASSFILE": "/dev/null",
            "S3_BUCKET": garage["bucket"], "AWS_ENDPOINT_URL": garage["endpoint"], "AWS_DEFAULT_REGION": garage["region"],
            "AWS_ACCESS_KEY_ID": garage["key_id"], "AWS_SECRET_ACCESS_KEY": garage["secret"],
            # Not the owner's.
            "AWS_CONFIG_FILE": "/dev/null", "AWS_SHARED_CREDENTIALS_FILE": "/dev/null",
            "INCUS_CONF": self.folder / "attacker/incus",
        }
        return ("# The attacker's logins. They only work during this session.\nunset AWS_PROFILE\n"
                + "".join(f"export {name}={shlex.quote(str(value))}\n" for name, value in values.items())
                + f"export PATH={shlex.quote(programs)}:$PATH\n")

    def wait(self):
        """Until the attack ends, and why it does."""
        asked = time.monotonic()
        while True:
            if (self.folder / "stop").exists():
                return "it was told to stop"
            if (self.folder / "attacker/stop").exists():
                return "the attacker ended it"
            if self.last_boot_id() != self.settings["boot_id"]:
                return "the server restarted"
            if time.time() > self.settings["until"]:
                return "the time was up"
            if time.monotonic() - asked > self.settings["probe_every_s"]:
                asked = time.monotonic()
                # A server that doesn't answer is what an attack may lead to.
                with contextlib.suppress(NoAnswerError):
                    if self.server.attack_is_over():
                        return "the server ended it"
            time.sleep(0.2)

    # --- The end

    def finish(self, why):
        """End the attack, wait until the server has recovered, compare the writes and judge. Whether nothing is left on the server."""
        (self.folder / "attacker").mkdir(exist_ok=True)
        (self.folder / "attacker/over").touch()
        if not self.settings["ended"]:
            self.update(ended=time.time(), why=why)
            self.say(f"The attack is over: {why}")
        self.measure()
        patience = self.settings["recovery_wait_s"]
        # Meanwhile, because the server has to recover while it cleans up.
        end = threading.Thread(target=self._end_on_the_server, args=[patience], daemon=True)
        end.start()
        self._wait_until_healthy(patience)
        end.join()
        self._stop_measuring()

        pause = min(10, patience / 10)
        records.save(self.folder / "writes.json", {writer.service.name: writer.compare(pause) for writer in self.writers})
        left = self._clean_up(patience)
        with contextlib.suppress(NoAnswerError):
            measured = self.server.results(self.settings["id"])
            if measured:
                if measured["why"] and why == "the server ended it":
                    self.update(why=measured["why"])
                records.save(self.folder / "server.json", measured)
        records.save(self.folder / "server.json", (records.load(self.folder / "server.json") or {}) | {"left_behind": left})
        judged = verdict.write(self.folder)
        self._publish()
        self.say(f"Verdict: {judged['verdict']}")
        if not left:
            # The logins in them don't work any more.
            for secret in ("check.json", "attacker/logins.env"):
                (self.folder / secret).unlink(missing_ok=True)
            shutil.rmtree(self.folder / "attacker/incus", ignore_errors=True)
            (self.folder.parent / "current").unlink(missing_ok=True)
        return not left

    def _end_on_the_server(self, patience):
        try:
            status, out = self.server.keep_asking(f"{LOADTEST} end", patience, CLEAN_UP)
            self.say("What the attacker had created is gone" if status == 0 else f"Not everything could be removed: {out.strip()}")
        except NoAnswerError as error:
            self.say(f"The server can't be told that the attack is over: {error}")

    def _health(self):
        """Why the server isn't healthy, or None if it is."""
        try:
            health = self.server.health()
        except NoAnswerError as error:
            return str(error)
        records.save(self.folder / "health.json", health)
        if health["stale"]:
            return "its health is not known"
        if health["ongoing"]:
            return "; ".join(problem["text"] for problem in health["problems"] if not problem["over"])
        for writer in self.writers:
            if writer.confirmed_at < self.settings["ended"]:
                return f"{writer.service.name} doesn't work: {writer.why or 'no write yet'}"
        return None

    def _wait_until_healthy(self, patience):
        path = self.folder / "recovery.jsonl"
        while not any(check["healthy"] for check in records.lines(path)):
            why = self._health()
            at = time.time()
            records.append(path, {"at": round(at, 2), "healthy": why is None, "why": why or ""})
            waited = at - self.settings["ended"]
            if why is None:
                self.say(f"The server is healthy, {waited:.0f} s after the attack")
            elif waited > patience:
                self.say(f"The server is still not healthy {waited:.0f} s after the attack: {why}")
                return
            else:
                time.sleep(min(5, patience / 20))

    def _clean_up(self, patience):
        """Remove the write check's data too. What is left on the server, and why."""
        try:
            status, out = self.server.keep_asking(f"{LOADTEST} stop", min(patience, 60), CLEAN_UP)
        except NoAnswerError as error:
            return {"everything": f"the server could not be reached ({error})"}
        left = dict(line.removeprefix("NOT removed: ").split(": ", 1) for line in out.splitlines() if line.startswith("NOT removed: "))
        return left or ({"something": last_line(out)} if status else {})

    def _publish(self):
        """Copy the verdict and the breaking points to the repo's results."""
        name = f"{datetime.fromtimestamp(self.settings['started'], UTC):%Y-%m-%d-%H%M%S}-{self.settings['attack']}"
        results = Path(self.settings["results"]) / name
        results.mkdir(parents=True, exist_ok=True)
        for path in [self.folder / "verdict.md", self.folder / "verdict.json", *sorted((self.folder / "attacker/breaking-points").glob("*.md"))]:
            shutil.copy(path, results)
        self.say(f"Results: {results}")


def print_verdict(folder):
    print(f"\n{(folder / 'verdict.md').read_text()}")


def run(settings):
    """A whole session. Its verdict and whether nothing is left on the server."""
    with lock(Path(settings["sessions"])) as mine:
        if not mine or current(Path(settings["sessions"])):
            raise SessionError("Another attack session is running, or was cut off. End it with: ansible-playbook attack.yml --tags stop")
        session, attacker = Session.create(settings)
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(number, lambda *_: (session.folder / "stop").touch())
        try:
            session.prepare(attacker)
            why = session.wait()
        except Exception as error:  # noqa: BLE001 - whatever it is, the server still has to be cleaned up
            why = f"it could not go on: {error}"
        clean = session.finish(why)
        print_verdict(session.folder)
        return records.load(session.folder / "verdict.json")["verdict"], clean


def stop(sessions, address, seconds):
    """End the session, whatever state it is in. Whether that worked."""
    folder = current(sessions)
    if folder:
        # First what this machine does to the server.
        (folder / "stop").touch()
        if (folder / "attacker").exists():
            (folder / "attacker/over").touch()
    server = Server(address)
    try:
        # Without waiting for the clean-up, so that it's soon clear whether the server listens.
        server.keep_asking("systemctl stop --no-block homeserver-loadtest", seconds, 30)
    except NoAnswerError as error:
        raise SessionError(
            f"The server could NOT be reached for {seconds} s ({error}). The attack from this machine has stopped. What runs on the "
            "server ends by itself when the session's time is up. Try again, or go to the laptop.") from error
    print("The server was told to stop the attack.", flush=True)
    if not folder:
        status, out = server.keep_asking(f"[ ! -e {LOADTEST} ] || {LOADTEST} stop", seconds, CLEAN_UP)
        print(out.strip())
        return status == 0
    # The session's own process does the rest, if it's still there.
    with lock(sessions, 60 * 60) as mine:
        if not mine:
            raise SessionError(f"The session doesn't end. See {folder / 'log'}")
        clean = True
        if current(sessions) == folder:
            clean = Session(folder).finish("it was cut off")
        print_verdict(folder)
        return clean
