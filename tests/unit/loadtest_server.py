"""A server for the unit tests of roles/loadtest/files/homeserver-loadtest, the program that runs a load test.

`incus` is a fake with containers, databases and logins in files, and `measure` plays
recorded measurements. The program is started as systemd does it: `loadtest run`, and
`loadtest clean-up` after it, however it ended. tests/integration/loadtest does it with
the real ones.
"""

import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from render import REPO

PROGRAM = REPO / "roles/loadtest/files/homeserver-loadtest"
GIB = 1024**3

# What an idle laptop measures.
CALM = {
    "at": 1000.0, "cpu_temp_c": 57.5, "cpu_busy": 0.05, "disk_busy": 0.07, "memory_waiting": 0.0,
    "disk_written": 5 * GIB, "disk_free": 420 * GIB, "memory_available": 2 * GIB,
    "ssh_login_s": 0.7, "ssh_login_at": 990.0, "ssh_silent_s": 3.0,
}

# Files in $SERVER: containers/<name> (its user.loadtest), databases/<name> (owner), logins/<name> (comment), throughput (clients
# and transactions/s), unit (state of homeserver-loadtest), and what the test wants: fail or hang (the call that contains this
# text), slow-launch, down (Postgres refuses the first connection), no-drop, clock and backup (in the db container), connections.
INCUS = r'''
cd "$SERVER"
text=
case " $* " in *" psql "* | *pgpass*) text=$(cat) ;; esac
echo "$*" "${text//$'\n'/ }" >>calls
file() { if [ -e "$1" ]; then cat "$1"; else echo "$2"; fi; }
hang=$(file hang) fail=$(file fail)
asked() { [ -n "$1" ] && [[ "${*:2}" == *"$1"* ]]; }

sql() { # sql <statement>
  local name owner
  [[ $1 =~ loadtest_[a-z0-9_]+ ]] && name=${BASH_REMATCH[0]}
  owner=$(file "databases/$name")
  case $1 in
    "create role "*) [ ! -e "logins/$name" ] && : >"logins/$name" ;;
    "comment on role "*) [[ $1 =~ \ is\ \'(.*)\' ]] && printf %s "${BASH_REMATCH[1]}" >"logins/$name" ;;
    "create database "*) [[ $1 =~ owner\ \"([a-z0-9_]+)\" ]] && printf %s "${BASH_REMATCH[1]}" >"databases/$name" ;;
    "drop role "*)
      if [ -n "$owner" ]; then echo "ERROR: role cannot be dropped because some objects depend on it" >&2; return 1; fi
      rm "logins/$name" ;;
    "drop database "*) rm "databases/$name" ;;
    *"from pg_roles"*) [ ! -e "logins/$name" ] || echo "found $(cat "logins/$name")" ;;
    *"from pg_database"*) [ ! -e "databases/$name" ] || echo "found $owner" ;;
    *max_connections*) file connections 25 ;;
    *archive*) echo 0 ;;
  esac
}

if asked "$hang" "$*" "$text"; then
  touch hanging
  [ "$1" = launch ] || sleep 60
fi
if asked "$fail" "$*" "$text"; then echo "fake failure" >&2; exit 1; fi

case $1 in
  launch)
    [[ $* =~ user.loadtest=([^ ]+) ]]
    printf %s "${BASH_REMATCH[1]}" >"containers/$3"
    if [ -e slow-launch ]; then # Incus goes on alone, and shows the container only at the end.
      mv "containers/$3" creating
      echo "$3" >creating-name
    fi
    [ "$hang" != launch ] || sleep 60 ;;
  list)
    separator="["
    for path in containers/*; do
      printf '%s{"name": "%s", "config": {"user.loadtest": "%s"}}' "$separator" "${path#*/}" "$(cat "$path")"
      separator=", "
    done
    echo "]" ;;
  delete) rm "containers/$3" ;;
  operation)
    if [ -e creating ]; then
      printf '[{"description": "Creating instance", "resources": {"instances": ["/1.0/instances/%s"]}}]' "$(cat creating-name)"
      mv creating "containers/$(cat creating-name)"
    else
      echo "[]"
    fi ;;
  exec)
    [ -e "containers/$2" ] || { echo "Error: Instance not found" >&2; exit 1; }
    case $* in
      *" psql "*)
        if [ -e down ]; then
          # Up again when it's asked the second time.
          rm down
          echo "psql: error: connection to server failed: Connection refused" >&2
          exit 1
        fi
        if [ -e no-drop ] && [[ $text == drop* ]]; then echo "ERROR: no" >&2; exit 1; fi
        text=${text//$'\n'/ }
        while [ -n "$text" ]; do
          statement=${text%%;*}
          [[ $text == *";"* ]] && text=${text#*;} || text=
          sql "${statement#"${statement%%[! ]*}"}" || exit 1
        done ;;
      *" date "*) file clock 12:00 ;;
      *" systemctl "*) file backup inactive ;;
      *--client=*)
        [[ $* =~ --client=([0-9]+) ]]
        tps=$(sed -n "s/^${BASH_REMATCH[1]} //p" throughput)
        # Three reads and one write, as pgbench logs them: client, number, microseconds, script, time.
        printf '%s\n' "number of transactions actually processed: 4" "tps = $tps (without initial connection time)" \
          "0 1 1000 0 1798480734 378178" "0 2 2000 0 1798480734 384932" "0 3 3000 0 1798480734 385473" "0 4 40000 1 1798480734 385473" ;;
    esac ;;
esac
'''
MEASURE = r'''
import os, sys, time
from pathlib import Path
lines = (Path(os.environ["SERVER"]) / "measurements").read_text().splitlines()
if "--once" in sys.argv:
    lines = lines[:1]
for line in lines:
    print(line, flush=True)
    time.sleep(0.05)
for _ in [] if "--once" in sys.argv or (Path(os.environ["SERVER"]) / "measure-ends").exists() else range(1000):
    time.sleep(0.05)
    if not (Path(os.environ["SERVER"]) / "measure-hangs").exists():
        print(lines[-1], flush=True)
'''


class Server:
    def __init__(self, root):
        self.root = root
        for d in ("bin", "containers", "databases", "logins"):
            (root / d).mkdir(parents=True)
        shutil.copytree(PROGRAM, root / "program", ignore=shutil.ignore_patterns("__pycache__"))
        (root / "program/measure").write_text(f"#!{sys.executable} -S\n{MEASURE}")
        (root / "bin/incus").write_text(f"#!/bin/bash\n{INCUS}")
        (root / "bin/incus").chmod(0o755)
        for name, script in {
            "systemctl": 'echo "$*" >>"$SERVER/systemctl-calls"; '
                         'case $1 in is-active) cat "$SERVER/unit" 2>/dev/null || echo inactive ;; stop) rm "$SERVER/unit" ;; esac',
            "systemd-run": 'printf "%s\\n" "$@" >"$SERVER/systemd-run-calls"',
        }.items():
            (root / "bin" / name).write_text(f"#!/bin/sh\n{script}\n")
            (root / "bin" / name).chmod(0o755)
        # What was there before the test, also with names like its own.
        for path, content in {
            "containers/db": "", "containers/garage": "", "containers/loadtest-mine": "",
            "databases/app": "app", "databases/loadtest_mine": "app", "logins/app": "", "logins/loadtest_mine": "",
        }.items():
            (root / path).write_text(content)
        self.before = self.things()
        self.throughput({1: 100, 2: 190, 3: 260, 4: 300, 6: 310, 8: 305, 12: 306})
        self.measure(CALM)
        self.settings = {
            "tests": ["db"], "version": "abc1234", "ignore": [], "during_backup": False, "max_minutes": 60,
            "require_temperature": True, "step_seconds": 1, "gain": 0.1,
            "limits": {
                "temperature_c": 85, "written_gb": 100, "disk_free_gib": 20, "memory_available_mib": 256,
                "ssh_login_s": 5, "ssh_silent_s": 120, "measurement_s": 30,
            },
            "backup": {"container": "db", "service": "pgbackrest-backup.service", "time": "02:30", "minutes": 60},
            "container": {"image": "images:ubuntu/26.04", "memory": "256MiB"},
            "db": {"container": "db", "address": "10.77.0.20", "port": 5432, "scale": 1, "reads_per_write": 3,
                   "clients": [1, 2]},
        }

    def all_loads(self):
        self.settings["db"]["clients"] = [1, 2, 3, 4, 6, 8, 12]

    def set(self, name, content="yes"):
        (self.root / name).write_text(content)

    def clear(self, name):
        (self.root / name).unlink()

    def throughput(self, by_clients):
        self.set("throughput", "".join(f"{clients} {tps}\n" for clients, tps in by_clients.items()))

    def measure(self, *measurements):
        self.set("measurements", "".join(json.dumps(m) + "\n" for m in measurements))

    def things(self):
        """Everything a test could create or damage."""
        return {f"{d}/{p.name}": p.read_text() for d in ("containers", "databases", "logins") for p in (self.root / d).iterdir()}

    def calls(self):
        path = self.root / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def command(self, *arguments, **env):
        return {
            "args": [sys.executable, "-B", str(self.root / "program/loadtest"), *arguments],
            "env": os.environ | {"PATH": f"{self.root / 'bin'}:{os.environ['PATH']}", "SERVER": str(self.root),
                                 "LOADTEST_ROOT": str(self.root), "LOADTEST_PATIENCE": "1"} | env,
            "text": True,
        }

    def call(self, *arguments, **env):
        return subprocess.run(
            **self.command(*arguments, **env), input=json.dumps(self.settings), check=False, timeout=60,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def run(self, when_hanging=None, result="success"):
        """What systemd does: run the test, send it a signal while it hangs if asked to, and clean up. The results."""
        self.begin(until_it_hangs=when_hanging)
        return self.finish(when_hanging, result)

    def begin(self, until_it_hangs=False):
        started = self.call("start")
        assert started.returncode == 0, started.stdout
        self.running = subprocess.Popen(**self.command("run"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        until = time.monotonic() + 30
        while until_it_hangs and not (self.root / "hanging").exists():
            assert time.monotonic() < until, "it doesn't come to that"
            time.sleep(0.02)

    def finish(self, number=None, result="success", clean_up=True):
        if number:
            self.running.send_signal(number)
        self.output, _ = self.running.communicate(timeout=60)
        for name in ("hang", "hanging", "fail"):
            (self.root / name).unlink(missing_ok=True)
        if not clean_up:
            return None
        self.cleaned_up = self.call("clean-up", SERVICE_RESULT=result)
        self.output += self.cleaned_up.stdout
        return self.results()

    def results(self):
        found = sorted((self.root / "var/lib/homeserver-loadtest/results").glob("*.json"))
        assert len(found) == 1, self.output
        self.report = found[0].with_suffix(".md").read_text()
        return json.loads(found[0].read_text())


def together(root, cases, run):
    """run(server, case) for each case, four at a time, each with a server of its own. The results, in order."""
    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(lambda numbered: run(Server(root / str(numbered[0])), numbered[1]), enumerate(cases)))
