# linux-server: `homeserver`

Turning an old Lenovo E41-15 laptop into a small self-hosted "AWS-like" home cloud running Ubuntu Server, managed over SSH from WSL with Ansible.

| AWS | homeserver |
|---|---|
| EC2 | Incus (system containers, VMs only when needed) |
| S3  | Garage |
| RDS | PostgreSQL + pgBackRest (backups to Garage) |

See [docs/PLAN.md](docs/PLAN.md) for the agreed design and order of work, and [docs/INSTALL.md](docs/INSTALL.md) for installing Ubuntu Server on the laptop.

## Layout

```
ansible.cfg                     inventory, roles path, Vault password file
inventory/hosts.yml             the host, by its Tailscale MagicDNS name (LAN fallback inside),
                                and service containers (db), reached through the WSL incus client
inventory/group_vars/all/
  vars.yml                      plain settings
  vault.yml                     secrets (Ansible Vault, encrypted)
tests/                          checks for WSL, and tests that only run in CI (see Tests)
.github/workflows/ci.yml        runs them all on every push
callback_plugins/               adds a summary to a dry run
docs/adr/                       why some things are the way they are
site.yml                        applies the roles in order (base → host_reserve → tailscale → incus → garage → database → pgbackrest → health)
verify.yml                      acceptance checks, run from WSL against the live server
loadtest.yml                    load tests, only when you ask for them (see Load tests)
overload.yml                    overload tests, only in an agreed session (see Overload tests)
roles/<name>/                   one role per layer
```

To add a layer: create `roles/<name>/`, add it to `site.yml` with a tag of the same name, and add a `Verify: <name>` play to `verify.yml` (before the summary play) whose checks register results as `check_<what>`. It also needs tests: see [What a change needs](#what-a-change-needs).

## Workflow (from WSL)

### 1. Install Ansible

```bash
sudo apt install pipx    # if pipx isn't there yet
pipx install --include-deps "$(grep '^ansible==' tests/requirements.in)"
pipx ensurepath          # then open a new shell
```

The version is pinned in `tests/requirements.in`, so WSL and CI use the same Ansible and collections. After that pin changes, run the `pipx install` line again with `--force`.

The incus role also builds the `incus` client for WSL with Go (see [Incus](#incus-ec2)), so Go must be on your `PATH` (a user-level install in `~/.local` is fine).

Ansible connects as `root` with your WSL key (`~/.ssh/id_ed25519`), which the installer put on the server, over Tailscale (see [Tailscale](#tailscale)). Check with `ssh root@homeserver.tail1a72b9.ts.net true`, or on the LAN `ssh root@192.168.0.62 true`.

### 2. Set up the Vault password

The Vault password lives **outside the repo**, at `~/.config/homeserver/vault_pass` (so every checkout and worktree shares it, and it can't be committed). `ansible.cfg` points at it.

New setup (only if you are creating a fresh `vault.yml`):

```bash
mkdir -p ~/.config/homeserver && chmod 700 ~/.config/homeserver
(umask 077; head -c 48 /dev/urandom | base64 -w0 > ~/.config/homeserver/vault_pass)
```

For the existing `vault.yml` in this repo, copy the existing password into that file instead (keep a copy in your password manager: without it the secrets can't be decrypted).

Edit secrets with `ansible-vault edit inventory/group_vars/all/vault.yml`. Name secret variables `vault_*`.

### 3. Apply the configuration

```bash
ansible-playbook site.yml                 # everything
ansible-playbook site.yml --tags base     # one layer
ansible-playbook site.yml --check --diff  # dry run
```

A dry run changes nothing, on the server or in WSL, and prints no secrets. **Read its last lines too:** Ansible doesn't run commands in a dry run and shows them as skipped, so `changed=0` alone doesn't mean there is nothing to do. The run ends with `DRY RUN: a real run would also run these …`, or with `a real run would run nothing else`.

What a dry run can't tell you:

- **A layer that isn't there yet.** It compares with what's on the server, so it stops with an error at the first thing that isn't installed or isn't running, such as a deleted container.
- **Restarts that follow from a listed command**, and whether changed Postgres settings need a reload or a restart.
- **Garage's buckets and keys while its admin token changes.** It says so.

### 4. Run the acceptance checks

```bash
ansible-playbook verify.yml
```

Every check runs even if one fails; the final `summary: every check passed` task lists the names of the checks that failed.

### 5. Idempotency check

Run `ansible-playbook site.yml` a second time. The recap must show `changed=0`.

### Changing the network safely

The installer's `/etc/netplan/00-installer-config.yaml` holds the Wi-Fi password: never print or commit it, and don't rewrite it. The base role backs it up once to `/root/netplan-backup/` and keeps its own settings in `/etc/netplan/90-homeserver-ethernet.yaml`. Before changing netplan, arm a rollback the same way:

```bash
ssh root@192.168.0.62 "systemd-run --on-active=10min --unit=homeserver-rollback-netplan \
  /bin/sh -c 'rm -f /etc/netplan/90-homeserver-ethernet.yaml; netplan apply'"
ansible-playbook site.yml --tags network
ssh root@192.168.0.62 true && ssh root@192.168.0.62 systemctl stop homeserver-rollback-netplan.timer
```

### Changing SSH or the firewall safely

Anything that could cut off SSH (ufw, sshd, network) gets a rollback timer first:

```bash
ssh root@192.168.0.62 "systemd-run --on-active=10min --unit=homeserver-rollback \
  /bin/sh -c 'ufw --force disable; rm -f /etc/ssh/sshd_config.d/00-homeserver.conf; systemctl reload ssh'"
ansible-playbook site.yml --tags base
ssh root@192.168.0.62 true && ssh root@192.168.0.62 systemctl stop homeserver-rollback.timer
```

If the new login fails, wait 10 minutes and the timer undoes the change.

## Tests

There are two kinds. **Local checks** need no server and run in WSL and in CI. **Tests on a throwaway server** run only in CI: they apply the real playbooks to a GitHub runner that stands in for `homeserver`, with secrets made up for that run. Neither ever contacts the live server or the tailnet, or uses the real Vault password. [ADR 0001](docs/adr/0001-test-on-a-throwaway-runner.md) says why it's done this way.

### Local checks

```bash
tests/check                    # all of them
tests/check static             # one group
tests/check static/shell       # one check
```

Run them after committing and before pushing (the secret scan reads commits). They take about a minute and a half. The first run also installs the pinned tools in `~/.cache/homeserver-tests` (about 600 MB, another minute).

- **`static`** lints the Ansible code, YAML, shell, Python and GitHub workflows, checks the syntax of the playbooks, and fails if a Vault file isn't encrypted or a commit holds a key or token. The secret scan looks at every commit on the branch, so a secret stays reported after a later commit removes it: replace the secret, then take the commit out of the branch.
- **`unit`** tests logic without a server: which stale ufw rules are kept for an open SSH session, the final ufw rules of each role, every template (rendered with the real settings, and read by the program it's for where possible), what happens to pending changes when a run fails, what stops the purge, adopting an existing Postgres cluster, restarting a container without harming its data, what the host reserve sets, the default container limits and the container total, which watchdog driver is used, which Postgres settings aren't in use yet, what the health line says, some of the checks in `verify.yml` (with made-up server states), when a load test stops, what it concludes and that it cleans up (with recorded measurements), the verdict on an overload and what a session does when something goes wrong (with recorded measurements and a made-up server), and what a dry run reports and may run. A few tests need sshd or PostgreSQL, which WSL doesn't have: they are skipped there and run in CI.

### In CI

GitHub Actions runs everything on every push, every Monday on `main` (to notice when a package or image from outside breaks a rebuild), and by hand (Actions → CI → Run workflow). **`ci-ok` is the check to look at:** it's green only if every other job succeeded. The one skip it accepts is an `upgrade` job with no version to start from. `main` is protected and only takes commits whose `ci-ok` is green.

A push takes about 20 minutes. The repo is public, so the minutes are free. A newer push cancels the older run on the same branch.

| Job | What it shows |
|---|---|
| `static`, `unit` | The local checks. |
| `base` | Logins work as described under [Access](#access). A run that fails still applies the settings it changed, but never a broken sshd config. systemd feeds the kernel's watchdog, which also replaces a driver without hardware. The purge removes what's on the list, and stops before it removes anything else. |
| `lockout` | A stale ufw rule that an open SSH session needs is kept, others are deleted, and if new SSH logins fail, the rollback timer turns ufw off. |
| `tailscale` | The package from Tailscale's own repository, the route and the firewall rules. Joining the tailnet is faked. |
| `incus` | The server, and the WSL client built from source; a container is launched, used and deleted. A container that doesn't fit in the container total is refused, and one that takes too much memory, or runs a fork bomb, harms only itself. |
| `garage` | Buckets and key permissions. Objects survive deleting and rebuilding the container. |
| `database` | Logins. Rows survive a rebuild, also one that is interrupted. |
| `backup` | A backup and a point-in-time restore. Backups carry on after a rebuild of `db`. Settings that Postgres rejects never stop it. Postgres and Garage restart themselves when they are killed, without losing confirmed writes, and are given up when they can't start. Postgres survives a query that runs out of memory. New settings restart both containers without losing data, also when a shutdown hangs or a run is cut off. New memory caps need no restart. The [host reserve](#who-goes-first) under load: new logins stay quick while the containers use all of the CPU or the whole container total, and the CPU is shared by priority. The [health line](#health-line) reports real failures, until they are solved or acknowledged. |
| `loadtest` | [Load tests](#load-tests) of a few seconds work, and clean up after a normal, a stopped, a killed and a cut-off run. The container count ends at the container total. A backup under load succeeds, and one whose test is stopped goes on and leaves the repository healthy. |
| `overload` | [Overload tests](#overload-tests) of a few seconds: containers that take too much memory, disk space or processes, more clients than `db` takes, and everything at once during a backup. Each ends in a pass and cleans up. A session is refused while the health line reports a problem, can be stopped, and ends by itself when WSL is gone. |
| `e2e` | The whole of `site.yml` on a clean server. A dry run reports exactly what a real run then does. `verify.yml` fails on the right checks when something is broken on purpose. |
| `upgrade` | This version applied on top of the previous one, as on the laptop: rows, objects and backups from before are still there, a container without a memory cap gets one, `db` gets its other limits without a restart, a new backup succeeds, and a further run changes nothing. |

The jobs for a layer (`tests/integration/`) apply it with the layers below it, apply it again (which must change nothing), and run `verify.yml` for it. The settings that differ in CI are in `inventory/group_vars/ci.yml`. `tests/target/verify-checks` lists every check in `verify.yml`, with a reason for each one that a runner can't pass; a job fails if the list is wrong or a check didn't run.

The `upgrade` job starts from `main`, or on `main` from its previous commit (`tests/starting-version`). If that version is from before these tests existed, it can't be applied to a runner, so the job says so and skips. `ci-ok` checks that reason itself, and any other skip is red. The run of the merge that brings these tests to `main` still skips, and so do the weekly runs until the next commit there: they start from the `main` before that merge.

### When a run fails

1. If several jobs are red, start with the lowest layer: `static`, `unit`, `base`, `lockout`, `tailscale`, `incus`, `garage`, `database`, `backup`, `loadtest`, `overload`, `e2e`, `upgrade`.
2. Read the end of the failed step: `gh run view <run id> --log-failed`, or the job's page. The tests print `ok: …` for what worked and `FAILED: …` for what didn't. The output of each playbook run is in the folded group `ansible-playbook …` above that; for `verify.yml`, the last task names the failed checks.
3. The groups `diagnose: <layer>` in the last step have the server's state at that moment: services, logs, firewall, containers. Secrets are replaced by their names.
4. If nothing in the repo changed, or a download failed, look for a cause outside: a package, an image, a slow mirror. `gh run rerun <run id> --failed` tries again.

These tests refuse to run in WSL. To try a fix, push it to a branch.

### What CI doesn't prove

- **Laptop hardware:** Wi-Fi power saving, the netplan files, the battery, the lid, the watchdog in its chipset, the graphics driver, firmware updates.
- **Removing `cloud-init`.** The runner's own agent needs it, so it stays there (`purge_exceptions`).
- **Reboots.** CI checks that things are set to start at boot, not that they do. Nor that the watchdog or a panic really restarts the server, that the health line reports such a restart, or that the memory for crash dumps is free after one.
- **A real Tailscale join**, and reaching the server and its containers through the tailnet.

So run `ansible-playbook verify.yml` after applying a change to the laptop. It covers the hardware and the tailnet. After a reboot, run it again. Only a first Tailscale login is tested nowhere.

### What a change needs

- **A role:** a play in `verify.yml`, a script in `tests/integration/` and a job that runs it. Follow the ones that are there.
- **A CI job:** copy one in `.github/workflows/ci.yml`, change its name, test and `timeout-minutes`, and add its name to `needs` in `ci-ok`. `static/workflow` fails if that, or another rule for jobs, is forgotten.
- **A check in `verify.yml`:** a line with its `check_<name>` in `tests/target/verify-checks`. If a runner can't pass it, tag the task `laptop_hardware` or `tailnet` and write `skipped: <why>` after the name.
- **A template:** a test with its `@template("<role>/<file>")` mark in `tests/unit/test_templates.py`. If it uses a variable that the role's tasks set from what they find on the server, give that a value in `FOUND_ON_SERVER` in `tests/unit/render.py`.
- **A ufw rule:** `declared_ufw_rules` in `verify.yml`, and the list in `tests/unit/test_firewall_rules.py`.
- **A command that only reads**, and whose output a later task uses: `check_mode: false`, so that it runs in a dry run too, and a line in `READS` in `tests/unit/test_dry_run.py`. First make sure that it really changes nothing.
- **A template or file with a secret:** `diff: false`, or `no_log: true` on the task.
- **A local check:** an executable in `tests/checks/<group>/`. It runs from the repo root with the pinned tools on `PATH`.
- **A pinned tool:** Python tools are in `tests/requirements.in` (its header says how to rebuild the lock file), others in `tests/tools.txt`. Dependabot opens a monthly PR for the Python tools and one for the GitHub Actions; `tests/tools.txt` is updated by hand.

## Load tests

`loadtest.yml` measures what the hardware can do, then puts load on the real services and says where their **saturation point** is: the load beyond which they do no more work, only slower work. Last, it shows how the server behaves with everything busy at once. It's never part of `site.yml`, and the server gets slow while it runs.

```bash
ansible-playbook loadtest.yml                  # run all tests except backup: about 75 minutes
ansible-playbook loadtest.yml --tags stop      # stop a running test, from another terminal
ansible-playbook loadtest.yml --tags results   # fetch the results of a test that lost its connection
```

The results go to `docs/load-tests/` in this repo, as `<date>-<time>-<tests>.md` for reading and `.json` with everything that was measured. Commit the ones you want to keep.

That run takes about 75 minutes and writes about 30 GB to the disk. The test `backup` isn't part of it, because it makes a real extra backup: it only runs when you ask for it by name. In parts, for example on different days, as measured on 2026-12-29 before the guardrails:

| `-e loadtest_tests=` | Takes about | Writes about |
|---|---|---|
| `containers,cpu,memory,disk,network` | 20 minutes | 7 GB |
| `garage,db` | 40 minutes | 17 GB |
| `combined,backup,wsl`, with a backup under load | 35 minutes | 8 GB |
| `backup` with `-e loadtest_backup_load=false`, to compare with | 7 minutes | 3 GB |

- **`containers`:** how many containers that do nothing fit next to the ones that run already, how long each takes to launch and how much memory it takes. Each has the default memory cap. The test ends when the container total has no room for another one. On a server without a container total it stops while the next one could still use its whole cap and leave 768 MiB available (`loadtest_containers_memory_left_mib`), when one took more than 2 minutes to launch, or after 30. So the same settings work with and without guardrails. All of its containers are deleted before the next test.
- **`cpu`, `memory`, `disk`, `network`:** what the host's hardware can do, one at a time and 30 seconds for each measurement.
  - `cpu` and `memory` use `sysbench`, with one thread and with one for each core. The memory test uses 32 MiB, inside the capped load container.
  - `disk` uses `fio`: large sequential and small random reads and writes, past all caches. It does the same on the host's filesystem and in the Incus pool, which is a file on that filesystem, so the difference is the cost of the pool. On the host it can only write to one file of 2 GiB (`loadtest_disk_mib`), which gets its full size at the start.
  - `network` measures the delay between the server and WSL, and the speed in both directions, over SSH. It shows the Wi-Fi and Tailscale together. WSL does the measuring, so it only works while the playbook runs.
- **`garage`:** uploads, then downloads, of small objects (128 KiB) and of large ones (8 MiB) with `wrk`, on a scratch bucket in the real `garage`. Each step has more connections and works like a step of `db`. The scratch bucket holds about 800 MB, and uploads replace its objects over and over.
- **`db`:** mixed reads and writes (three to one) with `pgbench`, on a scratch database of about 600 MB in the real `db`. Each step has more clients, takes a minute, and gives the throughput and the response times. The test ends after two steps in a row that did less than 10% more work than the best before them. The results name the resource that ran out there: CPU, disk or memory.
- **`combined`:** the same load on `db` (4 clients) and `garage` (4 connections, small objects) at the same time, while containers are launched and deleted. The results show it next to each of them alone with the same load, which the test measures first.
- **`backup`** (only with `-e loadtest_tests=backup`, or in a longer list)**:** that combined load while the nightly backup's own service makes a real backup. The results say whether the backup finished, and how much longer it took than the last one of the same type that copied about as much without load.
  - **It's one extra backup** in the repository, like any other: it can make the oldest differential one expire a day early. The nightly timer isn't touched.
  - **It has the scratch database to copy too** (600 MB, where a night copies a few MB). For a fair comparison, first run `-e loadtest_tests=backup -e loadtest_backup_load=false`. That makes the same backup without load, so it's one more extra backup.
  - **It doesn't start when the nightly backup would be a full one** (Sunday). An extra full backup would make the oldest one expire, and with it about a week in which `db` can be restored to any moment.
  - **After 15 minutes the load stops** and the backup goes on alone (`loadtest_backup_load_minutes`). If the backup fails under load, the results say so, and the test makes it again without load.
  - **If you stop the test, the backup goes on** by itself, as at night.
- **`wsl`:** what a user gets over the network: the time for a read and for a write in the scratch database with one `psql`, and an upload and a download with the AWS CLI, at most 64 MiB each. The results show them next to the delay and speed of the network alone, measured just before. If a service does about what the network does, the network is what holds it back, and not the service. WSL makes this load, and it ends when the playbook does.

Except for `wsl`, the load comes from a temporary container on the server, so the Wi-Fi doesn't count. Choose the tests with, for example, `-e loadtest_tests=garage,db`. The other settings are in `roles/loadtest/defaults/main.yml`, for example `-e loadtest_step_seconds=120`.

### When a test stops by itself

| Condition | Setting |
|---|---|
| The CPU reaches 85 °C | `loadtest_temperature_limit_c` |
| All load tests so far have written 200 GB together | `loadtest_written_limit_gb` |
| Less than 20 GiB of disk space is free | `loadtest_disk_free_limit_gib` |
| Two SSH logins in a row take 5 seconds or more, or there is none for 2 minutes | `loadtest_ssh_login_limit_s`, `loadtest_ssh_silent_limit_s` |
| Less than 256 MiB of memory is available | `loadtest_memory_limit_mib` |
| It takes more than 120 minutes | `loadtest_max_minutes` |

- [Overload tests](#overload-tests) switch off the conditions for SSH and memory (`loadtest_ignore`). No others can be switched off.
- WSL logs in every few seconds during a test. That's how the logins are timed, and it's also a sign of life: if you press Ctrl-C, or WSL or the network goes away, the test stops within about 2 minutes.
- What the tests have written in total is counted in `/var/lib/homeserver-loadtest/written` on the server. It includes what everything else writes during a test. To allow more, raise the limit with `-e`.
- **Near the nightly backup** a test doesn't start: from 2 hours before it until an hour after its start, or while a backup runs. `-e loadtest_during_backup=true` starts it anyway.

### What a test leaves behind

The scratch database and its login, the scratch bucket and its key, the containers (all named `loadtest…`) and the file for the disk test are removed when the test ends, also when it is stopped or fails. systemd does that on the server, so it doesn't need WSL. Your own databases, buckets and containers aren't touched. It tries for at most 10 minutes. Whatever is left then is named in the results, and the next `--tags stop` tries again. If the server restarts during a test, the leftovers stay until you run `--tags stop` or the next test. `verify.yml` reports them.

- **The backup** that the test `backup` made stays in the repository until it expires, like any other.
- **WAL archive:** what a test writes to `db` also goes to the WAL archive in Garage, and stays there until the backups it belongs to expire, up to about two weeks. Until then it takes disk space, and a point-in-time restore over that period replays it.
- **Garage** frees the disk space of deleted and replaced objects about 10 minutes later.
- The program itself stays in `/usr/local/lib/homeserver-loadtest`, so that a stop always works. Its log: `journalctl -u homeserver-loadtest`.

## Overload tests

`overload.yml` pushes the server past its saturation point in ten known ways, and judges each time whether the **guardrails** held. The overloads are fixed, so one that failed can be repeated exactly after a fix.

**Only run it in a session that you agreed to, while you are near the laptop.** The server gets slow, `db` and `garage` may restart, and if the guardrails fail the watchdog may restart the server. If that fails too, someone has to press the power button.

```bash
ansible-playbook overload.yml                              # all of them: about 50 minutes
ansible-playbook overload.yml -e overloads=memory,cpu      # one or some of them
ansible-playbook overload.yml --tags stop                  # stop, from another terminal
tail -F ~/.local/state/homeserver-overloads/log            # what it is doing now
```

A session doesn't start while the [health line](#health-line) reports a problem, also one that is over and not acknowledged, or if it could overlap with the nightly backup: at most from 1 hour after it until 104 minutes before it. The last overload makes a real extra backup, so it doesn't run when the nightly one would be a full one (Sunday).

| Overload | What it does | Takes about | Writes about |
|---|---|---|---|
| `cpu` | 4 containers with 8 busy loops each | 4 minutes | - |
| `memory` | As many containers as the container total allows, at most 8. A program in each takes more memory than its cap, is killed, and starts again | 5 minutes | - |
| `processes` | 4 containers that each try to have 2500 processes | 4 minutes | - |
| `disk_speed` | 3 containers with small writes that wait for the disk, and a large file that is written and read | 4 minutes | 2 to 5 GB |
| `disk_space` | A container takes disk space until it's refused, or until 20 GiB is left in the Incus pool. It only reserves the space, so it writes nothing | 3 minutes | - |
| `network` | 8 clients in WSL upload and download objects | 4 minutes | 0.5 GB |
| `db_connections` | 60 clients in WSL, where `db` takes 30 | 4 minutes | - |
| `creating_containers` | 4 at a time are launched and deleted, over and over | 4 minutes | 1 GB |
| `everything` | Containers that overload the CPU, memory and disk, load on `db` and `garage`, more clients than `db` takes, and containers launched and deleted | 8 minutes | 3 to 5 GB |
| `backup` | The same during a backup | 10 minutes | 3 to 5 GB |

Together about 50 minutes and 10 to 17 GB, which counts towards the 200 GB of all load tests. These numbers are estimates until the first session. The exact settings are `loadtest_overloads` in `roles/loadtest/defaults/main.yml`.

**The load stays within the rules for any workload.** It runs in containers with the default memory cap, without privileges or raised limits, or comes from WSL with a scratch login. Nothing writes to the host's own filesystem, and SSH, firewall and network settings aren't touched.

### The verdict

An overload **passes** if all of these hold, and **fails** if one doesn't:

- A new SSH login worked within 10 seconds, every time. WSL tries one every 5 seconds, until the server has recovered. One that can't connect counts as missed.
- No confirmed write is lost. WSL writes to `db` and `garage` every second, records each one that was confirmed, and compares them afterwards. A write without an answer doesn't count, because it may be there or not.
- Everything is healthy within 5 minutes after the load, without help: the health line has no ongoing problem, and both services confirm writes.
- The server didn't restart. A restart by the watchdog is a fail.

It's **undecided** if nothing failed but the evidence has a hole: the load was cut short, no login was tried for a minute, or the writes couldn't be read back. `db` and `garage` may get slow, refuse clients or restart. That isn't a fail, and the results list it.

After a fail the next overload still runs, unless the server restarted, didn't recover, or something couldn't be removed.

The results go to `docs/load-tests/`: one file per session with all verdicts next to each other, and one per overload with the measurements, the settings and the command to repeat it. The playbook fails if not every overload passed.

### How it ends

- **By itself:** each load has a fixed time, and the server ends and removes everything after at most 8 minutes (20 for `everything` and `backup`), also when WSL is gone.
- **For the laptop's sake:** at 85 °C, at 200 GB written by all load tests, or with less than 20 GiB free on the server. Slow SSH and low memory don't stop it, because they are what it tests.
- **`--tags stop`** ends the load, waits for the clean-up and judges what there is. It keeps trying for 2 minutes on a busy server. If it couldn't reach the server it says so, and the load there still ends by itself.
- **If a session was cut off,** its last writes and scratch data are kept, so that they can be compared. `--tags stop` does that and removes them. No other session starts before.

After a session, acknowledge what the health line lists (`homeserver-health ack`): killed programs in the containers of an overload are expected.

## Access

- `root`: SSH key only (password login refused). Ansible and Claude use this.
- `mark`: SSH key or password; `sudo` for root.
- ufw: incoming denied by default; SSH allowed from the home network `192.168.0.0/24` and in on `tailscale0` only.
- ufw: the Incus API on 8443 is allowed from the home network and in on `tailscale0` only. Instances on `incusbr0` may reach the host only for DHCP and DNS, and may route out (NAT).
- ufw: traffic routed in from `tailscale0` to `incusbr0` is allowed (the Tailscale subnet route, see [Reaching instances](#reaching-instances-from-wsl)); nothing is routed in from the LAN.
- ufw rules are declarative: each carries its role's comment (`base: …`, `incus: …`, `tailscale: …`), and a rule a role no longer declares (an old `lan_subnet`, a port dropped from `tailscale_ufw_ports`) is deleted on the next run, under a 10-minute `ufw disable` rollback timer that's cancelled once a new SSH login works. A stale rule that lets an open SSH session in, or may do as far as the run can tell, is kept (the run says so): re-run when every open session is one the declared rules allow. A rule the run can't judge, such as one for an application profile (`allow OpenSSH`), stays until you delete it by hand with `ufw delete <rule>`. Rules without such a comment are not touched. `verify.yml` fails on every rule that no role declares, and names it. That includes a stale rule that was kept for an open SSH session: it's a reminder to re-run once the session is closed.
- Garage S3 (`10.77.0.10:3900`): no host port; reachable on `incusbr0` and through the Tailscale subnet route only (see [Garage](#garage-s3)).

## Tailscale

`homeserver` joins your tailnet (node name `homeserver`), so you can reach it from anywhere with no router ports open. The `tailscale` role installs Tailscale from its official apt repository (Ubuntu doesn't package it), logs in once with an auth key from Vault, and allows SSH (22) and the Incus API/UI (8443) in on `tailscale0`. It also advertises the Incus subnet `10.77.0.0/24` as a route (see [Reaching instances](#reaching-instances-from-wsl)). The server keeps its own DNS (`--accept-dns=false`).

### Manual steps (homelab owner)

1. Create a free account at <https://login.tailscale.com> and turn on MagicDNS (Admin console → DNS; on by default for new tailnets).
2. Install Tailscale on Windows (<https://tailscale.com/download/windows>) and sign in. WSL routes through the Windows client, so nothing is needed inside WSL; MagicDNS names resolve in WSL through Windows.
3. Admin console → Settings → Keys → **Generate auth key** (one-off, not reusable, not ephemeral). Put it in Vault as `vault_tailscale_authkey` with `ansible-vault edit inventory/group_vars/all/vault.yml`.
4. Bootstrap over the LAN, since the node isn't on the tailnet yet:
   `ansible-playbook site.yml --tags tailscale -e homeserver_address=192.168.0.62`
5. Admin console → Machines → `homeserver` → **Disable key expiry**, so the server doesn't drop off the tailnet after 180 days.
6. Admin console → Machines → `homeserver` → **Edit route settings** → tick **`10.77.0.0/24`** and save, to approve the subnet route (once; see below).

The auth key is only used for the first login: once the node is logged in, later runs skip `tailscale up`. A used one-off key can stay in Vault; to rejoin a wiped server, generate a new key and replace it.

### Addressing

The inventory uses the full MagicDNS name `homeserver.tail1a72b9.ts.net`, not plain `homeserver`, so a `Host homeserver` entry in `~/.ssh/config` pointing at the LAN address can't send Ansible over the LAN. Both resolve from WSL. To make `ssh root@homeserver` itself go over Tailscale, set that entry's `HostName` to `homeserver.tail1a72b9.ts.net`.

LAN fallback (Tailscale down): add `-e homeserver_address=192.168.0.62` to any `ansible-playbook` command, or `ssh root@192.168.0.62`. The containers are reached through the WSL `incus` client's remote, so run `ansible-playbook site.yml --tags incus -e homeserver_address=192.168.0.62` once first to point that at the LAN address too (a full run does so by itself). Don't use `-e ansible_host=…`: it also replaces the address of `db` and `garage`.

## Host settings (base role)

| What | How | Tag |
|---|---|---|
| Security updates | unattended-upgrades daily; **never restarts on its own**. A pending restart shows in the login message: restart by hand with `sudo reboot`. | `updates` |
| Swap | zram (`ram / 2`, zstd, priority 100) used first; `/swap.img` (3.3 GiB, priority -1) as fallback. | `swap` |
| Lid and sleep | logind ignores the lid (and suspend/hibernate keys); sleep, suspend and hibernate are disallowed and their targets masked. | `power` |
| Hangs and panics | the server restarts by itself, see [Watchdog and kernel panics](#watchdog-and-kernel-panics). | `watchdog` |
| Wi-Fi power saving | off, set by `homeserver-wifi-powersave-off.service` whenever `wlp2s0` appears. | `wifi` |
| Ethernet | `enp1s0` is optional DHCP: boot doesn't wait for it, and plugging in a cable just works. | `network` |
| Tools | `btop` is installed. The message at login is the [health line](#health-line). | `login` |
| Battery | `battery_conservation_mode` in `inventory/group_vars/all/vars.yml` (charge limit ~60%, on since the battery was replaced). After changing it, run `ansible-playbook site.yml --tags battery`. | `battery` |
| Unused packages and memory | purged, or kept from loading: see [What was removed](#what-was-removed). The journal is kept on disk (`/var/log/journal`). | `purge` |

Interface names (`wifi_interface`, `ethernet_interface`) are in `inventory/group_vars/all/vars.yml`; tunables are in `roles/base/defaults/main.yml`. `laptop_hardware: false` skips the `wifi` and `network` steps, and the graphics driver in `purge`; only CI sets it.

### What was removed

The base role purges what a standard Ubuntu Server has and this laptop doesn't use. The list is `purge_packages` in `inventory/group_vars/all/vars.yml`.

| What | Why |
|---|---|
| `kdump-tools`, and the 320 MB of RAM reserved at boot for it | Crash dumps were switched off. |
| The `amdgpu` driver (kept from loading, about 21 MB) | The screen runs on `radeon`. |
| `snapd` with its snaps | Its only app was a checker for Ubuntu's hardware certification. |
| `networkd-dispatcher` | Its only hook tells `chrony` when the network comes or goes. `chrony` keeps trying without it. |
| `upower`, `modemmanager`, `multipath-tools`, `open-iscsi`, `bolt` | For desktops, modems, storage arrays and Thunderbolt. |
| `rsyslog` | It wrote a second copy of the journal. Read the logs with `journalctl`. Its old files in `/var/log` (`syslog`, `auth.log`, `kern.log`) stay, and can be deleted. |
| `open-vm-tools`, `cloud-init` (and `cloud-init-base`, its contents) | For virtual machines, and for the first boot. |
| `lxd-installer`, `lxd-agent-loader` | For LXD. This server has Incus. |
| `packagekit`, `software-properties-common` | For graphical package managers. The second one needs the first, and is only the command `add-apt-repository`. |
| `apport`, `apport-core-dump-handler` | Crash reports to Ubuntu. |
| `landscape-common` | System information in the welcome message. Once a minute, a login had to wait while it was worked out: up to 10 seconds on a busy server. Use `btop`. |

- **Before it removes anything,** the role simulates the purge. If apt would also remove (or install) a package that isn't on the list, the run stops and names it. The only others allowed are the metapackages `ubuntu-server` and `ubuntu-server-minimal`, which have no files of their own.
- **To see what would go,** run `ansible-playbook site.yml --tags purge --check --diff`: it prints `To purge: …`.
- **The memory and the driver need a restart.** Until then `verify.yml` fails on `no_crash_memory` and `graphics_driver`.
- **Kept on purpose** (`keep_packages`): `lvm2`, `polkitd`, `wpasupplicant`, `unattended-upgrades`, `fwupd`, `udisks2`, `sysstat`, `systemd-resolved` and `chrony`. They are marked as manually installed, because nothing else may need them now that the metapackages are gone. The libraries that the purged packages used are still there. `sudo apt autoremove` removes them and is safe: `verify.yml` checks that it would leave these packages alone.
- **`udisks2` stays for `fwupd`,** which finds the EFI partition with it. Without it there are no updates for the BIOS or for Secure Boot's list of revoked keys.
- **Firmware updates:** `fwupdmgr update`, by hand. Without `upower`, `fwupd` doesn't check the power supply or the battery any more, so make sure the charger is plugged in.

### Watchdog and kernel panics

A watchdog is a timer that restarts the server when it runs out. systemd keeps resetting ("feeding") it, so it only runs out if systemd, or everything, has stopped working for `watchdog_timeout` (3 minutes). systemd feeds it at least every 90 seconds, so on a busy server it can be 90 seconds late without a restart. Add about 90 seconds for the reboot itself.

`watchdog_driver` in `inventory/group_vars/all/vars.yml` chooses the timer. To change it, edit that line and run `ansible-playbook site.yml --tags watchdog`. No reboot is needed.

| What happens | `sp5100_tco`: the laptop's chipset | `softdog`: a timer in the kernel |
|---|---|---|
| systemd has crashed or is stuck, or no program gets to run | restarts | restarts |
| Kernel panic | restarts after 10 seconds, without the watchdog (`kernel.panic`) | the same |
| The kernel itself hangs, with its timers stopped | restarts | **stays down**: its own timer has stopped too |
| The hardware is stuck | usually restarts | **stays down** |
| systemd is fine, but SSH, the network or a container isn't | nothing | nothing |
| A shutdown that hangs | restarts after at most 10 minutes, except in the very last step, where the kernel turns the watchdog off | the same |

For what stays down, hold the power button. **This laptop uses `softdog`.** Its firmware keeps the chip disabled ("Watchdog hardware is disabled" in the kernel's log), and the BIOS has no option for it. If a chosen driver finds no hardware, the kernel's takes its place. The server is then still protected, and `verify` fails on "the watchdog's driver is …" until you set `watchdog_driver: softdog`. If neither works, no watchdog runs, `homeserver-watchdog.service` fails, and `verify` fails too. `journalctl -u homeserver-watchdog` says what happened.

**If it restarts the server over and over:** the watchdog only starts 5 minutes after a boot, so there are a few minutes in each round to log in and turn it off:

```bash
ssh root@homeserver.tail1a72b9.ts.net \
  'systemctl disable --now homeserver-watchdog.timer; systemctl stop homeserver-watchdog.service'
```

At the laptop: open the GRUB menu (press Esc just after it starts), press `e`, add `systemd.mask=homeserver-watchdog.service` to the line that starts with `linux`, and press Ctrl+X. The next `site.yml` turns the watchdog on again. A panic at the very start of a boot doesn't restart the server, because the setting isn't loaded yet: the message stays on the screen.

**Testing it.** These two commands only look:

```bash
ansible-playbook verify.yml --tags watchdog
ssh root@homeserver.tail1a72b9.ts.net 'for i in 1 2 3; do cat /sys/class/watchdog/watchdog0/timeleft; sleep 5; done'
```

In the second, the number has to go down by about 5 each time, or jump back up to 180. If it stands still, the timer isn't counting and won't restart anything.

The real tests restart the server without a clean shutdown. Do them only when you are near the laptop, no backup is running, and `db` and `garage` are stopped (`incus stop db garage`; they start again at boot). Run `sync` on the server first.

- **A panic:** `echo c > /proc/sysrq-trigger` as root. It should answer again after about a minute (measured on 2026-12-29: 70 seconds, and `db` and `garage` after 87).
- **The watchdog:** `kill -SEGV 1` as root. systemd crashes and stops feeding it, while everything else runs on. The server should restart after about 3 minutes (measured: it answered after 251 seconds, and `db` and `garage` after 255). If it hasn't after 6, the watchdog doesn't work: `systemctl` is gone too, so restart with `sync; echo b > /proc/sysrq-trigger`.

For the second, start the watchdog first if the last boot was less than 5 minutes ago: `systemctl start homeserver-watchdog`. Afterwards run `ansible-playbook verify.yml`. It waits until the watchdog has started. The watchdog test shows that the timer restarts the server, but not that it survives a hanging kernel. For that there is only the table.

## Health line

Every login ends with one line that says that all is OK, or with what is wrong (the `health` role, `--tags health`):

```
Health: all OK (checked 28 Dec 18:27 UTC)

*** Health: 2 problems (checked 28 Dec 18:32 UTC) ***
  - host: tailscaled.service has failed, since 28 Dec 18:30 UTC
  - db: it reached its memory cap, and the kernel killed postgres, on 28 Dec 18:29 UTC
  What is over stays here until you acknowledge it: sudo homeserver-health ack
```

| It reports | Until |
|---|---|
| A failed service on the host, in `db` or in `garage`, also while systemd keeps trying to start it | it works again, or `systemctl reset-failed <service>` |
| `db`, `garage`, or Postgres or Garage in it isn't running, also if you stopped it yourself, or it is still starting | it runs |
| A failed backup, or none for 26 hours | there is a newer one, also one made by hand |
| A filesystem that is at least `health_disk_percent` (85%) full | it has space again |
| Something that couldn't be checked, for example because Incus doesn't answer | it can be checked |
| Processes that the kernel killed for lack of memory, on the host or in any container, and which cap was reached | you acknowledge it |
| A restart that nobody asked for: after a panic, by the watchdog, or after a loss of power | you acknowledge it |

**Acknowledge** what is over with `sudo homeserver-health ack`. It prints what it takes off the list. Problems that are still there stay.

- **It never slows down a login.** `homeserver-health.timer` runs the check 3 minutes after a boot, and then again 5 minutes after the last one ended. The login only prints the last result, from memory. If that is older than 15 minutes, or there is none yet, the login says so: `*** Health: unknown. …`.
- **To check now:** `sudo homeserver-health check`. `homeserver-health` prints the last result again, and `--json` after either gives it to programs.
- **Not every cause can be told apart.** Only a panic leaves a record, and the watchdog only with `sp5100_tco`. With `softdog`, a restart by the watchdog looks the same as a loss of power. A reboot or shutdown that you asked for isn't reported, unless it hung.
- **It isn't an alert.** It only shows when you log in, and it can't tell that a service works, only that systemd has it running. `ansible-playbook verify.yml` tests that.

The settings are in `roles/health/defaults/main.yml`. What the check remembers is in `/var/lib/homeserver-health`, and the last result in `/run/homeserver-health`.

## Incus (EC2)

The `incus` role installs Incus from Ubuntu's archive (6.0 LTS on 26.04) and sets it up from a preseed (`roles/incus/templates/preseed.yaml.j2`, re-applied whenever it changes):

- storage pool `default`: btrfs **loop file** `/var/lib/incus/disks/default.img`, sparse, 300 GiB (`incus_pool_size` in `inventory/group_vars/all/vars.yml`). It only uses the space instances actually fill.
- network `incusbr0`: NAT bridge on the fixed subnet `10.77.0.0/24` (`incus_bridge_address` in `inventory/group_vars/all/vars.yml`), IPv4 only. Tailscale advertises this subnet to the tailnet. DHCP hands out `.100`–`.254` only (`incus_bridge_dhcp_ranges`), so fixed instance addresses go below `.100`: `garage` is `.10`, `db` is `.20`.
- API on port 8443 on every address; ufw decides who can reach it.

### The `incus` client in WSL

The role also sets up WSL as the current user (no sudo):

- builds the client `incus` 6.0.5 (same version as the server) with `go install` into `~/.local/bin/incus`. Incus publishes no static client binary for the 6.0 LTS series.
- asks the server for a trust token and adds the remote `homeserver` at the inventory address (`https://homeserver.tail1a72b9.ts.net:8443`), then makes it the default remote. If the address changes, the next run updates the remote's URL and keeps the trust. (Running with `-e homeserver_address=192.168.0.62` points it at the LAN address until the next normal run.)

The client config and its certificate live in `~/.config/incus`, never in the repo. If the server stops trusting the client, the next `ansible-playbook site.yml --tags incus` reconnects it.

```bash
incus launch images:ubuntu/24.04 web          # system container (default remote is homeserver)
incus exec web -- bash
incus list
incus stop web && incus delete web
incus launch images:ubuntu/24.04 vm1 --vm -c limits.memory=1GiB   # only when a VM is really needed
```

Images come from the `images:` remote (images.linuxcontainers.org); the server caches them.

### Reaching instances from WSL

Instances get addresses on `10.77.0.0/24`, which `homeserver` advertises as a Tailscale subnet route, so from WSL (home or away) you reach an instance at its own address, e.g. `curl http://10.77.0.23:8000/`. The path is WSL → Windows Tailscale → `homeserver` (IPv4 forwarding on, ufw routes `tailscale0` → `incusbr0`) → the instance. Find an address with `incus list`.

Homelab owner's part, once:

1. **Approve the route**: Admin console → Machines → `homeserver` (shows a *Subnets* badge) → ⋯ → **Edit route settings** → tick `10.77.0.0/24` → Save. Until then the route is advertised but no device uses it.
2. **Accept routes on Windows**: the Windows client accepts subnet routes by default (tray icon → Settings/Preferences → **Use Tailscale subnets** ticked). WSL uses Windows' routes, so nothing is needed inside WSL.

`verify` launches a container, connects to a port in it from WSL at its 10.77.0.x address, then deletes it.

### Web UI

Ubuntu 26.04 ships no Incus web UI package (`incus-ui-canonical` comes only from the third-party Zabbly repository), so `https://homeserver:8443` serves the API only. Use the CLI for now.

### Conventions and memory budget

The laptop has 3.3 GiB of usable RAM, so:

- **System containers by default.** They share the host kernel and cost little more than the processes in them.
- **VMs only when needed** (another kernel, Docker-heavy work), 1–2 at most, each with an explicit `limits.memory` (1 GiB at most). Without one, a VM gets the 256 MiB meant for containers.
- `verify` launches a small Ubuntu container with the default limits and deletes it afterwards; it never starts a VM.

Containers can't take the memory that the host needs:

| Setting in `inventory/group_vars/all/vars.yml` | Now | What it does |
|---|---|---|
| `host_reserve_memory` | 1 GiB | **Host reserve**: kept for the kernel, SSH, Tailscale and Incus. |
| `db_memory_limit` | 512 MiB | Cap of `db`. |
| `garage_memory` | 256 MiB | Cap of `garage`. |
| `incus_default_memory` | 256 MiB | Cap of a container launched without one. |

- The **container total** is the usable RAM minus the host reserve. With 3366 MiB of RAM that is 2342 MiB, of which `db` and `garage` take 768 MiB, so 1574 MiB is left. The `incus` role reads the RAM on each run, so after a change to the host reserve or to the RAM, run `ansible-playbook site.yml --tags incus`.
- Incus adds up the caps, not what is really used, and stopped containers count too. It refuses a container that doesn't fit: `Reached maximum aggregate value "2342MiB" for "limits.memory" in project "default"`. See what is taken with `incus project info default`. The total covers Incus's `default` project, so don't create others.
- Ask for a larger cap with `incus launch images:ubuntu/24.04 web --config limits.memory=512MiB`, or `incus config set web limits.memory=512MiB` later. Use a size, not a percentage: Incus can't add those up.
- A process that takes too much is killed inside its own container. A container with a cap gets no swap.
- Now and then the kernel then also kills the container's own systemd, and the whole container ends. Incus starts it again within seconds (`boot.autorestart` in the default profile), up to 10 times in a minute. After `incus stop` it stays stopped.
- A new cap applies at once, without a restart. If it's lower than what the container is using, processes in it can be killed. That also goes for the default cap, when it first reaches a container without one.
- If the existing containers don't fit, the role stops before it changes any limit, and lists their caps.

### Who goes first

When containers and host want more than there is, they get it in this order: **the host, `db`, `garage`, all other containers**.

| | Memory that stays in RAM | CPU weight | Processes |
|---|---|---|---|
| Host services (`system.slice`) | 268 MiB | 1000 | |
| Logins (`user.slice`) | 64 MiB | 1000 | |
| systemd itself (`init.scope`) | 32 MiB | 1000 | |
| `db` | | 100 | 1000 |
| `garage` | | 50 | 1000 |
| Any other container | | 5 | 500 |

The numbers are in `inventory/group_vars/all/vars.yml`. The `host_reserve` role applies the host's, the `incus`, `garage` and `database` roles those of the containers. None of them restarts anything.

- **CPU:** no core is set aside. A weight only counts while others want the CPU too, so a single busy container gets all of it. With everything busy, `db` gets twice as much as `garage` and 20 times as much as any other container. `garage` is guaranteed its share, because the others count for so little: next to `db` and 10 busy containers it still gets a quarter of what the host leaves.
- **Disk:** the host's reads and writes go before those of the containers. That takes the disk scheduler BFQ, which `homeserver-disk-priority.service` sets at every boot. The containers are equal among themselves, also `db` and `garage`.
  - Measured on 2026-12-29 with two containers that kept the disk busy: 95% of the host's small writes took at most 0.19 s instead of 0.5 s, and its reads 0.12 s instead of 0.3 s. The two containers together got 25 MB/s instead of 33.
  - **Known limit:** `db` isn't protected from other containers on the disk. A small write in `db` then takes about 1 second, and now and then 3 to 5. An order among the containers made that worse, because they share one filesystem and wait for each other's writes. If a container slows `db` down, limit that container: `incus config device override web root limits.write=10MB`.
- **Disk space:** the Incus pool is a file of at most `incus_pool_size` (300 GiB). `verify` checks that `host_disk_reserve_gib` (50 GiB) stays free for the host if the containers fill it.
- **Memory:** the container total already keeps containers out of the host reserve. Of that, the memory in the table is also never swapped out or dropped when the host itself runs short. It's divided over SSH, Tailscale, Incus, Wi-Fi, name resolution and what a login needs (`host_protected_services`), and may be at most half of `host_reserve_memory`, or the role stops.
- **Processes:** threads count too. A fork bomb stops at the limit of its container. In a container, systemd gives each service 15% of the limit: 75 with the default, 150 in `db` and `garage`. A service that says it can't create a thread or fork needs a higher limit, for example `incus config set web limits.processes=1000`.
- To move another container up, give it a weight below garage's 50: `incus config set web limits.cpu.allowance=20%`. In spite of its name, a percentage is a weight and not a cap. Leave `limits.cpu.priority` alone: here it hardly changes anything.
- A VM is outside all this. It runs as part of the Incus service, so its CPU time counts as the host's.
- These settings only control resources. The role changes nothing in the settings for SSH, the firewall or the network.

## Garage (S3)

The `garage` role runs [Garage](https://garagehq.deuxfleurs.fr/) in its own system container, `garage`:

- container from `images:ubuntu/26.04`, `limits.memory=256MiB`, `boot.autostart=true`, `security.nesting=true` (26.04's systemd needs it inside a container), fixed address **`10.77.0.10`** (`garage_ipv4` in `inventory/group_vars/all/vars.yml`).
- Garage **v2.6.0**, the official static binary, pinned by sha256 in `roles/garage/defaults/main.yml` (Garage publishes no checksum file; the pinned sum matches both the release download and the binary in the official `dxflrs/garage:v2.6.0` image). It runs as the `garage` systemd service, `garage server --single-node`, so the one-node layout is created on first start.
- metadata (sqlite) and data on the custom volume **`garage-data`**, mounted at `/var/lib/garage`. Deleting or rebuilding the container keeps the objects, the node identity and the layout.
- S3 API on port **3900** of the container; RPC (3901) and the admin API (3903) listen on the container's loopback only. The rpc secret, admin token and S3 keys are in Vault.

Endpoint: `http://10.77.0.10:3900`, region `garage` (path-style). Nothing is opened on the host itself: S3 is reachable from the Incus network (the bridge), and from the tailnet through the Tailscale subnet route (ufw routes `tailscale0` → `incusbr0`), which is how WSL gets there, at home and away. The LAN has no route to `10.77.0.0/24`, so LAN devices use Tailscale too.

### Buckets and keys

| Bucket | `wsl` key (AWS CLI profile `homeserver`) | `pgbackrest` key |
|---|---|---|
| `general` | read, write, owner | – |
| `pgbackrest` | read | read, write, owner |

Keys are imported into Garage with fixed IDs and secrets from Vault, so they're the same after a rebuild:

| Key | Vault variables |
|---|---|
| `wsl` | `vault_garage_wsl_key_id`, `vault_garage_wsl_secret_key` |
| `pgbackrest` | `vault_garage_pgbackrest_key_id`, `vault_garage_pgbackrest_secret_key` |

Other roles (pgBackRest, #10) use `garage_s3_endpoint`, `garage_s3_region` and the `pgbackrest` entry of `garage_keys` (`garage_keys | selectattr('name', 'equalto', 'pgbackrest') | first` gives `.id` and `.secret`).

**Add a bucket:** add its name to `garage_buckets` in `vars.yml`, give a key access to it under that key's `buckets:` in `garage_keys`, then `ansible-playbook site.yml --tags garage`. Removing a bucket from the list doesn't delete it (do that by hand, `incus exec garage -- garage bucket delete --yes <name>`), but permissions not listed in `garage_keys` are revoked.

**Add a key:** generate an ID and a secret and put them in Vault:

```bash
echo "GK$(openssl rand -hex 12)"; openssl rand -hex 32
ansible-vault edit inventory/group_vars/all/vault.yml   # vault_garage_<name>_key_id / _secret_key
```

then add an entry (`name`, `id`, `secret`, `buckets`) to `garage_keys` and run `--tags garage`.

**Rotate a key:** generate a **new** ID and secret as above, replace both in Vault, and run `--tags garage`: the new key is imported and given the entry's permissions, then the old key (same `name`, old ID) is deleted. Garage can't change a key's secret, and it never accepts a deleted key ID again, so changing only the secret stops the run with an error and changes nothing. A key whose name isn't in `garage_keys` is left alone.

### The AWS CLI in WSL

The role installs AWS CLI v2 as the user into `~/.local` if it isn't there (official installer, `--install-dir ~/.local/aws-cli --bin-dir ~/.local/bin`), and adds a `homeserver` profile, leaving any other profile alone:

- `~/.aws/config`: `[profile homeserver]` with `region = garage` and `endpoint_url = http://10.77.0.10:3900`
- `~/.aws/credentials`: `[homeserver]` with the `wsl` key (outside the repo, mode 0600)

```bash
aws --profile homeserver s3 ls
aws --profile homeserver s3 cp ./file s3://general/file
export AWS_PROFILE=homeserver   # or for the whole shell
```

SDKs read the same profile (`AWS_PROFILE=homeserver`, or `boto3.Session(profile_name="homeserver")`).

### Rebuilding the container

```bash
incus rebuild images:ubuntu/26.04 garage --force   # or: incus delete --force garage
ansible-playbook site.yml --tags garage
```

The role recreates/reinstalls everything in the container; the objects on `garage-data` are still there. Garage itself is managed inside the container with `incus exec garage -- garage status` (or `bucket list`, `key list`).

### When a container's settings change

Incus applies a new memory cap, process limit or CPU weight for `garage` or `db` while the container runs. A new address, and any other setting that isn't in `incus_live_settings` (`roles/incus/defaults/main.yml`), needs a restart of the container, and the role does it in the same run. It first stops Garage or Postgres and checks that it stopped cleanly. If the container then doesn't shut down within 2 minutes, the role forces it and says so.

If the service doesn't stop cleanly, the run fails, and the container stays up with the service running. Find the cause and apply the role again. The restart stays pending until it's done (`user.needs_restart` in the container's config), so the next run also finishes one that was cut off. The timeouts are in `roles/incus/defaults/main.yml`.

### When Garage or Postgres dies

systemd restarts them 10 seconds after their main process dies. After 10 starts within an hour the service stays down as failed, so that restarting it doesn't become the load. The settings are `service_restart_*` in `inventory/group_vars/all/vars.yml`. The roles write them to `restart.conf` in a directory next to the service, and applying them doesn't restart a running service.

- **A service you stop stays stopped.**
- **A query that uses more memory than `db` has** is killed by the kernel. Postgres then closes all connections and recovers by itself, usually within seconds. systemd leaves it running, so this doesn't count as a start.
- **After it was given up:** find the cause with `incus exec garage -- journalctl -n 50 -u garage`, or for Postgres `incus exec db -- sh -c 'tail -n 50 /var/log/postgresql/*.log'`. Then apply the role, which starts the service again. To do it by hand:

  ```bash
  incus exec garage -- sh -c 'systemctl reset-failed garage; systemctl start garage'
  incus exec db -- sh -c 'systemctl reset-failed postgresql@18-main; systemctl start postgresql@18-main'
  ```
- **Starts by hand count too.** After 10 within an hour systemd refuses the next one, until `systemctl reset-failed`. Applying the role starts the count again.

## PostgreSQL (RDS)

The `database` role (`--tags database`) runs PostgreSQL in its own system container `db`:

- **Container:** `images:ubuntu/26.04`, `limits.memory=512MiB`, `boot.autostart=true`, [first of the containers](#who-goes-first) for the CPU, fixed address **`10.77.0.20`** on `incusbr0` (`db_address` in `inventory/group_vars/all/vars.yml`). `security.nesting=true` is needed: Ubuntu 26.04's systemd runs its services in their own user namespaces, which Incus 6.0's AppArmor profile blocks otherwise (the container hangs at boot with no network).
- **Data:** the custom storage volume `db-data` (pool `default`) is mounted at `/var/lib/postgresql`, so it holds the cluster (`18/main`). The `postgres` account has the fixed uid/gid 450, so a new container owns the files on it.
- **PostgreSQL:** Ubuntu 26.04's package (PostgreSQL 18). Small-RAM settings (`shared_buffers=128MB`, `work_mem=4MB`, `max_connections=30`, …) are `db_settings` in `roles/database/defaults/main.yml`, written to `conf.d/10-homeserver.conf`; other tickets add their own `conf.d` files.
- **Access:** listens on the container's addresses; `pg_hba.conf` allows TCP logins only from `10.77.0.0/24` (`db_hba_networks`), with `scram-sha-256`, plus loopback and peer logins inside the container. Connections from WSL come through the Tailscale subnet router, which SNATs them, so Postgres sees them from the host's bridge address `10.77.0.1` (`inet_client_addr()`), not a `100.x` Tailscale address; the bridge rule covers them. Nothing on the LAN can reach it (ufw routes only `tailscale0` → `incusbr0`).

The second play in `site.yml` configures Postgres *inside* the container. Ansible reaches it with the `community.general.incus` connection through the WSL `incus` client's `homeserver` remote (inventory group `incus_instances`), so the incus role must have set that up first.

### Connecting from WSL

The role puts a portable `psql` in WSL, no sudo: Ubuntu 24.04's `postgresql-client-16` and `libpq5` packages, fetched with `apt-get download` and unpacked under `~/.local/opt/postgresql-client`, with a wrapper at `~/.local/bin/psql`. (A psql 16 client works with the 18 server.) Any other client works too.

```bash
psql "host=10.77.0.20 dbname=app user=app"          # asks for the password
ansible-vault view inventory/group_vars/all/vault.yml | grep vault_db_password_app
```

App connection string: `postgresql://app:<password>@10.77.0.20:5432/app`.

For admin work, become `postgres` inside the container: `incus exec db -- runuser -u postgres -- psql`.

### Adding a database

1. Add a password to Vault: `ansible-vault edit inventory/group_vars/all/vault.yml`, e.g. `vault_db_password_shop: <long random string>` (`openssl rand -hex 24`).
2. Add the role and database in `inventory/group_vars/all/vars.yml`:

   ```yaml
   db_roles:
     - name: shop
       password: "{{ vault_db_password_shop }}"
   db_databases:
     - name: shop
       owner: shop
   ```
3. `ansible-playbook site.yml --tags database`.

Changing a password in Vault and re-applying updates it. Removing an entry does **not** drop the role or database: drop it by hand (`incus exec db -- runuser -u postgres -- dropdb shop`, then `dropuser shop`).

### Changing Postgres settings

Change `db_settings` (`roles/database/defaults/main.yml`) or `pgbackrest_pg_settings` (`roles/pgbackrest/defaults/main.yml`) and apply `--tags database`. Both roles handle it the same way:

- They first have Postgres parse the whole config, and `pg_hba.conf`. A bad value fails the run, and Postgres keeps running on its old settings.
- Then they reload Postgres, or restart it if one of the settings needs that.
- They also ask Postgres whether it uses everything in its files (`roles/database/files/unused-settings.sql`), so a run applies what an earlier failed or interrupted run left behind. `verify` asks the same.

### Rebuilding the container

The data survives deleting the container:

```bash
incus delete --force db
ansible-playbook site.yml --tags database
```

The role sees a cluster on the volume with no config for it in the new container, writes Debian's standard config for it and applies its settings; roles and databases are already there. The data is never moved, so an interrupted rebuild is safe: run the playbook again. Never delete the `db-data` volume (`incus storage volume delete default db-data`) unless you mean to lose the data. CI's `database` job does this rebuild on every push, also interrupts it at every step, and checks that the rows are still there.

Until December 2026 the role set the data aside in `main.adopt` during a rebuild. If one is still there, `verify` fails. The role puts it back if `main` is gone. If both exist, it stops, changes nothing, and says how to find out which one has your data.

`verify` connects from WSL as each declared owner to its database (and writes a temporary row), logs in as every declared role, checks that a wrong password is refused, checks Postgres's own reading of `pg_hba.conf` (TCP only from the allowed networks, all `scram-sha-256`), checks the container's limit, autostart, address and data volume, and checks that no `main.adopt` is left behind.

## Backups and restore (pgBackRest)

The `pgbackrest` role (`--tags pgbackrest`, also part of `--tags database`) runs inside `db`, after the database role:

- **pgBackRest** from Ubuntu 26.04's archive (2.58). Config: `/etc/pgbackrest/pgbackrest.conf` (mode 0640, `postgres`; it holds the S3 secret), stanza **`main`**.
- **Repository:** `s3://pgbackrest/db/` in Garage: `repo1-type=s3`, endpoint `http://10.77.0.10` on port 3900 (`garage_s3_endpoint`; pgBackRest 2.58+ speaks plain HTTP when the endpoint starts with `http://`), region `garage`, path-style URIs, the `pgbackrest` key from Vault. zstd compression, one process.
- **WAL archiving:** `conf.d/20-pgbackrest.conf` sets `archive_mode = on`, `archive_command = 'pgbackrest --stanza=main archive-push %p'` and `archive_timeout = 15min` (so a restore loses at most ~15 minutes of work if Garage was the only copy; an idle server doesn't switch segments). If Garage is unreachable, WAL waits in `pg_wal`; past 4 GiB (`archive-push-queue-max`) pgBackRest drops it rather than fill the shared disk, and point-in-time restore has a gap until the next full backup.
- **Schedule:** `pgbackrest-backup.timer` in `db`, nightly at 02:30 UTC (the container's clock): a **full** backup on Sundays, a **differential** the other nights (`/usr/local/bin/pgbackrest-backup`). `Persistent=true` catches up after the server was off. The first run of the role takes a full backup straight away.
- **Retention** (`vars.yml`): `pgbackrest_retention_full: 2` full backups, `pgbackrest_retention_diff: 6` differentials. WAL is kept back to the oldest full, so point-in-time restore reaches back one to two weeks. pgBackRest expires older backups and WAL after each backup.
- **Changing archive settings** works like the other Postgres settings, see [Changing Postgres settings](#changing-postgres-settings).
- **Rebuilding `db`** works as before: the cluster on `db-data` is adopted, the role reinstalls pgBackRest, rewrites the configs, restarts Postgres with archiving on, and finds the stanza already in Garage (same cluster, same system id).

Day to day (in `db` as `postgres`):

```bash
incus exec db -- runuser -u postgres -- pgbackrest --stanza=main info            # backups, WAL range
incus exec db -- runuser -u postgres -- pgbackrest --stanza=main check           # archiving healthy?
incus exec db -- runuser -u postgres -- pgbackrest --stanza=main --type=full backup   # ad hoc backup
incus exec db -- systemctl list-timers pgbackrest-backup.timer                   # next run
incus exec db -- journalctl -u pgbackrest-backup.service                         # last runs
aws --profile homeserver s3 ls --recursive s3://pgbackrest/db/backup/main/ | tail   # from WSL (read-only key)
```

### Full restore (replace the live cluster)

Restores the latest backup and replays all archived WAL, so you end up at the last archived transaction. This **overwrites** the live cluster.

```bash
incus exec db -- systemctl stop postgresql@18-main
incus exec db -- runuser -u postgres -- pgbackrest --stanza=main --delta restore
incus exec db -- systemctl start postgresql@18-main
incus exec db -- runuser -u postgres -- psql -XAtc 'select pg_is_in_recovery()'   # f once replay is done
```

`--delta` reuses the files that are already right instead of emptying the data directory first. To restore an older backup, add `--set=<label>` (labels from `pgbackrest info`).

### Restore after losing the `db-data` volume

1. Make a new container and volume. This run is **expected to fail** at "Check the repository and WAL archiving", with `ERROR: [028]: backup and archive info files exist but do not match the database`: the new, empty cluster isn't the one in the backups. The backups are left alone.

   ```bash
   ansible-playbook site.yml --tags database
   ```

2. Replace the empty cluster with the latest backup and all archived WAL:

   ```bash
   incus exec db -- systemctl stop postgresql@18-main
   incus exec db -- find /var/lib/postgresql/18/main -mindepth 1 -delete
   incus exec db -- runuser -u postgres -- pgbackrest --stanza=main restore
   incus exec db -- systemctl start postgresql@18-main
   incus exec db -- runuser -u postgres -- psql -XAtc 'select pg_is_in_recovery()'   # f once replay is done
   ```

3. Apply the role again. The first run stopped before it installed the nightly backup timer, so without this there are no new backups.

   ```bash
   ansible-playbook site.yml --tags database
   ansible-playbook verify.yml --tags database
   ```

### Point-in-time restore

The same, with a target. Recovery replays WAL up to the given time and then promotes the cluster (it starts a new timeline; later WAL from the old one is ignored):

```bash
incus exec db -- systemctl stop postgresql@18-main
incus exec db -- runuser -u postgres -- pgbackrest --stanza=main --delta \
  --type=time --target='2026-12-26 14:30:00+00' --target-action=promote restore
incus exec db -- systemctl start postgresql@18-main
```

pgBackRest picks the newest backup taken before the target. Other targets: `--type=xid --target=<xid>`, `--type=lsn --target=<lsn>`, `--type=immediate` (just the end of the backup). After a point-in-time restore, take a full backup (`--type=full backup`) so the new timeline has a fresh starting point.

### Restore into a scratch cluster (live cluster untouched)

To look at old data, or to test a backup, restore into a second data directory in `db` and run it on another port with a tiny config, as `verify` does:

```bash
incus exec db -- runuser -u postgres -- bash -euc '
d=/var/lib/postgresql/scratch; rm -rf $d; mkdir -m 0700 $d
pgbackrest --stanza=main --pg1-path=$d --archive-mode=off \
  --type=time --target="2026-12-26 14:30:00+00" --target-action=promote restore
printf "%s\n" "port = 5499" "listen_addresses = '"''"'" "unix_socket_directories = '"'"'$d'"'"'" \
  "shared_buffers = 16MB" "max_connections = 5" "hot_standby = off" > $d/postgresql.conf
echo "local all all peer" > $d/pg_hba.conf; : > $d/pg_ident.conf
/usr/lib/postgresql/18/bin/pg_ctl -D $d -l $d/scratch.log -w start'
incus exec db -- runuser -u postgres -- psql -h /var/lib/postgresql/scratch -p 5499 app
# afterwards, always:
incus exec db -- runuser -u postgres -- bash -c 'd=/var/lib/postgresql/scratch
/usr/lib/postgresql/18/bin/pg_ctl -D $d -m fast stop; rm -rf $d'
```

`--archive-mode=off` keeps the scratch cluster from archiving into the repository; it listens on a Unix socket only. The container's 512 MiB limit leaves room for one such cluster next to the live one, not more.

`verify` writes marker rows to the live cluster, takes an incremental backup, checks from WSL that the backup is in the `pgbackrest` bucket, writes a row before and after a noted time, restores to that time into a scratch cluster in `db` (`/var/lib/postgresql/verify-restore`, port 5499), checks it has exactly the rows from before the target, and then stops and removes it (in an `always`, so also on failure) and drops the marker table. It also checks that `pgbackrest check` passes with `archive_mode` on, that the timer is enabled and active, and the configured retention.
