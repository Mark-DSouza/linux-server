"""A server for the unit tests of roles/loadtest/files/homeserver-loadtest, the program that runs a load test.

`incus` is a fake with containers, databases, logins, buckets and keys in files, S3 is a
server in this process that doesn't check signatures, and `measure` plays recorded measurements. The program is started as systemd does it: `loadtest run`, and
`loadtest clean-up` after it, however it ended. What WSL does for a test is a file
wsl-<what>, with an answer on each line. tests/integration/loadtest does it with the real ones.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from render import REPO

PROGRAM = REPO / "roles/loadtest/files/homeserver-loadtest"
GIB = 1024**3

# What an idle laptop measures.
CALM = {
    "at": 1000.0, "cpu_temp_c": 57.5, "cpu_busy": 0.05, "disk_busy": 0.07, "memory_waiting": 0.0,
    "disk_written": 5 * GIB, "disk_free": 420 * GIB, "memory_available": 2 * GIB,
    "ssh_login_s": 0.7, "ssh_login_at": 990.0, "ssh_silent_s": 3.0,
}

# Files in $SERVER: containers/<name> (its user.loadtest), databases/<name> (owner), logins/<name> (comment), keys/<id> (name),
# buckets/<name> (its key), objects/<bucket>_<name>, throughput (clients or connections, and work per second), unit (state of homeserver-loadtest), and what the test wants: fail or hang (the call that contains this
# text), slow-launch, down (Postgres refuses the first connection), no-drop, clock and backup (in the db container), connections,
# container-total (how many containers fit in it), container-uses (bytes of the server's memory that each new container takes),
# load-takes and backup-takes (seconds), day (in the db container), backups (what pgbackrest info prints) and backups-after (the same
# after the next backup), backup-fails (once for each line), no-begin (WSL doesn't say that an overload
# may begin), pool-free (bytes), quota (how many times a container gets more disk space), errors and
# errors-during-backup (requests that garage refuses), cut-off (S3 breaks off in the middle of so many answers). The file loads gets a line when a load or a backup begins and when it ends.
INCUS = r'''
cd "$SERVER"
text=
case " $* " in *" psql "* | *pgpass* | *" - "* | *"cat >"*) text=$(cat) ;; esac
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

field() { [[ $text =~ \"$1\":\ \"([^\"]*)\" ]] && echo "${BASH_REMATCH[1]}"; }
not_found() { echo "Error: $1 (404): not found" >&2; exit 1; }
garage() { # garage <endpoint>
  local id name used
  case $1 in
    ImportKey) field name >"keys/$(field accessKeyId)" ;;
    CreateBucket) field accessKeyId >"buckets/$(field globalAlias)" ;;
    GetBucketInfo)
      name=$(field globalAlias)
      [ -e "buckets/$name" ] || not_found NoSuchBucket
      id=$(cat "buckets/$name")
      echo "{\"id\": \"id-of-$name\", \"keys\": [{\"accessKeyId\": \"$id\", \"name\": \"$(file "keys/$id")\"}]}" ;;
    DeleteBucket)
      name=$(field id)
      name=${name#id-of-}
      if [ -e no-drop ] || compgen -G "objects/${name}_*" >/dev/null; then echo "Error: BucketNotEmpty (409)" >&2; exit 1; fi
      rm "buckets/$name"
      echo null ;;
    GetKeyInfo)
      id=$(field id)
      [ -e "keys/$id" ] || not_found NoSuchAccessKey
      used=$(grep -lx "$id" buckets/* | sed 's/.*/{"id": "&"}/' | paste -sd ,)
      echo "{\"name\": \"$(cat "keys/$id")\", \"secretAccessKey\": \"secret\", \"buckets\": [$used]}" ;;
    DeleteKey) rm "keys/$(field id)"; echo null ;;
  esac
}

load() { # load <name>
  echo "begin $1" >>loads
  if [ "$1" = backup ]; then sleep "$(file backup-takes 0)"; else sleep "$(file load-takes 0)"; fi
  echo "end $1" >>loads
}

if asked "$hang" "$*" "$text"; then
  touch hanging
  [ "$1" = launch ] || sleep 60
fi
if asked "$fail" "$*" "$text"; then echo "fake failure" >&2; exit 1; fi

case $1 in
  launch)
    fits=$(file container-total)
    if [ -n "$fits" ] && [ "$(ls containers | wc -l)" -ge "$fits" ]; then
      echo 'Error: Failed instance creation: Reached maximum aggregate value "2022MiB" for "limits.memory" in project "default"' >&2
      exit 1
    fi
    mkdir -p "sys/fs/cgroup/lxc.payload.$3"
    printf '%s\n' "anon 20971520" "file 73400320" "kernel 10485760" "shmem 1048576" >"sys/fs/cgroup/lxc.payload.$3/memory.stat"
    [[ $* =~ user.loadtest=([^ ]+) ]]
    printf %s "${BASH_REMATCH[1]}" >"containers/$3"
    if [ -e slow-launch ]; then # Incus goes on alone, and shows the container only at the end.
      mv "containers/$3" creating
      echo "$3" >creating-name
    fi
    echo "$3" >launched
    [ "$hang" != launch ] || sleep 60 ;;
  list)
    separator="["
    for path in containers/*; do
      printf '%s{"name": "%s", "status": "Running", "config": {"user.loadtest": "%s"}, "expanded_config": {"limits.memory": "256MiB"}}' \
        "$separator" "${path#*/}" "$(cat "$path")"
      separator=", "
    done
    echo "]" ;;
  delete) rm "containers/$3" ;;
  operation)
    creating='{"description": "Creating instance", "status_code": %s, "resources": {"instances": ["/1.0/instances/%s"]}}'
    if [ -e creating ]; then
      printf "[$creating]" 103 "$(cat creating-name)"
      mv creating "containers/$(cat creating-name)"
    elif [ -e launched ]; then # Incus lists it for a few seconds after its end.
      printf "[$creating]" 200 "$(cat launched)"
    else
      echo "[]"
    fi ;;
  exec)
    [ -e "containers/$2" ] || { echo "Error: Instance not found" >&2; exit 1; }
    case $* in
      *" garage json-api "*) garage "$6" ;;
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
      *" date "*) echo "$(file clock 12:00) $(file day Wed)" ;;
      *" pgbackrest "*" info") cat backups ;;
      *"systemctl start pgbackrest-backup.service"*)
        [ ! -e errors-during-backup ] || mv errors-during-backup errors
        load backup
        if [ -s backup-fails ]; then
          sed -i 1d backup-fails
          echo "Job for pgbackrest-backup.service failed" >&2
          exit 1
        fi
        mv backups-after backups ;;
      *"journalctl --unit=pgbackrest-backup.service"*) echo "P00  ERROR: [082]: WAL segment was not archived before the 60000ms timeout" ;;
      *is-system-running*) ;;
      *"timeout "*"/root/load"*)
        load hog
        # The first ones lose their whole container.
        if [ "$(file dying 0)" -gt 0 ]; then
          echo $(($(cat dying) - 1)) >dying
          rm "containers/$2"
          exit 137
        fi ;;
      *" df "*) cat pool-free ;;
      *fallocate*)
        [[ $* =~ --length\ ([0-9]+)GiB ]]
        if [ "$(file quota 1000)" -eq 0 ]; then echo "fallocate: fallocate failed: Disk quota exceeded" >&2; exit 1; fi
        echo $(($(file quota 1000) - 1)) >quota
        echo $(($(cat pool-free) - (BASH_REMATCH[1] << 30))) >pool-free ;;
      *" systemctl "*) file backup inactive ;;
      *--connections=*)
        [[ $* =~ " "(upload|download)" " ]] && load "${BASH_REMATCH[1]}"
        [[ $* =~ --connections=([0-9]+) ]]
        # In 2 seconds. The times are in microseconds.
        echo "result $((2 * $(sed -n "s/^${BASH_REMATCH[1]} //p" throughput))) 2000000 20000 35000 $(file errors 0)" ;;
      *" sysbench "*)
        [[ $* =~ --threads=([0-9]+) ]]
        echo "    events per second:   $((100 * BASH_REMATCH[1])).50"
        echo "20480.00 MiB transferred ($((1000 * BASH_REMATCH[1])).00 MiB/sec)" ;;
      *nproc*) echo 4 ;;
      *" fio "*)
        # The pool does half of what the host does, in 2 seconds.
        [[ $* == *pool-disk* ]] && n=100 || n=200
        [[ $* =~ --rw=(rand)?(read|write)\ .*--bs=([0-9]+)k ]]
        echo "fio: this is a note"
        printf '{"jobs": [{"%s": {"io_bytes": %s, "total_ios": %s, "runtime": 2000, "clat_ns": {"mean": 11000000, "percentile": {"95.000000": 25000000}}}}]}\n' \
          "${BASH_REMATCH[2]}" $((n * BASH_REMATCH[3] * 1024)) "$n" ;;
      *--client=*)
        load db
        [[ $* =~ --client=([0-9]+) ]]
        tps=$(sed -n "s/^${BASH_REMATCH[1]} //p" throughput)
        # Three reads and one write, as pgbench logs them: client, number, microseconds, script, time.
        printf '%s\n' "number of transactions actually processed: 4" "tps = $tps (without initial connection time)" \
          "0 1 1000 0 1798480734 378178" "0 2 2000 0 1798480734 384932" "0 3 3000 0 1798480734 385473" "0 4 40000 1 1798480734 385473" ;;
    esac ;;
esac
'''
MEASURE = r'''
import json, os, sys, time
from pathlib import Path
lines = (Path(os.environ["SERVER"]) / "measurements").read_text().splitlines()
if "--once" in sys.argv:
    lines = lines[:1]
for line in lines:
    print(line, flush=True)
    time.sleep(0.05)
for _ in [] if "--once" in sys.argv or (Path(os.environ["SERVER"]) / "measure-ends").exists() else range(1000):
    time.sleep(0.05)
    if (Path(os.environ["SERVER"]) / "container-uses").exists():
        # db, garage and loadtest-mine were there before.
        new = len(os.listdir(Path(os.environ["SERVER"]) / "containers")) - 3
        last = json.loads(lines[-1])
        last["memory_available"] -= new * int((Path(os.environ["SERVER"]) / "container-uses").read_text())
        print(json.dumps(last), flush=True)
    elif not (Path(os.environ["SERVER"]) / "measure-hangs").exists():
        print(lines[-1], flush=True)
    # WSL, for an overload.
    if (Path(os.environ["SERVER"]) / "run/homeserver-loadtest/overload.json").exists() and not (Path(os.environ["SERVER"]) / "no-begin").exists():
        (Path(os.environ["SERVER"]) / "run/homeserver-loadtest/overload-begin").touch()
    # WSL, for Run.ask_wsl.
    wanted = Path(os.environ["SERVER"]) / "run/homeserver-loadtest/wsl-wanted"
    if wanted.exists():
        what, settings = wanted.read_text().split(maxsplit=1)
        answers = Path(os.environ["SERVER"]) / f"wsl-{what}"
        if answers.exists():
            # A line for each time that it's asked. The last one stays.
            answer, *more = answers.read_text().split("\n")
            answers.write_text("\n".join(more or [answer]))
            with (Path(os.environ["SERVER"]) / "wsl-asked").open("a") as asked:
                asked.write(f"{what} {settings}")
            wanted.unlink()
            new = wanted.with_name("wsl-answer.new")
            new.write_text(answer)
            new.replace(wanted.with_name("wsl-answer"))
'''


# Everything a test could create or damage.
THINGS = ("containers", "databases", "logins", "keys", "buckets", "objects")


class S3(BaseHTTPRequestHandler):
    """Objects in files. Lists them, and deletes several at once."""

    def _path(self):
        return self.server.objects / urlsplit(self.path).path.strip("/").replace("/", "_")

    def _answer(self, text=""):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(text.encode())

    def do_PUT(self):
        self._path().write_bytes(self.rfile.read(int(self.headers["Content-Length"])))
        self._answer()

    def do_GET(self):
        cut_off = self.server.objects.parent / "cut-off"
        if cut_off.exists() and (left := int(cut_off.read_text())):
            cut_off.write_text(str(left - 1))
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(b"<ListBucketResult")
            return
        bucket = f"{self._path().name}_"
        # A page of two, so that the clean-up has to ask again.
        names = sorted(p.name.removeprefix(bucket).replace("_", "/") for p in self.server.objects.glob(f"{bucket}*"))[:2]
        listed = "".join(f"<Contents><Key>{name}</Key></Contents>" for name in names)
        self._answer(f'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">{listed}</ListBucketResult>')

    def do_POST(self):
        for name in re.findall("<Key>(.*?)</Key>", self.rfile.read(int(self.headers["Content-Length"])).decode()):
            (self.server.objects / f"{self._path().name}_{name.replace('/', '_')}").unlink()
        self._answer()

    def log_message(self, *_):
        pass


class Server:
    def __init__(self, root):
        self.root = root
        for d in ("bin", *THINGS):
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
            "keys/GK01": "wsl", "keys/GK02": "loadtest-mine", "buckets/general": "GK01", "buckets/loadtest-mine": "GK02",
            "objects/general_mine": "mine", "objects/loadtest-mine_mine": "mine",
        }.items():
            (root / path).write_text(content)
        self.before = self.things()
        # Seconds for a clean-up. Lower for a test in which something can't be removed.
        self.patience = 30
        s3 = ThreadingHTTPServer(("127.0.0.1", 0), S3)
        s3.objects = root / "objects"
        threading.Thread(target=s3.serve_forever, daemon=True).start()
        self.throughput({1: 100, 2: 190, 3: 260, 4: 300, 6: 310, 8: 305, 12: 306})
        self.measure(CALM)
        self.settings = {
            "tests": ["db"], "version": "abc1234", "ignore": [], "during_backup": False, "max_minutes": 60,
            "require_temperature": True, "step_seconds": 1, "gain": 0.1,
            "limits": {
                "temperature_c": 85, "written_gb": 100, "disk_free_gib": 20, "memory_available_mib": 256,
                "ssh_login_s": 5, "ssh_silent_s": 120, "measurement_s": 30,
            },
            "backup": {"container": "db", "service": "pgbackrest-backup.service", "time": "02:30", "minutes": 60,
                       "full_day": "Sun", "stanza": "main", "load": True, "load_minutes": 15},
            "container": {"image": "images:ubuntu/26.04", "memory": "256MiB"},
            "host_seconds": 1,
            "wsl": {"mib": 64},
            "containers": {"memory_mib": 256, "memory_left_mib": 768, "launch_s": 120, "most": 5},
            "combined": {"seconds": 0, "clients": 4, "connections": 4},
            "disk": {"mib": 1},
            "db": {"container": "db", "address": "10.77.0.20", "port": 5432, "scale": 1, "reads_per_write": 3,
                   "clients": [1, 2]},
            "garage": {"container": "garage", "endpoint": f"http://127.0.0.1:{s3.server_port}", "region": "garage",
                       "connections": [1, 2], "small": {"kib": 1, "count": 3}, "large": {"kib": 2048, "count": 1}},
        }

    def all_loads(self):
        self.settings["db"]["clients"] = self.settings["garage"]["connections"] = [1, 2, 3, 4, 6, 8, 12]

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
        disk_files = (self.root / "var/lib/homeserver-loadtest").glob("disk-*")
        return {**self._things(), **{p.name: "" for p in disk_files}}

    def _things(self):
        return {f"{d}/{p.name}": p.read_bytes() for d in THINGS for p in (self.root / d).iterdir()}

    def calls(self):
        path = self.root / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def command(self, *arguments, **env):
        return {
            "args": [sys.executable, "-B", str(self.root / "program/loadtest"), *arguments],
            "env": os.environ | {"PATH": f"{self.root / 'bin'}:{os.environ['PATH']}", "SERVER": str(self.root),
                                 "LOADTEST_ROOT": str(self.root), "LOADTEST_PATIENCE": str(self.patience)} | env,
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
        self.until(lambda: not until_it_hangs or (self.root / "hanging").exists())

    def until(self, condition):
        until = time.monotonic() + 30
        while not condition():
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


def at_the_same_time(server):
    """Which loads were on together, in order."""
    groups, on = [], set()
    for line in (server.root / "loads").read_text().splitlines():
        what, load = line.split()
        if what == "begin":
            if not on:
                groups.append(set())
            on.add(load)
            groups[-1].add(load)
        else:
            on.remove(load)
    return groups
