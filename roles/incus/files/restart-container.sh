#!/bin/bash
# restart-container.sh <container> <units> <process> <container's stop timeout> <service's stop timeout>
# (managed by Ansible, roles/incus). Run as root on the server. Restarts a
# container that waits for it: user.needs_restart=true in its config, which is
# removed at the end. So a run that is cut off anywhere is finished by the next.
#
# Its service (systemd units, may be a pattern, and the name of their processes)
# has to stop cleanly first. Only then is it safe to force the container to stop,
# if its shutdown hangs: that happened in CI in December 2026. If the service
# doesn't stop cleanly, the container stays up.
set -euo pipefail

container=$1
units=$2
process=$3
container_limit=$4
service_limit=$5

say() { echo "$container: $*"; }
state() { incus list --format=csv --columns=ns </dev/null | awk -F, -v name="$container" '$1 == name {print $2}'; }
# inside <seconds> <command>...: run it in the container, for at most so long.
inside() {
  timeout --kill-after=10 "$(($1 + 15))" incus exec "$container" -- timeout "$@" </dev/null
}
# Sets alive to yes, no or unknown: whether the service has a process. Asking the
# kernel and not systemd, which may not answer any more. Without its own line in
# the list, ps itself has failed.
look() {
  local list
  alive=unknown
  list=$(inside 30 ps -C "ps,$process" -o stat=) || return 0
  case $(grep -cv '^ *Z' <<<"$list") in
    0) ;;
    1) alive=no ;;
    *) alive=yes ;;
  esac
}
names() {
  inside 30 systemctl list-units --plain --no-legend --state=active,activating,reloading,deactivating "$units" \
    | awk '{print $1}'
}
stopped_cleanly() {
  local unit
  [ -n "$running" ] || return 1
  for unit in $running; do
    [ "$(inside 30 systemctl show --property=Result --value "$unit")" = success ] || return 1
  done
}
# Leave the container as it is, with its service running.
give_up() {
  local unit
  for unit in $running; do inside 120 systemctl start "$unit" || true; done
  look
  case $alive in
    yes) now="is running" ;;
    no) now="is NOT running, and didn't start again" ;;
    *) now="is in an unknown state" ;;
  esac
  say "$1, so the container was not restarted. It is still up, and ${running:-$units} $now."
  say "Its new settings wait for that restart. See what's wrong with: incus exec $container -- journalctl -n 50 -u '$units'"
  say "Then apply the role again."
  exit 1
} >&2

# One run at a time: a script goes on when its Ansible is cut off.
exec 9>"${RESTART_LOCKS:-/run/lock}/homeserver-restart-$container"
flock --wait 900 9 || { say "another run is still restarting it. Apply the role again later." >&2; exit 1; }
if [ "$(incus config get "$container" user.needs_restart </dev/null)" != true ]; then
  say "no restart needed"
  exit 0
fi

how=restarted
if [ "$(state)" = RUNNING ]; then
  look
  before=$alive
  running=$(names) || running=
  inside "$service_limit" systemctl stop "$units" || true
  look
  [ "$alive" = no ] || give_up "$units didn't stop"
  # One that wasn't running has nothing to lose.
  [ "$before" = no ] || stopped_cleanly || give_up "$units didn't stop cleanly"

  started=$SECONDS
  if ! incus stop --timeout "$container_limit" "$container" </dev/null; then
    if [ "$(state)" = RUNNING ]; then
      [ $((SECONDS - started)) -ge "$container_limit" ] || give_up "Incus could not stop it"
      how="its shutdown hung for $container_limit s, so it was forced, after $units had stopped"
      timeout 300 incus stop --force "$container" </dev/null
    fi
  fi
fi
[ "$(state)" = RUNNING ] || incus start "$container" </dev/null
incus config unset "$container" user.needs_restart </dev/null
say "$how"
