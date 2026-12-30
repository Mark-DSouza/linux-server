"""The write check: small writes to `db` and `garage` all through an overload, and afterwards which of the confirmed ones are lost.

Before each write a line goes to the record in WSL, and another one after the answer. Only a
write whose answer is on the disk here is confirmed. One without is unknown: it may be there
or not, so it is never counted as lost.
"""

import hashlib
import tempfile
import time
from pathlib import Path

import records
from server import call, last_line

# How long a write may take, in seconds.
ANSWER = 20


def content(overload_id, number):
    """What write `number` has to look like, as 64 characters."""
    return hashlib.sha256(f"{overload_id} {number}".encode()).hexdigest()


def sql(psql, login, statement, limit):
    """Run SQL in db over a connection of its own: what `call` returns."""
    return call([psql, "-XAtq", "-v", "ON_ERROR_STOP=1", "-c", statement], limit, env={
        "PGHOST": login["host"], "PGPORT": str(login["port"]), "PGDATABASE": login["database"], "PGUSER": login["user"],
        "PGPASSWORD": login["password"], "PGPASSFILE": "/dev/null", "PGCONNECT_TIMEOUT": str(ANSWER)})


def curl(login, transfers, most, limit):
    """Requests to Garage, each for at most so many seconds: what `call` returns, with "<status> <number> <curl's exit code>" for each."""
    # The secret goes in on stdin, so that no list of processes shows it.
    config = ["silent", "show-error", f"max-time = {most}", f'aws-sigv4 = "aws:amz:{login["region"]}:s3"',
              f'user = "{login["key_id"]}:{login["secret"]}"', r'write-out = "%{http_code} %{urlnum} %{exitcode}\n"', *transfers]
    return call(["curl", "--disable", "--config", "-"], limit, stdin="\n".join(config) + "\n")


class Db:
    """A row for each write, over a connection of its own."""

    name = "db"

    def __init__(self, overload_id, login, psql):
        self.id = overload_id
        self.login = login
        self.psql = psql

    def _sql(self, statement, limit=ANSWER):
        return sql(self.psql, self.login, statement, limit)

    def prepare(self):
        status, _, err = self._sql("create table if not exists writes (n bigint primary key, content text not null)", 60)
        if status != 0:
            raise RuntimeError(f"The write check can't create its table in db: {last_line(err)}")

    def write(self, number):
        """Why the write isn't confirmed, or None if it is."""
        status, _, err = self._sql(f"insert into writes values ({number}, '{content(self.id, number)}')")
        return None if status == 0 else last_line(err)

    def read(self, numbers):
        """For each write whether it's there and right. The ones that could not be read are left out."""
        status, out, _ = self._sql("select n, content from writes", 300)
        if status != 0:
            return {}
        found = dict(line.split("|") for line in out.splitlines())
        return {n: found.get(str(n)) == content(self.id, n) for n in numbers}


class Garage:
    """An object for each write. It has 4 KiB, because Garage keeps smaller ones with the metadata."""

    name = "garage"

    def __init__(self, overload_id, login):
        self.id = overload_id
        self.login = login

    def _url(self, number):
        return f'url = "{self.login["endpoint"]}/{self.login["bucket"]}/{number}"'

    def _object(self, number):
        return content(self.id, number) * 64

    def prepare(self):
        """Its bucket is there already."""

    def write(self, number):
        status, out, err = curl(
            self.login,
            [self._url(number), 'request = "PUT"', 'header = "Content-Type: text/plain"', f'data-binary = "{self._object(number)}"'],
            ANSWER, ANSWER + 5)
        if status == 0 and out.split()[-3:-2] == ["200"]:
            return None
        return last_line(err or out)

    def read(self, numbers):
        with tempfile.TemporaryDirectory() as folder:
            transfers = [line for n in numbers for line in (self._url(n), f'output = "{folder}/{n}"')]
            _, out, _ = curl(self.login, transfers, ANSWER, 60 + len(numbers))
            found = {}
            for line in out.splitlines():
                code, position, failed = line.split()
                number = numbers[int(position)]
                # One that was cut off is not read, and not wrong either.
                if code == "200" and failed == "0":
                    found[number] = (Path(folder) / str(number)).read_text() == self._object(number)
                elif code == "404":
                    found[number] = False
            return found


class Writer:
    """Writes to one service until it's told to stop."""

    def __init__(self, service, folder, stop, every):
        self.service = service
        self.path = folder / f"writes-{service.name}.jsonl"
        self.stop = stop
        self.every = every
        # When the last write that was confirmed had started.
        self.confirmed_at = 0
        self.why = "no write yet"

    def run(self):
        number = max((record["n"] for record in records.lines(self.path)), default=0)
        while not self.stop.is_set():
            number += 1
            at = time.time()
            records.append(self.path, {"n": number, "at": round(at, 2)})
            why = self.service.write(number)
            records.append(self.path, {"n": number, "answer": "confirmed"} if why is None else {"n": number, "answer": "unknown", "why": why})
            if why is None:
                self.confirmed_at = at
            self.why = why
            self.stop.wait(max(0, at + self.every - time.time()))

    def compare(self, pause):
        """What became of the writes on record."""
        found = records.lines(self.path)
        numbers = {record["n"] for record in found}
        confirmed = sorted(record["n"] for record in found if record.get("answer") == "confirmed")
        there = {}
        for attempt in range(3):
            unread = [n for n in confirmed if n not in there]
            if not unread:
                break
            time.sleep(pause if attempt else 0)
            there |= self.service.read(unread)
        return {
            "confirmed": len(confirmed), "unknown": len(numbers) - len(confirmed),
            "lost": [n for n in confirmed if there.get(n) is False], "unread": [n for n in confirmed if n not in there],
        }
