#!/bin/bash
# Managed by Ansible (base role).
#   homeserver-watchdog start <driver> <timeout in seconds>
#   homeserver-watchdog stop
# Load a watchdog driver and have systemd feed it, or stop that. A driver that
# gives no watchdog on this hardware is replaced by softdog, the kernel's software
# watchdog. If that doesn't work either, no watchdog runs, and this fails.
set -euo pipefail

device=${WATCHDOG_SYSFS:-/sys/class/watchdog}/watchdog0

# systemd opens the watchdog, sets this timeout and starts feeding it. With 0 it
# stops the watchdog and closes it. It keeps this setting when it reloads or is
# updated, but not across a reboot: a boot starts without a watchdog.
feed() {
  busctl set-property org.freedesktop.systemd1 /org/freedesktop/systemd1 \
    org.freedesktop.systemd1.Manager RuntimeWatchdogUSec t "$(($1 * 1000000))"
}

# The driver behind the watchdog, or nothing if there is none.
current() {
  if [ ! -e "$device" ]; then
    return
  elif [ "$(cat "$device/identity")" = "Software Watchdog" ]; then
    echo softdog
  else
    basename "$(readlink -f "$device/device/driver/module")"
  fi
}

# Ubuntu blacklists every watchdog driver. That stops the kernel from loading one
# by itself, but not a modprobe by name. A driver can load without finding its
# hardware, so what counts is the device.
load() {
  modprobe "$1" || true
  [ -e "$device" ]
}

start() {
  local driver=$1 timeout=$2 try
  if [ "$(current)" != "$driver" ]; then
    stop
    if [ -e "$device" ]; then
      # One that can't be stopped restarts the server unless it is fed.
      echo "$(current) can't be unloaded and stays in use" >&2
    elif ! load "$driver"; then
      echo "$driver gives no watchdog here, so softdog takes its place" >&2
      load softdog || true
    fi
  fi
  # systemd doesn't say whether it worked, and tries to open it at most every 5 seconds.
  for try in {1..10}; do
    [ -e "$device" ] || break
    feed "$timeout"
    if [ "$(cat "$device/state")" = active ]; then
      echo "systemd feeds the watchdog: $(cat "$device/identity"), $(cat "$device/timeout") seconds"
      return
    fi
    [ "$try" = 10 ] || sleep 1
  done
  feed 0
  echo "No watchdog is running" >&2
  return 1
}

stop() {
  local driver
  feed 0
  driver=$(current)
  [ -z "$driver" ] || modprobe -r "$driver" || true
}

case $#:${1:-} in
  1:stop) stop ;;
  3:start) [[ $3 =~ ^[1-9][0-9]*$ ]] || exit 2; start "$2" "$3" ;;
  *) echo "Usage: $0 start <driver> <timeout in seconds> | stop" >&2; exit 2 ;;
esac
