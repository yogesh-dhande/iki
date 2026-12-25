#!/usr/bin/env bash
# Run as root in the prepared guest, just before the installer checks the machine.
set -euo pipefail
if ! listeners=$(ss -Hltpn 'sport = :443'); then
  echo "Installer drill failed to check TCP 443 in the guest." >&2
  exit 1
fi
if [[ -n "$listeners" ]]; then
  printf 'Installer drill needs a clean guest. TCP 443 is already in use after preparation.\n%s\n' \
    "$listeners" >&2
  exit 1
fi
