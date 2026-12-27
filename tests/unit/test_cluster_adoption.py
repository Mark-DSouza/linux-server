"""roles/database/files/cluster.sh, cut off after every command it runs.

The commands it calls are fakes that do what the real ones do to the files, one
step at a time, so a run can also end halfway through pg_createcluster or rm.
tests/integration/database repeats the main cases with the real commands.
"""

import shutil
import signal
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest
from render import REPO

SCRIPT = (REPO / "roles/database/files/cluster.sh").read_text()

# What the role ran until December 2026. It moved the real data to main.adopt
# while it made the config, so a server can still have what it left behind.
OLD_SCRIPT = """
set -eu
data=$2/18/main
rm -rf "$PG_CLUSTER_CONF_ROOT/18/main"
if [ -e "$data/PG_VERSION" ] || [ -e "$data.adopt/PG_VERSION" ]; then
  [ -e "$data.adopt" ] || mv "$data" "$data.adopt"
  rm -rf "$data"
  pg_createcluster 18 main
  rm -rf "$data"
  mv "$data.adopt" "$data"
else
  pg_createcluster 18 main
fi
"""

FAKES = {
    # As in postgresql-common 290: it never overwrites a config or a cluster, writes
    # the config in several steps, and undoes its work if one fails.
    "pg_createcluster": """
        data=$DATA/18/main
        if [ "$1" = -d ]; then data=$2; shift 2; fi
        conf=$PG_CLUSTER_CONF_ROOT/$1/$2
        [ ! -e "$conf/postgresql.conf" ] || exit 1
        mkdir -p "$conf"
        [ ! -e "$data/PG_VERSION" ] || exit 1 # it wants the config in there
        mkdir -p "$data"
        [ -z "$(ls -A "$data")" ] || exit 1
        trap '[ $? = 0 ] || rm -rf "$data" "$conf"' EXIT
        [ ! -e "$DATA/initdb-is-slow" ] || sleep 1
        echo 18 >"$data/PG_VERSION"
        mkdir "$data/base"
        [ ! -e "$DATA/initdb-fails" ] || exit 1
        echo "a new cluster" >"$data/base/1"
        echo "a sample" >"$data/postgresql.conf"
        echo auto >"$conf/start.conf"
        mv "$data/postgresql.conf" "$conf/postgresql.conf"
        echo local >"$conf/pg_hba.conf"
        echo "hba_file = '$conf/pg_hba.conf'" >>"$conf/postgresql.conf"
        echo "data_directory = '$data'" >>"$conf/postgresql.conf"
        mkdir "$conf/conf.d"
    """,
    "rm": """
        shift
        for path; do
          [ -e "$path" ] || continue
          find "$path" -depth | while read -r file; do
            if [ -d "$file" ]; then rmdir "$file"; else unlink "$file"; fi
          done
        done
    """,
    # The tests don't run as root, so no other owners.
    "install": """
        for path; do :; done
        mkdir -p "$path"
    """,
    "systemctl": "",
    "pg_updateaptconfig": "",
}

# Run by bash before each script: kill them all just before command number $CUT.
CUT_OFF = """
set -T
trap 'printf . >>"$COUNT"; read -r done_so_far <"$COUNT" || [ "${#done_so_far}" -ne "$CUT" ] || kill -KILL 0' DEBUG
"""


def files(path):
    """Everything in a directory, by relative path; None if there is no such directory."""
    if not path.exists():
        return None
    return {str(p.relative_to(path)): p.read_text() if p.is_file() else None for p in path.rglob("*")}


def cluster(rows):
    return {"PG_VERSION": "18\n", "base": None, "base/1": rows}


REAL = cluster("the real rows\n")
USED = cluster("written since\n")


class Server:
    def __init__(self, root):
        self.root = root
        self.conf = root / "etc/postgresql/18/main"
        self.main = root / "data/18/main"
        self.adopt = root / "data/18/main.adopt"
        self.main.parent.mkdir(parents=True)
        self.conf.parents[1].mkdir(parents=True)

    def write(self, path, content):
        path.mkdir()
        for name, text in content.items():
            if text is None:
                (path / name).mkdir()
            else:
                (path / name).write_text(text)

    def copy(self, root):
        shutil.copytree(self.root, root)
        copy = object.__new__(Server)
        copy.__dict__ = {k: root / v.relative_to(self.root) for k, v in self.__dict__.items()}
        # The config has absolute paths.
        for path in root.glob("etc/**/postgresql.conf"):
            path.write_text(path.read_text().replace(f"{self.root}/", f"{root}/"))
        return copy

    def run(self, bin_, script=SCRIPT, cut=0, kill_after=None):
        """Run a script, cut off before command number `cut`. Returns its result; .cut says if it was.

        After `kill_after` seconds only the script is killed, not what it started.
        """
        count = self.root / "count"
        count.unlink(missing_ok=True)
        path = self.root.with_name(self.root.name + ".sh")
        path.write_text(script)
        env = {
            "PATH": f"{bin_}:/usr/bin:/bin", "BASH_ENV": str(bin_ / "cut-off"), "COUNT": str(count), "CUT": str(cut),
            "DATA": str(self.root / "data"), "PG_CLUSTER_CONF_ROOT": str(self.root / "etc/postgresql"),
        }
        # Not a pipe: reading it to the end would wait for what a killed script still runs.
        log = self.root.with_name(self.root.name + ".log")
        with log.open("w") as output:
            process = subprocess.Popen(["/bin/bash", path, "18", self.root / "data"], env=env,
                                       start_new_session=True, stdout=output, stderr=subprocess.STDOUT)
            try:
                process.wait(kill_after)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        result = subprocess.CompletedProcess(process.args, process.returncode, log.read_text())
        count.unlink(missing_ok=True)
        result.cut = result.returncode == -signal.SIGKILL
        return result

    def config(self):
        """The cluster's config, without this server's own directory in it."""
        return {k: v and v.replace(str(self.root), "") for k, v in (files(self.conf) or {}).items()}

    def clusters(self):
        return [files(self.main), files(self.adopt)]


@pytest.fixture(scope="session")
def bin_(tmp_path_factory):
    path = tmp_path_factory.mktemp("bin")
    for name, script in FAKES.items():
        (path / name).write_text(f"#!/bin/bash\nset -eu\n{script}\n")
        (path / name).chmod(0o755)
    (path / "cut-off").write_text(CUT_OFF)
    return path


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path / "server")


@pytest.fixture(scope="session")
def good_config(bin_, tmp_path_factory):
    """The config of a first build."""
    server = Server(tmp_path_factory.mktemp("first") / "server")
    result = server.run(bin_)
    assert (result.returncode, result.stdout.splitlines()[-1]) == (0, "created"), result.stdout
    assert files(server.main) == cluster("a new cluster\n")
    return server.config()


def cut_everywhere(server, bin_, tmp_path, script=SCRIPT):
    """A copy of the server for each command a run can be cut off at."""
    folder = tmp_path / f"cuts{len(list(tmp_path.glob('cuts*')))}"
    folder.mkdir()

    def cut_at(number):
        copy = server.copy(folder / str(number))
        return copy, copy.run(bin_, script, number).cut

    copies = []
    with ThreadPoolExecutor(4) as pool:
        for first in range(1, 1000, 8):
            batch = list(pool.map(cut_at, range(first, first + 8)))
            copies += [copy for copy, cut in batch if cut]
            if not batch[-1][1]:
                assert copies, "The run is never cut off"
                return copies
    raise AssertionError("The run never ends")


def assert_serves(server, data, good_config):
    assert files(server.main) == data
    assert files(server.adopt) is None
    assert server.config() == good_config


def assert_stops(server, bin_):
    before = files(server.root)
    result = server.run(bin_)
    assert result.returncode != 0
    assert f"{server.main} " in result.stdout and str(server.adopt) in result.stdout
    assert files(server.root) == before


def test_first_build_makes_a_cluster(good_config):
    assert "data_directory = '/data/18/main'" in good_config["postgresql.conf"]
    assert "hba_file = '/etc/postgresql/18/main/pg_hba.conf'" in good_config["postgresql.conf"]


def test_nothing_to_do_changes_nothing(server, bin_):
    server.run(bin_)
    before = files(server.root)
    result = server.run(bin_)
    assert (result.returncode, result.stdout) == (0, "unchanged\n")
    assert files(server.root) == before


def test_a_rebuild_adopts_the_cluster(server, bin_, good_config):
    server.write(server.main, REAL)
    result = server.run(bin_)
    assert (result.returncode, result.stdout.splitlines()[-1]) == (0, "adopted"), result.stdout
    assert_serves(server, REAL, good_config)
    assert {p.name for p in (server.root / "etc").iterdir()} == {"postgresql"}


def test_a_rebuild_cut_off_anywhere_is_finished_by_the_next_run(server, bin_, good_config, tmp_path):
    server.write(server.main, REAL)
    for cut in cut_everywhere(server, bin_, tmp_path):
        # It never moves the data, and there is no config unless it is complete.
        assert cut.clusters() == [REAL, None]
        assert cut.config() in ({}, good_config)
        result = cut.run(bin_)
        assert result.returncode == 0, result.stdout
        assert_serves(cut, REAL, good_config)


def test_a_failing_initdb_leaves_the_data_alone(server, bin_, good_config):
    server.write(server.main, REAL)
    (server.root / "data/initdb-fails").touch()
    assert server.run(bin_).returncode != 0
    assert server.clusters() == [REAL, None]
    assert server.config() == {}
    (server.root / "data/initdb-fails").unlink()
    assert server.run(bin_).returncode == 0
    assert_serves(server, REAL, good_config)


def test_a_rebuild_waits_for_what_an_interrupted_one_still_runs(server, bin_, good_config):
    server.write(server.main, REAL)
    (server.root / "data/initdb-is-slow").touch()
    # Kills only the script, as a lost connection can. pg_createcluster goes on.
    assert server.run(bin_, kill_after=0.5).cut
    result = server.run(bin_)
    assert result.returncode == 0, result.stdout
    assert_serves(server, REAL, good_config)


@pytest.fixture
def left_behind(server, bin_, tmp_path):
    """Every state in which the old script could leave a server with main.adopt."""
    server.write(server.main, REAL)
    states, seen = [], []
    for state in cut_everywhere(server, bin_, tmp_path, OLD_SCRIPT):
        content = [*state.clusters(), state.config()]
        if state.adopt.exists() and content not in seen:
            seen.append(content)
            states.append(state)
    return states


def test_what_the_old_script_left_is_finished_or_left_alone(left_behind, bin_, good_config, tmp_path):
    finished = 0
    for state in left_behind:
        if files(state.main):
            assert_stops(state, bin_)
            continue
        finished += 1
        for cut in cut_everywhere(state, bin_, tmp_path):
            assert REAL in cut.clusters()
            assert cut.run(bin_).returncode == 0
            assert_serves(cut, REAL, good_config)
        assert state.run(bin_).returncode == 0
        assert_serves(state, REAL, good_config)
    assert 0 < finished < len(left_behind)


@pytest.mark.parametrize("new_container", [False, True])
def test_a_newer_cluster_in_use_and_the_old_one_are_both_kept(server, bin_, good_config, new_container):
    server.run(bin_)
    shutil.rmtree(server.main)
    server.write(server.main, USED)
    server.write(server.adopt, REAL)
    if new_container:
        shutil.rmtree(server.conf)
    assert_stops(server, bin_)

    # What the message says to do when main.adopt has the data.
    server.main.rename(server.main.with_name("main.other"))
    server.adopt.rename(server.main)
    assert server.run(bin_).returncode == 0
    assert_serves(server, REAL, good_config)
    assert files(server.main.with_name("main.other")) == USED


def test_a_main_adopt_that_is_no_cluster_is_left_alone(server, bin_):
    server.write(server.adopt, {"base": None, "base/1": "the real rows\n"})
    assert_stops(server, bin_)
