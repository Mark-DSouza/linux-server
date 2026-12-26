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
