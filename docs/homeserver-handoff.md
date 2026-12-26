# Handoff: finish setting up `homeserver`

> **Status (2026-12-26):** where this conflicts with `docs/PLAN.md` (purpose undecided, turning off password login), the plan wins: the user chose to keep the agreed homeserver plan, adjusted to this install. The pendrive restore and slow-boot notes are tracked as issues.

Written 26 Dec 2026. You are Claude Code, running in WSL (Ubuntu) on the user's Windows 10 PC. Your job is to finish setting up an old Lenovo laptop as a home server, managing it over SSH.

## Goal

The user wants Claude to be able to control this machine remotely. What the server will be used for has **not been decided**, so ask before installing any services.

## The server

| Item | Value |
|---|---|
| Hostname | `homeserver` |
| Login | `mark` (the user has the password; never ask for it in chat) |
| Address | `192.168.0.62`, from DHCP over Wi-Fi, so it may change |
| OS | Ubuntu Server 26.04.1 LTS, amd64, UEFI boot |
| Memory | 3.0 GiB usable, 3.3 GiB swap |
| Disk | 500 GB hard drive (WD5000LPCX), LVM, `/` is about 462 GB ext4 |
| Network | Wi-Fi `wlp2s0` is up; Ethernet `enp1s0` has no cable |
| SSH | OpenSSH server installed, password login on, no keys added |

The old Windows and Ubuntu installs were wiped on purpose.

**Why you are not running on the server:** Claude Code's documented minimum is 4 GB of RAM (https://code.claude.com/docs/en/setup). Running from WSL also keeps the server's memory free.

## Status

Done:
- Ubuntu installed. The user logged in at the laptop's own keyboard and ran `ip a` and `free -h`.

Suggested to the user, **not confirmed as done** (check each one):
- First SSH login from the PC.
- Lid-close setting in `/etc/systemd/logind.conf.d/lid.conf`, followed by a reboot.
- DHCP reservation for the server in the router.

Not started: everything under "Next steps" that isn't in the list above.

## Next steps

### 1. Key-based SSH from WSL
1. Check for an existing key in `~/.ssh` before creating one. Don't overwrite anything.
2. The first connection shows a host fingerprint. The user has a photo of the real one: the ED25519 fingerprint starts `SHA256:/Fxas4eK`. Have the user compare the whole string to the photo.
3. The user must run `ssh-copy-id mark@192.168.0.62` in their own terminal, because it asks for the password.
4. Add a `homeserver` entry to `~/.ssh/config`, then test with `ssh -o BatchMode=yes homeserver true`.

### 2. Agree how `sudo` will work
`sudo` asks for a password, which you can't type. Let the user choose:
- They run the `sudo` commands themselves using `ssh -t homeserver`. This is safer.
- They set up passwordless `sudo` for `mark`. This is more convenient, but anyone with the SSH key then has full control of the server.

### 3. Keep it running with the lid closed
Check whether the file exists. If not, create `/etc/systemd/logind.conf.d/lid.conf`:
```
[Login]
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
```
Reboot, then have the user close the lid and confirm SSH still works.

### 4. Turn off SSH password login
Only do this after key login works.
- Look in `/etc/ssh/sshd_config.d/` first. The installer or cloud-init may have left a file there with `PasswordAuthentication yes`. **sshd uses the first value it reads**, so your file must sort before it (for example `10-hardening.conf`).
- Run `sudo sshd -t` before reloading, and confirm the result with `sudo sshd -T | grep -i passwordauthentication`.
- Keep one SSH session open, and test a new login in a second one before closing it.

### 5. Basic upkeep
- Install updates, and check that `unattended-upgrades` is active.
- If you enable `ufw`, allow OpenSSH **before** turning it on.
- Remind the user to reserve the address in their router. The MAC address is in `ip link show wlp2s0`.

### 6. Slow startup (only if it happens again)
The first boot took about three minutes. This may have been one-time setup, or a wait for the unplugged Ethernet port.
- Check with `systemd-analyze blame`.
- If `systemd-networkd-wait-online` is the cause, mark `enp1s0` as `optional: true` in netplan.
- Back up the netplan file first and use `sudo netplan try`. A mistake here cuts off Wi-Fi, and with it SSH.

### 7. Put the user's files back on the pendrive
The 64 GB pendrive still holds the Ubuntu installer. Its original files are backed up on the Windows PC:
- **Backup:** `%USERPROFILE%\Documents\Pendrive backup 2026-12-25` (under `/mnt/c/Users/...` in WSL)
- **Verified size:** 1,358 files, 104 folders, 2,554,392,192 bytes

Steps:
1. Wait until the user is happy that the server works, since the pendrive is the reinstall disk.
2. Identify the drive by size and label. It was `D:` before, but don't assume that.
3. **Ask the user to confirm before formatting.** It erases the drive.
4. exFAT is a sensible format. Formatting needs Windows admin rights, so the user may need to do it in File Explorer.
5. Copy the files back, leaving out the `System Volume Information` folder, which Windows manages itself.
6. Compare the file count and total size, allowing for that folder.
7. Keep the backup until the user says it can go. Then offer to remove the installer leftovers: the Ubuntu ISO in Downloads and Rufus in `Documents\Ubuntu USB`.

## Things to respect

- **Don't run `wsl --shutdown` or `wsl --terminate`.** WSL is the user's main workspace, and it would end your own session.
- Ask before anything destructive, or anything that could cut off SSH. Recovery means going to the laptop.
- Don't open the server to the internet or forward router ports without an explicit decision from the user.
- Keep services light. MicroK8s was judged too heavy for 3 GB.
- The user prefers short, direct instructions, and usually runs admin steps themselves.

## Suggested skills

Use these if they are available in your session:
- **grilling**: before choosing services, to pin down what the server is for, what needs outside access, and what needs backing up. Ideas mentioned so far, none of them decided, are a small website, a database, or hosting the user's GitHub PR review bot.
- **teach**: if the user wants to understand the Linux or networking side rather than just have it done.
- **handoff**: at the end, to record the server's final state.

## First message to the user

Confirm whether SSH from the PC works and whether the lid setting was applied, then start at the first unfinished step.

