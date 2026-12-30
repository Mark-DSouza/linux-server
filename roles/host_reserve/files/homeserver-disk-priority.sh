#!/bin/bash
# Managed by Ansible (host_reserve role).
# The host's reads and writes go before those of the containers, on the disk that the
# host runs on. Its groups get the highest weight there is, 1000. All others have 100.
# Only the BFQ scheduler knows these weights.
set -euo pipefail
sysfs=${DISK_PRIORITY_SYSFS:-/sys}

root=$(findmnt --noheadings --output=SOURCE /)
# The disk itself, below the partition and LVM.
disks=$(lsblk --noheadings --inverse --raw --output=NAME,TYPE "$root" | awk '$2 == "disk" {print $1}' | sort -u)
[ -n "$disks" ] || { echo "No disk found below $root" >&2; exit 1; }

# Its groups have weights only once it is loaded.
modprobe bfq
for disk in $disks; do
  echo bfq >"$sysfs/block/$disk/queue/scheduler"
done
# systemd does the same with IOWeight=10000, but at a boot it's done with these groups before
# the module is there.
for group in init.scope system.slice user.slice; do
  echo 1000 >"$sysfs/fs/cgroup/$group/io.bfq.weight"
done
echo "The host goes first on: $(paste -sd ' ' <<<"$disks")"
