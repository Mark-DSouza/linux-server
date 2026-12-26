# Installing Ubuntu Server 26.04 on the laptop

> **Note (2026-12-26):** the actual install differed from this guide: hostname `homeserver`, guided LVM on the whole disk (`/` about 462 GB), and no SSH key imported. `docs/PLAN.md` was adjusted to match, and this guide is kept for a future reinstall.

The one hands-on step (issue #2). Takes about 45 minutes, most of it waiting.
Once it's done, everything else happens over SSH from WSL.

> ⚠️ **This erases the whole disk**: Windows, Ubuntu 18 and every file on them. It was agreed that nothing needs saving.

## What you need

- A USB stick of **8 GB or more**. Everything on it will be erased.
- The Windows PC, to make the USB stick.
- The laptop **plugged into power**. The battery is dead, so unplugging it mid-install will break the install.
- Your Wi-Fi name and password.
- About 45 minutes at the laptop.

---

## 1. Make the USB stick (on Windows)

1. Download **Ubuntu Server 26.04 LTS** from <https://ubuntu.com/download/server>. Choose *Manual server installation*. The file is called something like `ubuntu-26.04.x-live-server-amd64.iso`.
2. *(Recommended)* Check the download isn't damaged. In PowerShell:
   ```powershell
   Get-FileHash .\Downloads\ubuntu-26.04*-live-server-amd64.iso -Algorithm SHA256
   ```
   Compare the result with the `SHA256SUMS` file listed next to the ISO on Ubuntu's release page.
3. Download **Rufus** from <https://rufus.ie> (the portable version is fine) and run it.
4. In Rufus:
   - **Device:** your USB stick. Double-check it's the right one.
   - **Boot selection:** *SELECT* → the Ubuntu ISO.
   - **Partition scheme:** **GPT**. **Target system:** **UEFI (non CSM)**.
   - Click **START**. If it asks *ISO Image mode or DD Image mode*, choose **ISO Image mode**. Accept any prompt to download extra files.
5. When it says **READY**, eject the stick.

## 2. Boot the laptop from the USB stick

1. Shut the laptop down completely. If it's in Ubuntu 18, run `sudo poweroff`. If it's in Windows, hold **Shift** while clicking **Shut down**, so that Windows' Fast Startup doesn't leave it half-asleep.
2. Plug in the USB stick and the power cable.
3. Turn it on and immediately tap **F12** (or **Fn + F12**) over and over to get the boot menu.
   - If that doesn't work, look for a small **Novo button** or pinhole on the side of the laptop. Press it while the laptop is off, then choose *Boot Menu*.
4. Choose the USB stick, listed as something like `EFI USB Device` or the stick's brand name.

### While you're there: check the BIOS (power-on after a power cut)

Before installing, open the BIOS setup: restart and tap **F2** / **Fn + F2**, or use Novo → *BIOS Setup*. Look through the menus, especially **Configuration** and **Power**, for an option such as:
- *Power On with AC Attach*, *AC Power Recovery*, *Restore on AC Power Loss* or *Wake on AC*.

If you find one, **turn it on**. Then the laptop switches itself back on when power returns after a cut. **Note down whether it exists**, because the issue needs that answer.

While you're in the BIOS, also check **Virtualization (AMD-V / SVM)** is **Enabled**, which it currently is. Leave **Secure Boot** as it is, because Ubuntu works with it on or off. Then *Exit → Save Changes* and boot from the USB stick as above.

## 3. Run the installer

At the first screen, choose **Try or Install Ubuntu Server** and wait for it to start. Use the arrow keys, **Tab**, **Space** to tick boxes and **Enter**.

| Screen | What to choose |
|---|---|
| Language | English |
| Installer update available | **Update to the new installer**, if it's offered and you're online. Otherwise continue without updating. |
| Keyboard | Your layout (probably English (US)) |
| Type of installation | **Ubuntu Server**. Not *(minimized)*, which leaves out too many basic tools. Leave *Search for third-party drivers* unticked. |
| **Network** | Your Wi-Fi card (`wlp2s0`) is listed → select it → **Edit Wi-Fi** → choose your network, enter the password → Save. Wait until it shows an IP address (`192.168.0.x`). Ignore the Ethernet port (`enp1s0`), which has no cable. |
| Proxy | Leave blank |
| Ubuntu archive mirror | Leave the default; wait for the mirror test to pass |
| **Storage** | See section 4 below; this is the important one |
| **Profile** | Your name: `Mark` · Server name: **`homecloud`** · Username: **`mark`** · Password: choose a good one and **remember it** (it's your fallback login and `sudo` password) |
| Ubuntu Pro | **Skip for now** |
| **SSH** | ☑ **Install OpenSSH server** · ☑ **Allow password authentication over SSH** · *Import SSH key* → **from GitHub** → GitHub username **`Mark-DSouza`** → confirm the key fingerprint it shows. This is the same key as your WSL key. |
| Featured server snaps | **Select none**. Incus and the rest get installed later by Ansible. |

Then the install runs. When it says **Reboot Now**, choose it. **Remove the USB stick** when you're told to, then press **Enter**.

## 4. Storage (the custom disk layout)

1. Choose **Custom storage layout**, then *Done*.
2. Under *Available devices*, select the disk (**about 465.8G**) → **Reformat**. This erases everything. Confirm.
3. Select the same disk again → **Use As Boot Device**. This creates the EFI partition. If you're asked for a size, use **1G**.
4. Select **free space** under the disk → **Add GPT Partition**:
   - Size: **`60G`**
   - Format: **ext4**
   - Mount: **`/`**
   - → *Create*
5. Select the remaining **free space** → **Add GPT Partition**:
   - Size: **leave empty** (it uses everything that's left, about 404G)
   - Format: **Leave unformatted**
   - → *Create*

   > This empty partition is where Incus will put its btrfs storage pool. Leaving it unformatted is correct.
6. Make sure **no LVM** and **no encryption** are set. (We didn't choose the guided "LVM group" option, so there won't be any.)
7. The summary should look like this:

   | Mount | Size | Type |
   |---|---|---|
   | `/boot/efi` | 1G | fat32 (EFI) |
   | `/` | 60G | ext4 |
   | *(none)* | ~404G | unformatted |

8. *Done* → **Continue** at the "destructive action" warning.

## 5. First boot

1. The laptop starts Ubuntu Server, with a text login prompt and no desktop. That's expected.
2. Log in at the laptop as `mark` with your password, and run:
   ```bash
   ip -br addr show wlp2s0
   ```
   Note the address (`192.168.0.x`). It may be different from the old `192.168.0.62`.
3. You can **close the lid** now if you want, but not before step 6 is done. Until Ansible changes it, closing the lid may still put the laptop to sleep.

## 6. Connect from WSL

The laptop has a new SSH host key, so WSL will refuse to connect to the old address with a *"REMOTE HOST IDENTIFICATION HAS CHANGED"* warning. That's expected after a reinstall. Remove the old entry first:

```bash
ssh-keygen -R 192.168.0.62
ssh mark@<new-ip>          # type "yes" to accept the new host key
```

It should log you in **without asking for a password**, because the key came from GitHub. Check:

```bash
hostnamectl | grep -E 'Static hostname|Operating System'   # → homecloud, Ubuntu 26.04 LTS
lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINT                        # → 1G vfat, 60G ext4 /, ~404G with no FSTYPE
```

## 7. Reserve the IP address on the router

So that `homecloud` keeps the same LAN address:

1. Open your router's admin page (usually <http://192.168.0.1>) and log in. The password is often on a sticker on the router.
2. Find **DHCP reservation**. Depending on the router it may be called *Address Reservation*, *Static Lease* or *Bind IP to MAC*, usually under *LAN* or *DHCP*.
3. Add a reservation:
   - MAC address: **`64:6e:69:fc:08:ff`** (the laptop's Wi-Fi card)
   - IP address: the address from step 5, or another free one in `192.168.0.x`
4. Save. If you picked a different address, run `sudo reboot` on the server so it picks it up.

If you can't log in to the router, skip this. Once Tailscale is set up (issue #5), the name `homecloud` works anyway.

## 8. Report back (to close issue #2)

Tell Claude:

- [ ] The server's LAN IP address
- [ ] Whether the BIOS has a power-on-after-power-cut option, and whether you turned it on
- [ ] Whether the DHCP reservation was made
- [ ] Anything that went differently from this guide

Claude then checks the install over SSH (OS version, hostname, disk layout, key login) and closes issue #2. That unblocks #3.

---

### Troubleshooting

- **The laptop boots straight into the old system or Windows:** the boot menu key wasn't pressed in time. Try again, or use the Novo button.
- **The USB stick doesn't appear in the boot menu:** remake it in Rufus with GPT + UEFI, or try another USB port.
- **No Wi-Fi networks on the Network screen:** wait 30 seconds and go back and forth between screens. If it still shows nothing, continue **without network**, finish the install, then message Claude. Wi-Fi can be set up afterwards from the console.
- **The GitHub key import fails** (for example, no network yet): finish without it. After first boot, at the laptop, run `ssh-import-id gh:Mark-DSouza`.
- **SSH from WSL asks for a password:** the key didn't import. Run `ssh-import-id gh:Mark-DSouza` on the laptop, or use `ssh-copy-id` from a separate (non-Claude) WSL terminal.
