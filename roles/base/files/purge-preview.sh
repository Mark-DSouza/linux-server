#!/bin/bash
# purge-preview.sh <packages to purge> <metapackages that may go along>
# (managed by Ansible, roles/base). Run on the server. Prints every package that
# apt would remove, one per line, and changes nothing. If that includes a package
# that is in neither list, it prints none, names the unexpected ones and fails.
set -euo pipefail
export LC_ALL=C

read -ra purge <<<"$1"
read -ra along <<<"$2"

# What is there, also if only its configuration is left. apt fails for a package
# that it doesn't know, and dpkg-query ends with 1 for that.
states=$(dpkg-query --show --showformat='${db:Status-Status} ${Package}\n' -- "${purge[@]}" 2>/dev/null) || [ $? -eq 1 ]
mapfile -t there < <(awk 'NF && $1 != "not-installed" {print $2}' <<<"$states")
[ "${#there[@]}" -gt 0 ] || exit 0

answer=$(apt-get --simulate purge -- "${there[@]}")
removed=$(awk '$1 == "Purg" || $1 == "Remv" {print $2}' <<<"$answer")
# apt can also install a package in place of one that others depend on.
installed=$(awk '$1 == "Inst" {print $2 " (installed)"}' <<<"$answer")

# If apt doesn't name them all, its output isn't what this script reads.
missing=$(printf '%s\n' "${there[@]}" | grep -vxF -f <(echo "$removed")) || true
if [ -z "$removed" ] || [ -n "$missing" ]; then
  echo "Can't tell what the purge would remove. apt doesn't say that it removes: ${missing//$'\n'/, }" >&2
  exit 1
fi

unexpected=$(printf '%s\n' "$removed" "$installed" | grep -vxF -f <(printf '%s\n' "${purge[@]}" "${along[@]}" "")) || true
if [ -n "$unexpected" ]; then
  echo "Nothing was removed. The purge would also change these packages, which are on no list: ${unexpected//$'\n'/, }" >&2
  exit 1
fi
echo "$removed"
