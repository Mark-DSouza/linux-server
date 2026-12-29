"""A server for the unit tests of roles/loadtest/files/overload, the program that runs overloads from WSL.

ssh, psql and curl are fakes that keep rows, objects and the server's state in files. A test changes
that state while a load is on, as an overload would. test_loadtest_overload.py has the server's part, and
tests/integration/overload does all of it for real.
"""

import json
import os
import subprocess
import sys
import time

from render import REPO

PROGRAM = REPO / "roles/loadtest/files/overload/overload"
FIRST = "20261228t174640-0001"
HEALTHY = {"checked": 1798480000, "stale": False, "ok": True, "ongoing": 0, "over": 0, "problems": []}
UNHEALTHY = HEALTHY | {"ok": False, "ongoing": 1, "problems": [
    {"kind": "service", "where": "db", "what": "", "over": False, "text": "db: postgresql@18-main.service has failed"}]}


def logins(who):
    return {
        "db": {"host": "10.77.0.20", "port": 5432, "database": f"loadtest_{who}", "user": f"loadtest_{who}", "password": f"{who}-password"},
        "garage": {"endpoint": "http://10.77.0.10:3900", "region": "garage", "bucket": f"loadtest-{who}", "key_id": f"GK{who}",
                   "secret": f"{who}-secret"},
    }


# Files in $SERVER: unit (state of homeserver-loadtest), started-<n> (the settings of each start), begun (when the load began), load-takes
# (seconds, or it goes on until the test ends it), outcome (of the load, instead of a normal end), boot, health, left (what can't be
# removed), calls, and what the test wants: unreachable, slow-login (seconds), refuses (start), refuses-check, no-logins, db-down, no-answer (a row
# is written, but psql hears nothing), forget-db and forget-garage (writes that are lost).
FAKES = {
    "ssh": r'''
[ ! -e unreachable ] || { echo "ssh: connect to host homeserver port 22: Connection timed out" >&2; exit 255; }
command=${!#}
told_to_stop() {
  [ "$(cat unit)" != active ] || [ -e outcome ] || echo '"outcome": "stopped", "why": "it was told to stop"' >outcome
  echo inactive >unit
}
id() { printf '20261228t174640-%04d' "$(ls started-* 2>/dev/null | wc -l)"; }
case $command in
  *boot_id) [ ! -e slow-login ] || sleep "$(cat slow-login)"; cat boot ;;
  *"loadtest check") [ ! -e refuses-check ] || { cat refuses-check; exit 1; }; cat >checked ;;
  *"loadtest start")
    [ ! -e refuses ] || { cat refuses; exit 1; }
    cat >"started-$(($(ls started-* 2>/dev/null | wc -l) + 1))"
    rm -f begun
    echo active >unit
    # Last, because a test may wait for it.
    echo start >>calls ;;
  *overload.json) [ ! -e no-logins ] && sed "s/ID/$(id)/" logins ;;
  *overload-begin) date +%s%N >begun ;;
  *is-active*)
    if [ -e load-takes ] && [ -e begun ] && [ $(($(date +%s%N) - $(cat begun))) -ge "$(cat load-takes)000000000" ]; then echo inactive >unit; fi
    cat unit; [ "$(cat unit)" = active ] ;;
  "systemctl stop --no-block homeserver-loadtest") told_to_stop; echo told >>calls ;;
  "systemctl stop homeserver-loadtest") told_to_stop; echo end >>calls ;;
  *"loadtest stop")
    echo inactive >unit; echo stop >>calls
    if [ -e left ]; then cat left; exit 1; fi
    rm -f rows/* objects/*; echo "Nothing that the load tests created is left." ;;
  "homeserver-health check --json") cat health ;;
  cat*results*)
    [ -e begun ] || exit 1
    outcome=$(cat outcome 2>/dev/null || echo '"outcome": "finished", "why": ""')
    echo "{\"id\": \"$(id)\", $outcome, \"written\": 1000000000, \"left_behind\": {}, \"results\": {\"overload\": {\"noticed\": {\"db: too many clients\": 3}}}}" ;;
  rm*results*) ;;
  *) echo "$command" >>misused ;;
esac''',
    "psql": r'''
if [ "$PGUSER $PGPASSWORD" = "loadtest_load load-password" ]; then
  echo "${!#}" >>connections
  sleep 0.2
  [ ! -e connections-refused ] || { echo 'psql: error: FATAL:  sorry, too many clients already' >&2; exit 2; }
  exit 0
fi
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
shopt -s extglob
number=0 user= url= output= data=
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
    "user = "*)
      user=$value
      [[ $value = GK@(check:check|load:load)-secret ]] || echo "curl $line" >>misused ;;
    "url = "*) transfer; url=$value ;;
    "output = "*) output=$value ;;
    "data-binary = "*) data=$value ;;
    # Only the load does that, one object for each curl.
    "upload-file = "*) wc -c <"$value" >>uploads; echo "200 0 0"; exit ;;
  esac
  [ "$user" != GKload:load-secret ] || [ -z "$output" ] || { echo "$url" >>downloads; echo "200 0 0"; exit; }
done
for n in $(cat forget-garage 2>/dev/null); do rm -f "objects/$n"; done
transfer''',
}


class Server:
    def __init__(self, root):
        self.root = root
        for folder in ("bin", "rows", "objects"):
            (root / folder).mkdir(parents=True)
        for name, script in FAKES.items():
            (root / "bin" / name).write_text(f'#!/bin/bash\ncd "$SERVER"\n{script}\n')
            (root / "bin" / name).chmod(0o755)
        self.set("unit", "inactive\n")
        self.set("boot", "b0070001\n")
        self.set("health", json.dumps(HEALTHY))
        self.set("logins", json.dumps({"id": "ID", "check": logins("check"), "load": logins("load")}))
        self.sessions = root / "sessions"
        self.folder = self.sessions / FIRST
        self.results = root / "docs"
        self.settings = {
            "version": "abc1234", "server": "root@homeserver", "sessions": str(self.sessions), "results": str(self.results),
            "psql": str(root / "bin/psql"), "limits": {"login_s": 10, "recovery_s": 300},
            "probe_every_s": 0.2, "write_every_s": 0.1, "prepare_s": 5, "begin_s": 20, "recovery_wait_s": 15,
            "loadtest": {"tests": ["db"], "ignore": [], "max_minutes": 120, "limits": {"temperature_c": 85}},
            "overloads": {"practice": {"seconds": 5, "minutes": 5}},
        }
        self.running = None

    def set(self, name, content="yes"):
        (self.root / name).write_text(content)

    def clear(self, name):
        (self.root / name).unlink()

    def lines(self, name):
        path = self.root / name
        return path.read_text().splitlines() if path.exists() else []

    def calls(self):
        return self.lines("calls")

    def command(self, *arguments):
        return {"args": [sys.executable, "-B", str(PROGRAM), *map(str, arguments)], "text": True,
                "env": os.environ | {"PATH": f"{self.root / 'bin'}:{os.environ['PATH']}", "SERVER": str(self.root)}}

    def refused(self):
        """A session that doesn't start. Why."""
        run = subprocess.run(**self.command("run"), input=json.dumps(self.settings), capture_output=True, check=False, timeout=60)
        assert run.returncode == 4, run.stdout + run.stderr
        return run.stderr

    def begin(self):
        """Start a session, and wait until the first load is on."""
        self.running = subprocess.Popen(
            **self.command("run"), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.running.stdin.write(json.dumps(self.settings))
        self.running.stdin.close()
        self.until("the load is on", lambda: (self.root / "begun").exists() or self.running.poll() is not None)

    def until(self, what, condition, seconds=20):
        end = time.monotonic() + seconds
        while not condition():
            assert time.monotonic() < end, f"not within {seconds} s: {what}"
            time.sleep(0.05)

    def writes(self, service, answer="confirmed"):
        """The numbers of the writes on record that got this answer."""
        path = self.folder / f"writes-{service}.jsonl"
        return [record["n"] for record in map(json.loads, path.read_text().splitlines()) if record.get("answer") == answer]

    def more_writes(self, count=2):
        """Wait until both services have confirmed so many more."""
        before = {service: len(self.writes(service)) for service in ("db", "garage")}
        self.until("more confirmed writes", lambda: all(len(self.writes(s)) >= n + count for s, n in before.items()))

    def finish(self):
        """Wait for the end of the session. The verdict on the first overload."""
        self.output = self.running.stdout.read()
        self.status = self.running.wait(timeout=60)
        return self.verdict()

    def verdict(self):
        assert not self.lines("misused")
        return json.loads((self.folder / "verdict.json").read_text())

    def end(self):
        """The load on the server is over."""
        self.set("unit", "deactivating\n")
        return self.finish()

    def session(self):
        """A session from beginning to end. The verdict on the first overload."""
        self.begin()
        return self.finish()

    def stop(self, seconds=5):
        return subprocess.run(**self.command("stop", self.sessions, "root@homeserver", seconds), capture_output=True, check=False, timeout=60)
