"""roles/database/files/unused-settings.sql, asked of a real PostgreSQL.

The query says what a server hasn't taken over from its config files. The role
applies that, and verify fails on it.
"""

import os
import shutil
import subprocess
import time

import pytest
from render import REPO

QUERY = REPO / "roles/database/files/unused-settings.sql"
SETTINGS = "max_connections = 30\nshared_buffers = 16MB\narchive_timeout = 15min\nwork_mem = 4MB\n"


class Server:
    """A scratch cluster with Debian's layout: the config outside the data directory, with a conf.d."""

    def __init__(self, bin_dir, root):
        self.bin, self.root = bin_dir, root
        self.conf = root / "etc"
        self.settings = self.conf / "conf.d/10-test.conf"
        self.run("initdb", "--pgdata", root / "data", "--username", "postgres", "--no-sync")
        (self.conf / "conf.d").mkdir(parents=True)
        self.reset_files()
        self.run("pg_ctl", "start", "-w", "-D", root / "data", "-l", root / "log",
                 "-o", f"-c config_file={self.conf}/postgresql.conf")

    def reset_files(self):
        shutil.rmtree(self.conf / "conf.d")
        (self.conf / "conf.d").mkdir()
        (self.conf / "postgresql.conf").write_text(
            f"data_directory = '{self.root}/data'\nhba_file = '{self.conf}/pg_hba.conf'\n"
            f"ident_file = '{self.conf}/pg_ident.conf'\nlisten_addresses = ''\nfsync = off\n"
            f"unix_socket_directories = '{self.root}'\ninclude_dir = 'conf.d'\n")
        (self.conf / "pg_hba.conf").write_text("local all all trust\n")
        (self.conf / "pg_ident.conf").write_text("")
        self.settings.write_text(SETTINGS)
        (self.root / "data/postgresql.auto.conf").write_text("")

    def run(self, command, *args, **options):
        result = subprocess.run([self.bin / command, *args], text=True, check=False,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **options)
        assert result.returncode == 0, result.stdout
        return result.stdout

    def psql(self, query, **env):
        return self.run("psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-h", self.root, "-U", "postgres",
                        input=query, env=os.environ | env).strip()

    def unused(self):
        """What the query answers, asked as verify does: in a session that can't write."""
        return self.psql(QUERY.read_text(), PGOPTIONS="-c default_transaction_read_only=on").splitlines()

    def reload(self):
        before = self.psql("select pg_conf_load_time()")
        self.psql("select pg_reload_conf()")
        for _ in range(200):
            if self.psql("select pg_conf_load_time()") != before:
                return
            time.sleep(0.05)
        pytest.fail("PostgreSQL didn't reload its config")

    def next_second(self):
        """PostgreSQL gives the time of a file's change in whole seconds."""
        time.sleep(1.05 - time.time() % 1)  # a file can get a slightly older time


@pytest.fixture(scope="module")
def cluster(tool, tmp_path_factory):
    server = Server(tool("postgres").parent, tmp_path_factory.mktemp("pg"))
    yield server
    server.run("pg_ctl", "stop", "-w", "-m", "fast", "-D", server.root / "data")


@pytest.fixture
def server(cluster):
    """The running server, on the settings above."""
    cluster.reset_files()
    cluster.reload()
    cluster.next_second()
    assert cluster.unused() == []
    return cluster


def edit(server, old, new):
    content = server.settings.read_text()
    assert old in content
    server.settings.write_text(content.replace(old, new))


def test_a_changed_setting_is_unused_until_a_reload(server):
    edit(server, "archive_timeout = 15min", "archive_timeout = 5min")
    assert server.unused() == [f"reload|{server.settings} changed"]
    server.reload()
    assert server.unused() == []


def test_a_setting_that_needs_a_restart_stays_unused_after_a_reload(server):
    edit(server, "max_connections = 30", "max_connections = 25")
    server.reload()
    [unused] = server.unused()
    assert unused.startswith(f"restart|{server.settings} line 1: max_connections: ")


def test_the_same_values_written_differently_are_in_use_after_a_reload(server):
    edit(server, "max_connections = 30", "max_connections = '30'")
    edit(server, "shared_buffers = 16MB", "shared_buffers = 16384kB")
    server.reload()
    assert server.unused() == []


def test_only_the_last_value_of_a_setting_counts(server):
    edit(server, "max_connections = 30", "max_connections = 25\nmax_connections = 30")
    server.reload()
    assert server.unused() == []


def test_a_new_or_removed_file_is_unused_until_a_reload(server):
    extra = server.conf / "conf.d/20-test.conf"
    extra.write_text("archive_timeout = 5min\n")
    assert f"reload|{extra} changed" in server.unused()
    server.reload()
    server.next_second()
    extra.unlink()
    assert server.unused() == [f"reload|{extra.parent} changed"]


def test_a_removed_setting_that_needs_a_restart_is_still_in_use(server):
    edit(server, "max_connections = 30\n", "")
    server.reload()
    [unused] = server.unused()
    assert unused.startswith("restart|")
    assert "max_connections" in unused


@pytest.mark.parametrize("line", ["work_mem = lots", "no_such_setting = 1", "work_mem = 4MB 5MB"])
def test_an_invalid_setting_is_not_in_use(server, line):
    (server.conf / "conf.d/20-test.conf").write_text(f"{line}\n")
    assert any("20-test.conf" in unused and not unused.startswith("reload|") for unused in server.unused())


def test_changed_login_rules_are_unused_until_a_reload(server):
    (server.conf / "pg_hba.conf").write_text("local all all trust\nhost all all ::1/128 reject\n")
    assert server.unused() == [f"reload|{server.conf}/pg_hba.conf changed"]
    server.reload()
    assert server.unused() == []


def test_invalid_login_rules_are_reported(server):
    (server.conf / "pg_hba.conf").write_text("local all all trust\nhost all all 10.77.0.0/99 reject\n")
    invalid = [unused for unused in server.unused() if unused.startswith("invalid|")]
    assert len(invalid) == 1
    assert invalid[0].startswith(f"invalid|{server.conf}/pg_hba.conf line 2: ")


def test_alter_system_is_unused_until_a_reload(server):
    server.psql("alter system set archive_timeout = '5min'")
    assert server.unused() == [f"reload|{server.root}/data/postgresql.auto.conf changed"]
    server.reload()
    assert server.unused() == []
