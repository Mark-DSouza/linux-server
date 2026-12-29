"""A server for the unit tests of roles/attack/files/homeserver-attack, the program that runs an attack session from WSL.

ssh, psql, curl and incus are fakes that keep rows, objects and the server's state in files. A test
changes that state while a session runs, as an attack would. tests/integration/attack does it for real.
"""

import json
import os
import subprocess
import sys
import time

from render import REPO

PROGRAM = REPO / "roles/attack/files/homeserver-attack/attack"
SESSION = "20261228t174640-ab12"
HEALTHY = {"checked": 1798480000, "stale": False, "ok": True, "ongoing": 0, "over": 0, "problems": []}
UNHEALTHY = HEALTHY | {"ok": False, "ongoing": 1, "problems": [
    {"kind": "service", "where": "db", "what": "", "over": False, "text": "db: postgresql@18-main.service has failed"}]}
LOGINS = {
    "id": SESSION,
    "check": {
        "db": {"host": "10.77.0.20", "port": 5432, "name": "loadtest_check", "password": "check-password"},
        "garage": {"endpoint": "http://10.77.0.10:3900", "region": "garage", "bucket": "loadtest-check", "key_id": "GKcheck",
                   "secret": "check-secret"},
    },
    "attacker": {
        "db": {"host": "10.77.0.20", "port": 5432, "name": "loadtest_attack", "password": "attack-password"},
        "garage": {"endpoint": "http://10.77.0.10:3900", "region": "garage", "bucket": "loadtest-attack", "key_id": "GKattack",
                   "secret": "attack-secret"},
        "incus": {"certificate": "a certificate\n", "key": "a key\n"},
    },
}

# Files in $SERVER: unit (state of homeserver-loadtest), boot, health, results, left (what can't be removed), and what the test
# wants: unreachable, slow-login (seconds), db-down, no-answer (a row is written, but psql hears nothing), forget-db and forget-garage (writes that are lost).
FAKES = {
    "ssh": r'''
[ ! -e unreachable ] || { echo "ssh: connect to host homeserver port 22: Connection timed out" >&2; exit 255; }
command=${!#}
case $command in
  *boot_id) [ ! -e slow-login ] || sleep "$(cat slow-login)"; cat boot ;;
  *attack.json) cat logins 2>/dev/null ;;
  *is-active*) cat unit; [ "$(cat unit)" = active ] ;;
  "systemctl stop --no-block homeserver-loadtest") echo inactive >unit; echo told >>calls ;;
  *"loadtest end") echo inactive >unit; echo end >>calls ;;
  *"loadtest stop")
    echo inactive >unit; echo stop >>calls
    if [ -e left ]; then cat left; exit 1; fi
    rm -f rows/* objects/*; echo "Nothing that the load tests created is left." ;;
  "homeserver-health check --json") cat health ;;
  cat*results*) cat results 2>/dev/null ;;
  rm*results*) rm -f results ;;
  *) echo "$command" >>misused ;;
esac''',
    "psql": r'''
[ "$PGUSER $PGPASSWORD" = "loadtest_check check-password" ] || { echo "$PGUSER" >>misused; exit 2; }
[ ! -e db-down ] || { echo 'psql: error: connection to server failed: Connection refused' >&2; exit 2; }
case ${!#} in
  "create table"*) ;;
  "insert into writes values ("*)
    [[ ${!#} =~ \(([0-9]+),\ \'([0-9a-f]{64})\'\) ]]
    printf '%s|%s\n' "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}" >"rows/${BASH_REMATCH[1]}"
    if [ -e no-answer ]; then echo "server closed the connection unexpectedly" >&2; exit 2; fi ;;
  "select n, content from writes") for n in $(cat forget-db 2>/dev/null); do rm -f "rows/$n"; done; cat rows/* ;;
  *) echo "psql ${!#}" >>misused ;;
esac''',
    "curl": r'''
number=0 url= output= data=
transfer() {
  [ -n "$url" ] || return 0
  local object=objects/${url##*/} code=200
  if [ -n "$data" ]; then printf %s "$data" >"$object"
  elif [ -e "$object" ]; then cp "$object" "$output"
  else code=404; fi
  echo "$code $number 0"
  number=$((number + 1)) url= output= data=
}
while IFS= read -r line; do
  value=${line#* = \"} value=${value%\"}
  case $line in
    "user = "*) [ "$value" = GKcheck:check-secret ] || echo "curl $line" >>misused ;;
    "url = "*) transfer; url=$value ;;
    "output = "*) output=$value ;;
    "data-binary = "*) data=$value ;;
  esac
done
for n in $(cat forget-garage 2>/dev/null); do rm -f "objects/$n"; done
transfer''',
    "incus": r'''[ -s "$INCUS_CONF/client.key" ] && echo "$*" >>incus-calls''',
}


class Server:
    def __init__(self, root):
        self.root = root
        for folder in ("bin", "rows", "objects"):
            (root / folder).mkdir(parents=True)
        for name, script in FAKES.items():
            (root / "bin" / name).write_text(f'#!/bin/bash\ncd "$SERVER"\n{script}\n')
            (root / "bin" / name).chmod(0o755)
        self.set("unit", "active\n")
        self.set("boot", "b0070001\n")
        self.set("health", json.dumps(HEALTHY))
        self.set("logins", json.dumps(LOGINS))
        self.set("results", json.dumps({"id": SESSION, "outcome": "finished", "why": "", "written": 10**9, "left_behind": {}, "results": {}}))
        self.sessions = root / "sessions"
        self.session = self.sessions / SESSION
        self.attacker = self.sessions / "current/attacker"
        self.settings = {
            "attack": "practice", "version": "abc1234", "server": "root@homeserver", "minutes": 5,
            "sessions": str(self.sessions), "results": str(root / "docs"),
            "psql": str(root / "bin/psql"), "incus": str(root / "bin/incus"), "aws": str(root / "bin/aws"),
            "incus_remote": "homeserver", "incus_url": "https://homeserver:8443",
            "limits": {"login_s": 10, "recovery_s": 300},
            "probe_every_s": 0.2, "write_every_s": 0.1, "prepare_s": 5, "recovery_wait_s": 3,
        }
        self.running = None

    def set(self, name, content="yes"):
        (self.root / name).write_text(content)

    def clear(self, name):
        (self.root / name).unlink()

    def calls(self):
        path = self.root / "calls"
        return path.read_text().split() if path.exists() else []

    def command(self, *arguments):
        return {"args": [sys.executable, "-B", str(PROGRAM), *map(str, arguments)], "text": True,
                "env": os.environ | {"PATH": f"{self.root / 'bin'}:{os.environ['PATH']}", "SERVER": str(self.root)}}

    def begin(self):
        """Start a session, and wait until the attacker can begin."""
        self.running = subprocess.Popen(
            **self.command("run"), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.running.stdin.write(json.dumps(self.settings))
        self.running.stdin.close()
        self.until("the attack can begin", lambda: self.attacker.exists() or self.running.poll() is not None)

    def until(self, what, condition, seconds=20):
        end = time.monotonic() + seconds
        while not condition():
            assert time.monotonic() < end, f"not within {seconds} s: {what}"
            time.sleep(0.05)

    def writes(self, service, answer="confirmed"):
        """The numbers of the writes on record that got this answer."""
        path = self.session / f"writes-{service}.jsonl"
        return [record["n"] for record in map(json.loads, path.read_text().splitlines()) if record.get("answer") == answer]

    def more_writes(self, count=2):
        """Wait until both services have confirmed so many more."""
        before = {service: len(self.writes(service)) for service in ("db", "garage")}
        self.until("more confirmed writes", lambda: all(len(self.writes(s)) >= n + count for s, n in before.items()))

    def finish(self):
        """Wait for the end of the session. Its verdict."""
        self.output = self.running.stdout.read()
        self.status = self.running.wait(timeout=60)
        return self.verdict()

    def verdict(self):
        misused = self.root / "misused"
        assert not misused.exists(), misused.read_text()
        return json.loads((self.session / "verdict.json").read_text())

    def end(self):
        """The attacker is done."""
        (self.attacker / "stop").touch()
        return self.finish()

    def stop(self, seconds=5):
        return subprocess.run(**self.command("stop", self.sessions, "root@homeserver", seconds), capture_output=True, check=False, timeout=60)
