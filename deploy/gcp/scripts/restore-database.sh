#!/usr/bin/env bash
# Clone this deployment's own Cloud SQL instance to a verified point for rollback.
#   deploy/gcp/scripts/restore-database.sh <project> <instance> <source-instance> <point-in-time>
set -euo pipefail

usage() {
  sed -n '3p' "$0" >&2
  exit 2
}
[[ $# -eq 4 ]] || usage
project=$1 instance=$2 from=$3 point=$4
[[ $point =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z$ ]] ||
  { echo "Give the point in time in RFC 3339, in UTC: $point" >&2; exit 2; }

# Its private database name must match the server certificate before adoption.
own_ca() {
  local mode
  mode=$(gcloud sql instances describe "$instance" --project "$project" \
    --format='value(settings.ipConfiguration.serverCaMode)')
  if [[ $mode != GOOGLE_MANAGED_CAS_CA ]]; then
    echo "$instance: its certificate from Certificate Authority Service, as the deployment's database has."
    gcloud sql instances patch "$instance" --project "$project" --server-ca-mode GOOGLE_MANAGED_CAS_CA --quiet
  fi
  gcloud sql instances describe "$instance" --project "$project" --format=json |
    jq -e '[.dnsNames[]? | select(.connectionType == "PRIVATE_SERVICES_ACCESS" and .dnsScope == "INSTANCE")] | length == 1' >/dev/null ||
    { echo "$instance has no name of its own under Private Services Access." >&2; exit 1; }
}

state=$(gcloud sql instances describe "$instance" --project "$project" --format='value(state)' 2>/dev/null || true)
if [[ -n $state ]]; then
  [[ $state == RUNNABLE ]] || { echo "$instance is there, but $state: wait for it, or delete it and run this again." >&2; exit 1; }
  own_ca
  echo "$instance is already there and ready: kept."
  exit 0
fi

gcloud sql instances clone "$from" "$instance" --point-in-time "$point"   --project "$project" --quiet

state=$(gcloud sql instances describe "$instance" --project "$project" --format='value(state)')
[[ $state == RUNNABLE ]] || { echo "$instance was made, but is $state." >&2; exit 1; }
own_ca
echo "$instance: restored to $point from $from. Next: tofu apply, which adopts it."
