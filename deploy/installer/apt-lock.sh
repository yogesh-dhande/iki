#!/bin/sh
# Run by preflight and embedded by iki-personal before the guest has Python.
# Print only a verified lock path. Never run the daily job or evaluate its text.
set -eu
# Use the system configuration, independent of the invoking user's overrides.
unset APT_CONFIG
script=${1:-/usr/lib/apt/apt.systemd.daily}
[ -r "$script" ] || exit 1
protocol=$(sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e '/^#/d' -e '/^$/d' "$script")
case "$protocol" in
  *'if [ "$1" = "lock_is_held" ]; then
shift
else
eval $(apt-config shell StateDir Dir::State/d)
exec 3>${StateDir}/daily_lock
if ! flock -w 3600 3; then
echo "E: Could not acquire lock" >&2
exit 1
fi
"$0" lock_is_held "$@" 3>&-
exit $?
fi'*) ;;
  *) exit 1 ;;
esac
# apt-config emits a quoted shell assignment. Accept one absolute directory.
state=$(apt-config shell StateDir Dir::State/d)
case "$state" in
  "StateDir='/"*"'") directory=${state#StateDir=\'}; directory=${directory%\'} ;;
  *) exit 1 ;;
esac
case "$directory" in
  *"'"*|*[[:space:]]*) exit 1 ;;
esac
printf '%s/daily_lock\n' "${directory%/}"
