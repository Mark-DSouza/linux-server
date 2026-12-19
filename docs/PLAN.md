# Agreed plan: `homecloud`

## Hardware: use what's there, no spending
- Lenovo E41-15: AMD A6-7310 (4 cores, AMD-V), 3.3 GB RAM, 466 GB hard drive, UEFI.
- Wi-Fi for now (Qualcomm QCA9377, power saving off). Switch to Ethernet (Realtek RTL8111) when a cable is bought.
- The battery is dead and will be replaced; then turn on ideapad conservation mode (~60% charge limit).
- Check the BIOS for an option to power on automatically when AC power returns.

## Operating system
- Wipe the whole disk (Windows and Ubuntu 18; nothing to keep).
- Ubuntu Server 26.04 LTS, headless, installed from USB with OpenSSH.
- Hostname `homecloud`, user `mark`. No full-disk encryption.
- Disk: EFI 1 GB · `/` ext4 60 GB (4 GB swap file) · rest (~405 GB) btrfs for the Incus storage pool.
- zram first, swap file as fallback.
- Automatic security updates (unattended-upgrades), no automatic reboot.

## Access
- `root`: SSH key only (for Claude / Ansible automation). No root password login.
- `mark`: key or password (human fallback), `sudo -i` for root.
- Firewall (ufw): SSH only from the home network and Tailscale.
- Tailscale (free plan) for remote access; no router port forwarding. Subnet router advertises the Incus bridge so instances are reachable from WSL.
- DHCP reservation on the router for the Wi-Fi MAC.
- Nothing published to the internet (Cloudflare Tunnel is the later option).

## Services
| AWS | homecloud |
|---|---|
| EC2 | **Incus**: system containers by default, VMs only when needed (1–2 max). `incus` CLI remote from WSL + web UI at `https://homecloud:8443`. |
| S3  | **Garage** in its own Incus container; S3-compatible (AWS CLI and SDKs). |
| RDS | **PostgreSQL** (Ubuntu package) in container `db` (~512 MB limit). Nightly **pgBackRest** backups + WAL archiving to Garage (point-in-time restore). Databases and users declared in Ansible. |

Later, each a separate decision: LocalStack, queues, functions, k3s, off-site backups, monitoring, SSD/RAM upgrade.

## Config as code
- Ansible playbook in this repo, run from WSL.
- Secrets in Ansible Vault; the master password lives in `.vault_pass` (git-ignored).
- Packages from Ubuntu repos wherever possible; Garage from its official release binary.

## Order of work
1. **User:** create the Ubuntu Server 26.04 USB stick and install it (Wi-Fi, OpenSSH, import key).
2. **Claude:** set up Ansible + Vault; bring up the base server (root key, ufw, unattended-upgrades, zram).
3. **User:** create a Tailscale account; sign in on the server and in WSL/Windows.
4. **Claude:** Incus (btrfs pool, web UI), Garage, Postgres + pgBackRest, and the incus CLI remote in WSL.
5. **Both:** end-to-end check: launch a container, `aws s3 cp` to Garage, `psql` to `db`, restore a backup.

## Known limits (accepted)
- Slow hard drive and 3.3 GB RAM limit performance and how much can run at once.
- Backups are on the same disk: they protect against mistakes, not disk failure.
- No working battery: a power cut switches the server off.
