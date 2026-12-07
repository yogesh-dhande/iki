#!/usr/bin/env bash
# Recovering from a lost region (deploy/gcp/production/README.md): copies the lost
# deployment's secrets, from their replicas in this region, into the deployment recovering
# it, so it keeps the same keys. Its database is the lost one's promoted replica, so the
# roles' passwords still hold; the database's URIs are given its host. Values go from
# Secret Manager to Secret Manager through files only this user can read: never through
# OpenTofu's state, a terminal, or a command line. A secret that already has a value is
# left alone, so running it again is safe.
#
#   deploy/gcp/scripts/recover-secrets.sh <project> <lost-deployment> <deployment> <database-host>
#   deploy/gcp/scripts/recover-secrets.sh <project> <lost-deployment> <deployment> <database-host> \
#     --from <escrow-project> <escrow-prefix>
#
# <lost-deployment> is the lost deployment's name (iki-production); <deployment> this one's
# (iki-production-r1); <database-host> its database_address output. The postgres user's
# password isn't copied: put-secrets.sh, run next, sets a new one.
#
# With --from, after losing the source's project or credentials (ADR 0375), the secrets
# come from their escrow in the recovery project (the recovery-copies root's escrow output),
# the latest version of each, into <project>, where the restored deployment runs. There,
# <deployment> may have the lost one's name. Needs gcloud.
set -euo pipefail

if [[ $# -ne 4 && ($# -ne 7 || ${5:-} != --from) ]]; then
  sed -n '10,13p' "$0" >&2
  exit 2
fi
project=$1
lost=$2
deployment=$3
host=$4
from_project=$project
from_prefix=$lost
if [[ $# -eq 7 ]]; then
  from_project=$6
  from_prefix=$7
fi
[[ $from_prefix != "$deployment" || $from_project != "$project" ]] ||
  { echo "The two deployments must have different names." >&2; exit 2; }

umask 077
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

exists() { gcloud secrets describe "$1" --project "${2:-$project}" >/dev/null 2>&1; }

has_value() {
  [[ -n $(gcloud secrets versions list "$1" --project "${2:-$project}" --filter=state=ENABLED \
    --limit=1 --format='value(name)') ]]
}

# postgres://user:password@host:5432/iki, with the host swapped for the new database's.
rehost() { sed -E "s#^(postgres://[^@]+@)[^:/]+(:[0-9]+/)#\1${host}\2#"; }

copied=0
for name in secret-key encryption-keys bundle-signing-key database database-migrator run-secrets email backend-worker-token; do
  from="$from_prefix-$name" to="$deployment-$name" file="$work/$name"
  if ! exists "$from" "$from_project" || ! has_value "$from" "$from_project"; then
    echo "$from: none to copy."
    continue
  fi
  if ! exists "$to"; then
    echo "$to doesn't exist: add $name to optional_secrets and apply, then run this again." >&2
    exit 1
  fi
  if has_value "$to"; then
    echo "$to already has a value: left as it is."
    continue
  fi
  # --out-file writes the value as it is, with no newline added.
  gcloud secrets versions access latest --secret "$from" --project "$from_project" --out-file="$file"
  case $name in
    database | database-migrator) rehost <"$file" >"$file.new" && mv "$file.new" "$file" ;;
  esac
  gcloud secrets versions add "$to" --project "$project" --data-file="$file" >/dev/null
  rm -f "$file"
  echo "$to: copied from $from."
  copied=$((copied + 1))
done

echo "Done: $copied copied. Next: tofu output -raw put_secrets, and run it."
