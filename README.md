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
inventory/hosts.yml             the one host (LAN address until Tailscale is up)
inventory/group_vars/all/
  vars.yml                      plain settings
  vault.yml                     secrets (Ansible Vault, encrypted)
site.yml                        applies the roles in order (base → tailscale → incus → garage → database)
verify.yml                      acceptance checks, run from WSL against the live server
roles/<name>/                   one role per layer
```

To add a layer: create `roles/<name>/`, add it to `site.yml` with a tag of the same name, and add a `Verify: <name>` play to `verify.yml` (before the summary play) whose checks register results as `check_<what>`.

## Workflow (from WSL)

### 1. Install Ansible

```bash
sudo apt install pipx    # if pipx isn't there yet
pipx install --include-deps ansible
pipx ensurepath          # then open a new shell
```

Ansible connects as `root` with your WSL key (`~/.ssh/id_ed25519`), which the installer put on the server. Check with `ssh root@192.168.0.62 true`.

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

## Access

- `root`: SSH key only (password login refused). Ansible and Claude use this.
- `mark`: SSH key or password; `sudo` for root.
- ufw: incoming denied by default; SSH allowed from the home network `192.168.0.0/24` only (Tailscale is added by the tailscale role).

## Host settings (base role)

| What | How | Tag |
|---|---|---|
| Security updates | unattended-upgrades daily; **never restarts on its own**. A pending restart shows in the login message: restart by hand with `sudo reboot`. | `updates` |
| Swap | zram (`ram / 2`, zstd, priority 100) used first; `/swap.img` (3.3 GiB, priority -1) as fallback. | `swap` |
| Lid and sleep | logind ignores the lid (and suspend/hibernate keys); sleep, suspend and hibernate are disallowed and their targets masked. | `power` |
| Wi-Fi power saving | off, set by `homeserver-wifi-powersave-off.service` whenever `wlp2s0` appears. | `wifi` |
| Ethernet | `enp1s0` is optional DHCP: boot doesn't wait for it, and plugging in a cable just works. | `network` |
| Login message | warns when a filesystem is at least `base_disk_warn_percent` (85%) full. `btop` is installed. | `login` |
| Battery | `battery_conservation_mode` in `inventory/group_vars/all/vars.yml` (default `false`). Set it to `true` once the new battery is fitted (charge limit ~60%), then run `ansible-playbook site.yml --tags battery`. | `battery` |

Interface names (`wifi_interface`, `ethernet_interface`) are in `inventory/group_vars/all/vars.yml`; tunables are in `roles/base/defaults/main.yml`.
