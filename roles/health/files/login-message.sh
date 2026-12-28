#!/bin/sh
# Managed by Ansible (health role). Part of the message at every login: the last
# result of homeserver-health. It only reads files in memory, so it's quick on an
# overloaded server too. A result that is missing or too old is a problem itself.
result=${HEALTH_ROOT:-}/run/homeserver-health/login
units="homeserver-health.timer homeserver-health.service"

checked=
valid_until=
[ ! -r "$result" ] || read -r checked valid_until <"$result"
case $checked$valid_until in
  '' | *[!0-9]*)
    read -r uptime _ <"${HEALTH_ROOT:-}/proc/uptime"
    echo
    echo "*** Health: unknown. No check has finished since the server started, $((${uptime%.*} / 60)) minutes ago ***"
    echo "  The first one comes 3 minutes after a start. See: systemctl status $units"
    exit 0
    ;;
esac

now=$(date +%s)
echo
if [ "$now" -lt "$((checked - 60))" ]; then
  echo "*** Health: unknown. The clock has changed since the last check ***"
elif [ "$now" -gt "$valid_until" ]; then
  echo "*** Health: unknown. The last check was $(((now - checked) / 60)) minutes ago ***"
fi
if [ "$now" -lt "$((checked - 60))" ] || [ "$now" -gt "$valid_until" ]; then
  echo "  See: systemctl status $units. Its last result:"
fi
tail -n +2 "$result"
