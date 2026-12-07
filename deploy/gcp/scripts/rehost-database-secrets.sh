#!/usr/bin/env bash
# Points a deployment's database secrets at another instance (ADR 0375): after a rollback,
# at the point-in-time clone it now serves from. The roles and their passwords came with
# the clone, so only the host changes: a new version of each URI, with the new host. The
# old versions are kept, so going back is adding the old host again. Values go from Secret
# Manager to Secret Manager through files only this user can read.
#
#   deploy/gcp/scripts/rehost-database-secrets.sh <project> <deployment> <database-host>
#
# <database-host> is the database_address output once the clone is adopted. Then run
# create_database_roles (it refreshes the CA Secret for the new instance and finds the roles
# there), and have External Secrets copy the new versions in. Needs gcloud.
set -euo pipefail

if [[ $# -ne 3 ]]; then
  sed -n '8,8p' "$0" >&2
  exit 2
fi
project=$1
deployment=$2
host=$3
[[ $host =~ ^[A-Za-z0-9.-]+$ ]] || { echo "Not a host name: $host" >&2; exit 2; }

umask 077
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

for name in database database-migrator; do
  file="$work/$name"
  gcloud secrets versions access latest --secret "$deployment-$name" --project "$project" --out-file="$file"
  sed -E "s#^(postgres://[^@]+@)[^:/]+(:[0-9]+/)#\1${host}\2#" "$file" >"$file.new"
  if cmp -s "$file" "$file.new"; then
    echo "$deployment-$name already names $host: left as it is."
  else
    gcloud secrets versions add "$deployment-$name" --project "$project" --data-file="$file.new" >/dev/null
    echo "$deployment-$name: now names $host."
  fi
  rm -f "$file" "$file.new"
done
