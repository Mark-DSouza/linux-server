"""Mixed reads and writes on a scratch database in the real `db`, with pgbench."""

import functools
import re
import secrets

# Ubuntu has pgbench in the server's package. The container needs no server of its own.
NO_SERVER = """
mkdir -p /etc/postgresql-common/createcluster.d
echo 'create_main_cluster = false' >/etc/postgresql-common/createcluster.d/loadtest.conf
"""


def admin(run, statements, name=None, **options):
    """Run SQL in the db container as the superuser. `name` is the database that it creates, for the clean-up."""
    return run.command(
        "incus", "exec", run.settings["db"]["container"], "--", "runuser", "-u", "postgres", "--",
        "env", f"PGAPPNAME={name or database(run)}", "psql", "-XAtq", "-v", "ON_ERROR_STOP=1", stdin=statements, **options).strip()


def database(run):
    """The name of the scratch database and its login."""
    return f"loadtest_{run.id.replace('-', '_')}"


def read_log(lines):
    """Response times in ms from pgbench's log: client, number, microseconds, script, seconds, microseconds."""
    times = {"read": [], "write": []}
    for line in lines:
        fields = line.split()
        times[("read", "write")[int(fields[3])]].append(int(fields[2]) / 1000)
    return {
        what: {"average": round(sum(ms) / len(ms), 2), "p95": round(sorted(ms)[int(len(ms) * 0.95)], 2)}
        for what, ms in times.items() if ms
    }


@functools.cache
def login(run, suffix="", keep=False):
    """Create the scratch database, empty, and return what a client needs to use it. One with a `suffix` is another one,
    and with `keep` it survives the end of the test (see Run.create)."""
    name = f"{database(run)}{suffix.replace('-', '_')}"
    password = secrets.token_hex(16)
    settings = run.settings["db"]
    # `finish`: it takes a moment, and a half finished one is hard to find again.
    run.create("db_login", name, lambda: admin(
        run, f"begin; create role \"{name}\" login password '{password}'; comment on role \"{name}\" is '{run.id}'; commit;",
        name, finish=True), keep, container=settings["container"])
    run.create("database", name, lambda: admin(run, f'create database "{name}" owner "{name}"', name, finish=True),
               keep, container=settings["container"])
    return {"host": settings["address"], "port": settings["port"], "database": name, "user": name, "password": password}


def wait_for_archive(run):
    """Wait until the WAL so far is in garage: archiving it is load too."""
    admin(run, "checkpoint")
    while int(admin(run, "select case when current_setting('archive_mode') = 'off' then 0 else "
                         "(select count(*) from pg_ls_archive_statusdir() where name like '%.ready') end")) > 1:
        run.guard.wait(2)


@functools.cache
def prepare(run):
    """Fill the scratch database, which all tests of a run share. Returns load(clients, seconds), which puts load on it
    and returns what Run.ramp wants."""
    settings = run.settings["db"]
    name, password = database(run), login(run)["password"]

    container = run.load_container("postgresql", before=NO_SERVER)
    run.inside(container, "umask 077; cat >/root/.pgpass", stdin=f"*:*:*:*:{password}\n")
    server = f"--host={settings['address']} --port={settings['port']} --username={name}"
    run.inside(container, f"pgbench --initialize --quiet --scale={settings['scale']} {server} {name}")
    # Creating the data wrote as much WAL.
    wait_for_archive(run)

    def load(clients, seconds):
        output = run.inside(container, f"""
            rm -f /dev/shm/pgbench.*
            pgbench --client={clients} --jobs={min(clients, 2)} --time={seconds} \
              --builtin=select-only@{settings['reads_per_write']} --builtin=tpcb-like@1 \
              --log --log-prefix=/dev/shm/pgbench {server} {name}
            cat /dev/shm/pgbench.*""")
        return {
            "throughput": round(float(re.search(r"^tps = ([\d.]+)", output, re.MULTILINE)[1]), 1),
            "response_ms": read_log(line for line in output.splitlines() if re.fullmatch(r"\d+( \d+){5}", line)),
        }

    return load


def run(run):
    result = run.result("db", {"title": "Mixed reads and writes on db", "load": "clients", "work": "transactions/s"})
    load = prepare(run)
    seconds = run.settings["step_seconds"]
    # As many clients as Postgres has connections for, except two for whoever else needs one.
    free = int(admin(run, """
        select current_setting('max_connections')::int - current_setting('superuser_reserved_connections')::int
          - current_setting('reserved_connections')::int
          - (select count(*) from pg_stat_activity where backend_type = 'client backend') - 2"""))
    # Fill the caches first.
    load(min(4, free), seconds)
    run.ramp(result, [n for n in run.settings["db"]["clients"] if n <= free], lambda clients: load(clients, seconds))
