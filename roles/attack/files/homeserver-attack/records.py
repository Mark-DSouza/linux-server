"""The files of an attack session, in a directory of its own in WSL.

session.json      what the session is: Session.settings
logins.jsonl      every SSH login that was tried: at, took (seconds), ok, why (not), boot_id (of the server)
writes-*.jsonl    for db and garage: a line before each write, and one with the answer. See writes.py.
recovery.jsonl    after the attack: at, healthy, why (not)
writes.json       after the attack: what became of the confirmed writes
health.json       the health line's last result
server.json       what the server measured and removed
verdict.json, .md
attacker/         what the attacker gets, and its breaking points

A line of a .jsonl file is on the disk before anything relies on it. So whatever crashes,
what is in there happened.
"""

import json
import os
from pathlib import Path


def append(path, record):
    with path.open("a") as file:
        file.write(json.dumps(record) + "\n")
        file.flush()
        os.fsync(file.fileno())


def lines(path):
    """The records of a .jsonl file. The last line can be cut off."""
    records = []
    for line in path.read_text().splitlines() if path.exists() else []:
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def save(path, content):
    """Write a file that is always complete, also after a crash."""
    new = path.with_name(path.name + ".new")
    with new.open("w") as file:
        file.write(content if isinstance(content, str) else json.dumps(content, indent=2) + "\n")
        file.flush()
        os.fsync(file.fileno())
    new.replace(path)


def load(path):
    path = Path(path)
    return json.loads(path.read_text()) if path.exists() else None
