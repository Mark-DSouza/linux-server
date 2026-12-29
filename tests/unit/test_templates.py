"""Every template, rendered with the real settings and made-up secrets.

A template's own test carries the mark `template` and gets the rendered file as
`rendered`. test_every_template_has_a_test fails for a template without one.
Shell scripts and systemd units also go through their linter, new ones included.
"""

import configparser
import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml
from render import REPO, secret, source, templates

template = pytest.mark.template
SCRIPTS = [t for t in templates() if re.match(r"#!.*\b(ba|da)?sh\b", source(t).read_text())]
UNITS = [t for t in templates() if t.endswith((".service.j2", ".timer.j2", ".socket.j2", ".mount.j2", ".path.j2"))]


def ini(path):
    """The sections of a systemd unit or another INI file."""
    parser = configparser.ConfigParser(interpolation=None, delimiters=["="])
    parser.optionxform = str
    parser.read_string(path.read_text())
    return {name: dict(parser[name]) for name in parser.sections()}


def settings(path, separator):
    """The settings of a file with one per line, without comments."""
    lines = [line for line in path.read_text().splitlines() if line and not line.startswith("#")]
    return dict(line.split(separator, 1) for line in lines)


def run(*command, **env):
    return subprocess.run(
        command, env=os.environ | env, text=True, check=False,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )


@pytest.fixture
def fake(tmp_path):
    """fake(name, script): put a fake command on the PATH it returns."""
    def fake(name, script):
        path = tmp_path / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!/bin/sh\n{script}\n")
        path.chmod(0o755)
        return f"{path.parent}:{os.environ['PATH']}"

    return fake


def test_every_template_has_a_test(tested_templates):
    missing = sorted(set(templates()) - tested_templates)
    assert not missing, f"Add a test marked @template(...) for {', '.join(missing)}"


@pytest.mark.parametrize("name", SCRIPTS)
def test_shell_script_passes_shellcheck(name, renderer):
    result = run("shellcheck", renderer.template(name))
    assert result.returncode == 0, result.stdout


def test_systemd_accepts_the_units(renderer, tool, tmp_path):
    """Together, in a root directory with systemd's own targets and a stand-in for each program."""
    # Only the targets: other packages' units would bring their own warnings.
    targets = tmp_path / "usr/lib/systemd/system"
    targets.mkdir(parents=True)
    for target in Path("/usr/lib/systemd/system").glob("*.target"):
        shutil.copy(target, targets, follow_symlinks=False)
    directory = tmp_path / "etc/systemd/system"
    directory.mkdir(parents=True)
    units = [shutil.copy(renderer.template(name), directory) for name in UNITS]
    drop_in = directory / "garage.service.d/restart.conf"
    drop_in.parent.mkdir()
    shutil.copy(renderer.template("incus/service-restart.conf.j2"), drop_in)
    for unit in units:
        for program in re.findall(r"^Exec\w+=[-+!@:]*(/\S+)", Path(unit).read_text(), re.MULTILINE):
            path = tmp_path / program.lstrip("/")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\n")
            path.chmod(0o755)
    result = run(tool("systemd-analyze"), "verify", "--man=no", f"--root={tmp_path}", *(Path(u).name for u in units))
    # An unknown or invalid setting is only a warning.
    assert (result.returncode, result.stdout) == (0, "")


# --- base ---

@template("base/homeserver-wifi-powersave-off.service.j2")
def test_wifi_power_saving_is_turned_off_when_the_interface_appears(rendered):
    unit = ini(rendered)
    device = "sys-subsystem-net-devices-wlp2s0.device"
    assert unit["Unit"]["BindsTo"] == device
    assert unit["Unit"]["After"].split() == [device, "netplan-wpa-wlp2s0.service"]
    assert unit["Service"]["ExecStart"] == "/usr/sbin/iw dev wlp2s0 set power_save off"
    assert unit["Install"]["WantedBy"] == device


@template("base/homeserver-watchdog.service.j2")
def test_watchdog_uses_the_chosen_driver_and_stays_on_during_a_shutdown(rendered):
    unit = ini(rendered)
    assert unit["Service"]["ExecStart"] == "/usr/local/sbin/homeserver-watchdog start softdog 180"
    assert unit["Service"]["ExecStop"] == "/usr/local/sbin/homeserver-watchdog stop"
    # Else it would be stopped at the start of a shutdown, and one that hangs would never end.
    assert unit["Unit"]["DefaultDependencies"] == "no"
    assert "Conflicts" not in unit["Unit"]
    # Loading a driver may hang, and a oneshot service has no time limit of its own.
    assert unit["Service"]["TimeoutStartSec"] == "60"


@template("base/homeserver-watchdog.timer.j2")
def test_watchdog_leaves_time_to_log_in_after_a_boot(rendered):
    unit = ini(rendered)
    assert unit["Timer"]["OnBootSec"] == "5min"
    assert unit["Install"]["WantedBy"] == "timers.target"


@template("base/netplan-ethernet.yaml.j2")
def test_ethernet_uses_dhcp_and_does_not_delay_boot(rendered, tool, tmp_path):
    config = tmp_path / "etc/netplan/90-homeserver-ethernet.yaml"
    config.parent.mkdir(parents=True)
    shutil.copy(rendered, config)
    # Prints the config as netplan understands it. Fails if it's invalid.
    result = run(tool("netplan"), "get", "--root-dir", str(tmp_path))
    assert result.returncode == 0, result.stdout
    assert yaml.safe_load(result.stdout) == {
        "network": {"version": 2, "ethernets": {"enp1s0": {"dhcp4": True, "optional": True}}},
    }


SSHD = {
    "PermitRootLogin": "prohibit-password",
    "PubkeyAuthentication": "yes",
    "PasswordAuthentication": "yes",
    "KbdInteractiveAuthentication": "no",
    "PermitEmptyPasswords": "no",
}


@template("base/sshd-homeserver.conf.j2")
def test_sshd_refuses_passwords_for_root_only(rendered):
    assert settings(rendered, " ") == SSHD


@template("base/sshd-homeserver.conf.j2")
def test_sshd_accepts_its_settings(rendered, tool):
    result = run(tool("sshd"), "-G", "-f", rendered)
    assert result.returncode == 0, result.stdout
    effective = dict(line.partition(" ")[::2] for line in result.stdout.splitlines())
    # Older versions print prohibit-password by its old name.
    if effective["permitrootlogin"] == "without-password":
        effective["permitrootlogin"] = "prohibit-password"
    assert {name: effective[name.lower()] for name in SSHD} == SSHD


@template("base/zram-generator.conf.j2")
def test_zram_is_half_the_ram_and_used_before_the_swap_file(rendered):
    assert ini(rendered) == {
        "zram0": {"zram-size": "ram / 2", "compression-algorithm": "zstd", "swap-priority": "100"},
    }


# --- incus ---

@template("incus/preseed.yaml.j2")
def test_incus_preseed(rendered):
    assert yaml.safe_load(rendered.read_text()) == {
        "config": {"core.https_address": ":8443"},
        "networks": [{
            "name": "incusbr0",
            "type": "bridge",
            "config": {
                "ipv4.address": "10.77.0.1/24",
                "ipv4.nat": "true",
                "ipv4.dhcp.ranges": "10.77.0.100-10.77.0.254",
                "ipv6.address": "none",
            },
        }],
        "storage_pools": [{"name": "default", "driver": "btrfs", "config": {"size": "300GiB"}}],
        "profiles": [{
            "name": "default",
            "config": {"boot.autorestart": "true", "limits.memory": "256MiB", "limits.processes": "500", "limits.cpu.allowance": "5%"},
            "devices": {
                "root": {"type": "disk", "path": "/", "pool": "default"},
                "eth0": {"type": "nic", "name": "eth0", "network": "incusbr0"},
            },
        }],
    }


@template("incus/service-restart.conf.j2")
def test_a_service_that_dies_is_restarted_a_limited_number_of_times(rendered):
    assert ini(rendered) == {
        "Unit": {"StartLimitIntervalSec": "1h", "StartLimitBurst": "10"},
        # Whatever ExecStop says afterwards, a service that ended by itself without an error was stopped on purpose.
        # And one that lost a process to the OOM killer goes on: Postgres recovers from that itself.
        "Service": {"Restart": "on-failure", "RestartSec": "10s", "RestartPreventExitStatus": "0",
                    "OOMPolicy": "continue"},
    }


# --- garage ---

@template("garage/garage.service.j2")
def test_garage_runs_unprivileged_and_writes_only_its_data(rendered):
    service = ini(rendered)["Service"]
    assert service["ExecStart"] == "/usr/local/bin/garage server --single-node"
    assert (service["User"], service["Group"]) == ("garage", "garage")
    assert service["ProtectSystem"] == "strict"
    assert service["ReadWritePaths"] == "/var/lib/garage"


@template("garage/garage.toml.j2")
def test_garage_config(rendered):
    config = tomllib.loads(rendered.read_text())
    # On the volume that survives a rebuild of the container.
    assert config["metadata_dir"] == "/var/lib/garage/meta"
    assert config["data_dir"] == "/var/lib/garage/data"
    assert config["replication_factor"] == 1
    assert config["block_ram_buffer_max"] == "32MiB"
    # Only the S3 API listens outside the container.
    assert config["s3_api"] == {"s3_region": "garage", "api_bind_addr": "0.0.0.0:3900"}
    assert config["rpc_bind_addr"] == config["rpc_public_addr"] == "127.0.0.1:3901"
    assert config["rpc_secret"] == secret("vault_garage_rpc_secret")
    assert config["admin"] == {
        "api_bind_addr": "127.0.0.1:3903",
        "admin_token": secret("vault_garage_admin_token"),
    }


# --- database ---

@template("database/pg_hba.conf.j2")
def test_postgres_logins(rendered):
    lines = rendered.read_text().splitlines()
    assert [line.split() for line in lines if line and not line.startswith("#")] == [
        ["local", "all", "all", "peer"],
        ["host", "all", "all", "127.0.0.1/32", "scram-sha-256"],
        ["host", "all", "all", "::1/128", "scram-sha-256"],
        ["host", "all", "all", "10.77.0.0/24", "scram-sha-256"],
    ]


@template("database/postgresql.conf.j2")
def test_postgres_settings(rendered):
    config = settings(rendered, " = ")
    assert config["listen_addresses"] == "'*'"
    assert config["port"] == "5432"
    assert config["shared_buffers"] == "128MB"
    assert config["max_connections"] == "30"
    assert config["password_encryption"] == "scram-sha-256"


# --- pgbackrest ---

@template("pgbackrest/postgresql.conf.j2")
def test_postgres_archives_its_wal(rendered):
    assert settings(rendered, " = ") == {
        "wal_level": "replica",
        "archive_mode": "on",
        "archive_command": "'pgbackrest --stanza=main archive-push %p'",
        "archive_timeout": "15min",
    }


@template("pgbackrest/pgbackrest.conf.j2")
def test_pgbackrest_repository_and_cluster(rendered):
    config = ini(rendered)
    repository = {k: v for k, v in config["global"].items() if k.startswith("repo1-")}
    assert repository == {
        "repo1-type": "s3",
        "repo1-s3-endpoint": "http://10.77.0.10",
        "repo1-storage-port": "3900",
        "repo1-s3-region": "garage",
        "repo1-s3-bucket": "pgbackrest",
        "repo1-s3-uri-style": "path",
        "repo1-s3-key": secret("vault_garage_pgbackrest_key_id"),
        "repo1-s3-key-secret": secret("vault_garage_pgbackrest_secret_key"),
        "repo1-path": "/db",
        "repo1-retention-full-type": "count",
        "repo1-retention-full": "2",
        "repo1-retention-diff": "6",
    }
    assert config["global"]["archive-push-queue-max"] == "4GiB"
    assert config["main"] == {
        "pg1-path": "/var/lib/postgresql/18/main",
        "pg1-port": "5432",
        "pg1-socket-path": "/var/run/postgresql",
    }


@template("pgbackrest/pgbackrest-backup.sh.j2")
@pytest.mark.parametrize(("day", "kind"), [("Sun", "full"), ("Mon", "diff"), ("Sat", "diff")])
def test_backup_is_full_on_sunday_and_differential_otherwise(rendered, fake, day, kind):
    fake("date", f"echo {day}")
    path = fake("pgbackrest", 'echo "$@"')
    result = run("sh", rendered, PATH=path)
    assert (result.returncode, result.stdout) == (0, f"--stanza=main --type={kind} backup\n")


@template("pgbackrest/pgbackrest-backup.service.j2")
def test_backup_service_runs_the_script_as_postgres(rendered):
    service = ini(rendered)["Service"]
    assert service["Type"] == "oneshot"
    assert service["User"] == "postgres"
    assert service["ExecStart"] == "/usr/local/bin/pgbackrest-backup"


@template("pgbackrest/pgbackrest-backup.timer.j2")
def test_backup_timer_runs_nightly_and_catches_up_after_boot(rendered):
    unit = ini(rendered)
    assert unit["Timer"] == {"OnCalendar": "*-*-* 02:30:00", "Persistent": "true"}
    assert unit["Install"]["WantedBy"] == "timers.target"


# --- database and pgbackrest together ---

def test_postgres_accepts_its_config(renderer, tool, tmp_path):
    """A scratch cluster starts with both files and reports no error in them or in pg_hba.conf."""
    postgres = tool("postgres").parent
    cluster = tmp_path / "cluster"
    result = run(postgres / "initdb", "--pgdata", cluster, "--username", "postgres", "--no-sync")
    assert result.returncode == 0, result.stdout
    (cluster / "conf.d").mkdir()
    shutil.copy(renderer.template("database/postgresql.conf.j2"), cluster / "conf.d/10-homeserver.conf")
    shutil.copy(renderer.template("pgbackrest/postgresql.conf.j2"), cluster / "conf.d/20-pgbackrest.conf")
    # No TCP, a socket in a directory only this user can enter, and no archiving when it stops.
    (cluster / "conf.d/99-test.conf").write_text(
        f"listen_addresses = ''\nunix_socket_directories = '{tmp_path}'\narchive_mode = off\n")
    with (cluster / "postgresql.conf").open("a") as config:
        config.write("include_dir = 'conf.d'\n")
    hba = renderer.template("database/pg_hba.conf.j2").read_text()
    (cluster / "pg_hba.conf").write_text("local all all trust\n" + hba)

    log = tmp_path / "log"
    result = run(postgres / "pg_ctl", "start", "-w", "-D", cluster, "-l", log)
    assert result.returncode == 0, log.read_text()
    try:
        result = run(tool("psql"), "-XAtq", "-h", tmp_path, "-p", "5432", "-U", "postgres", "-d", "postgres", "-c", """
            select sourcefile, name, error from pg_file_settings where error is not null;
            select file_name, line_number, error from pg_hba_file_rules where error is not null;
            select count(*) from pg_hba_file_rules;
            select setting from pg_file_settings where name = 'archive_command';
            """)
    finally:
        run(postgres / "pg_ctl", "stop", "-w", "-m", "fast", "-D", cluster)
    # The four rules of pg_hba.conf and the one added above.
    assert result.stdout.splitlines() == ["5", "pgbackrest --stanza=main archive-push %p"]


# --- health ---

@template("health/homeserver-health.json.j2")
def test_health_check_settings(rendered):
    assert json.loads(rendered.read_text()) == {
        "disk_percent": 85,
        "valid_minutes": 15,
        "containers": [{"name": "garage", "service": "garage.service"}, {"name": "db", "service": "postgresql@*.service"}],
        "backup": {"container": "db", "unit": "pgbackrest-backup.service", "stanza": "main", "max_age_hours": 26},
    }


@template("health/homeserver-health.service.j2")
def test_health_check_service(rendered):
    unit = ini(rendered)
    assert unit["Service"]["ExecStart"] == "/usr/local/sbin/homeserver-health check"
    # A oneshot service has no time limit of its own, and one that hangs would be the last.
    assert unit["Service"]["TimeoutStartSec"] == "5min"
    # Python's errors have to pass the filter that keeps the rest out of the journal.
    assert (unit["Service"]["SyslogLevel"], unit["Service"]["LogLevelMax"]) == ("err", "notice")


@template("health/homeserver-health.timer.j2")
def test_health_check_runs_soon_after_a_boot_and_then_regularly(rendered):
    unit = ini(rendered)
    # The login message tells people to wait for this one.
    assert unit["Timer"]["OnBootSec"] == "3min"
    assert "3 minutes after a start" in (REPO / "roles/health/files/login-message.sh").read_text()
    # A result counts for longer than it takes to get the next one.
    assert unit["Timer"]["OnUnitInactiveSec"] == "5min"
    assert unit["Install"]["WantedBy"] == "timers.target"
