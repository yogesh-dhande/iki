#!/usr/bin/env bash
# Makes the Cloud SQL instance a deployment adopts as its database (restored_database,
# ADR 0375): a point-in-time restore, into the deployment's network and under its key.
#
#   deploy/gcp/scripts/restore-database.sh <project> <instance> <region> <network> \
#     <allocated-range> <kms-key> <edition> <tier> <point-in-time> \
#     (--data-source <ds> | --source-instance <i>)
#
# All of it is what deploy/gcp/production's restore_database output names:
#
# - --data-source: after losing the source's project or credentials, from the recovery
#   copies' vault (Backup and DR's data source for the source's instance), as the recovery
#   administrators, into this project. The vault needs a successful backup at or before
#   the point in time.
# - --source-instance: after a failed upgrade, a clone of the deployment's own instance at
#   the point its deploy record names, beside it. The failed instance is kept.
#
# OpenTofu's provider can't restore from a vault into another project's network or under
# another key, so the restore is made here and adopted by the next apply. It waits until the
# instance is ready, and says so. If the instance is already there, it checks it's ready and
# keeps it. Either way its certificate comes from Certificate Authority Service, as the
# database module's does. Needs gcloud and jq, signed in as whoever may restore (the
# recovery administrators for a vault: Cloud SQL Admin here, Backup and DR Restore User on
# the vault's project).
set -euo pipefail

usage() {
  sed -n '5,7p' "$0" >&2
  exit 2
}
[[ $# -eq 11 ]] || usage
project=$1 instance=$2 region=$3 network=$4 range=$5 key=$6 edition=$7 tier=$8 point=$9 kind=${10} from=${11}
case $kind in
  --data-source | --source-instance) ;;
  *) usage ;;
esac
[[ $point =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z$ ]] ||
  { echo "Give the point in time in RFC 3339, in UTC: $point" >&2; exit 2; }

# Its certificate from Certificate Authority Service, as the database module makes it: only
# then does Cloud SQL give it a name of its own under Private Services Access, which the
# certificate names and the deployment's private zone resolves. A restore from a vault
# doesn't carry the source's CA mode, and the apply that adopts the instance needs the
# name before it can change anything (live run ikic-12072111).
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

if [[ $kind == --data-source ]]; then
  # Into this deployment's VPC, with a private address only, under its own key: the
  # source's network and key are the source's, and gone with it.
  # Into another project, what's given here replaces the source's settings, and gcloud
  # fills in its own defaults for the rest (a db-n1-standard-1 tier, no network): so the
  # instance is described as the database module makes it, its network given for the
  # instance (--network) as well as for the restore (--private-network). The next apply
  # sets the rest.
  gcloud sql instances point-in-time-restore "$from" "$instance" "$point" \
    --project "$project" --region "$region" \
    --private-network "$network" --network "$network" --allocated-ip-range-name "$range" \
    --no-assign-ip --ssl-mode ENCRYPTED_ONLY \
    --edition "$edition" --tier "$tier" --availability-type REGIONAL \
    --disk-encryption-key "$key" --deletion-protection --quiet
else
  # Beside the instance it's cloned from, in its network and range, under its key: a clone
  # keeps the source's settings.
  gcloud sql instances clone "$from" "$instance" --point-in-time "$point" \
    --project "$project" --quiet
fi

state=$(gcloud sql instances describe "$instance" --project "$project" --format='value(state)')
[[ $state == RUNNABLE ]] || { echo "$instance was made, but is $state." >&2; exit 1; }
own_ca
echo "$instance: restored to $point from $from. Next: tofu apply, which adopts it."
