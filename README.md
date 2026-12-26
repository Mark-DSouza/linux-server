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
inventory/hosts.yml             the one host, by its Tailscale MagicDNS name (LAN fallback inside)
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
- ufw: incoming denied by default; SSH allowed from the home network `192.168.0.0/24` and in on `tailscale0` only.

## Tailscale

`homeserver` joins your tailnet (node name `homeserver`), so you can reach it from anywhere with no router ports open. The `tailscale` role installs Tailscale from its official apt repository (Ubuntu doesn't package it), logs in once with an auth key from Vault, and allows SSH (22) and the Incus API/UI (8443) in on `tailscale0`. It doesn't advertise subnet routes. The server keeps its own DNS (`--accept-dns=false`).

### Manual steps (homelab owner)

1. Create a free account at <https://login.tailscale.com> and turn on MagicDNS (Admin console → DNS; on by default for new tailnets).
2. Install Tailscale on Windows (<https://tailscale.com/download/windows>) and sign in. WSL routes through the Windows client, so nothing is needed inside WSL; MagicDNS names resolve in WSL through Windows.
3. Admin console → Settings → Keys → **Generate auth key** (one-off, not reusable, not ephemeral). Put it in Vault as `vault_tailscale_authkey` with `ansible-vault edit inventory/group_vars/all/vault.yml`.
4. Bootstrap over the LAN, since the node isn't on the tailnet yet:
   `ansible-playbook site.yml --tags tailscale -e ansible_host=192.168.0.62`
5. Admin console → Machines → `homeserver` → **Disable key expiry**, so the server doesn't drop off the tailnet after 180 days.

The auth key is only used for the first login: once the node is logged in, later runs skip `tailscale up`. A used one-off key can stay in Vault; to rejoin a wiped server, generate a new key and replace it.

### Addressing

The inventory uses the full MagicDNS name `homeserver.tail1a72b9.ts.net`, not plain `homeserver`, so a `Host homeserver` entry in `~/.ssh/config` pointing at the LAN address can't send Ansible over the LAN. Both resolve from WSL. To make `ssh root@homeserver` itself go over Tailscale, set that entry's `HostName` to `homeserver.tail1a72b9.ts.net`.

LAN fallback (Tailscale down): add `-e ansible_host=192.168.0.62` to any `ansible-playbook` command, or `ssh root@192.168.0.62`.
