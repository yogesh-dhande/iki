#!/usr/bin/env bash
# Escrows a deployment's secrets in its recovery project (ADR 0375): adds the current
# version of each to the recovery-copies root's escrow, so a deployment restored from the
# recovery copies after losing this project or its credentials reads what the restored
# database encrypted and signed, and signs in to it. Run it after put-secrets.sh, and
# again after any secret changes (a rotation, a new email server): each run adds a version,
# and recovery reads the latest. Values go from Secret Manager to Secret Manager through
# files only this user can read, never a terminal or a command line.
#
#   deploy/gcp/scripts/escrow-secrets.sh <project> <deployment> <escrow-project> <escrow-prefix>
#
# <escrow-project> and <escrow-prefix> are the recovery-copies root's escrow output. Run it
# as one of that root's escrow_writers, who may add versions there and nothing more: never
# read, disable or destroy one. Cloud SQL's postgres password isn't escrowed: a restored
# deployment sets its own. Needs gcloud.
set -euo pipefail

if [[ $# -ne 4 ]]; then
  sed -n '10,10p' "$0" >&2
  exit 2
fi
project=$1
deployment=$2
escrow_project=$3
prefix=$4
[[ $escrow_project != "$project" ]] || { echo "Escrow in the recovery project, not this one." >&2; exit 2; }

umask 077
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

has_value() {
  [[ -n $(gcloud secrets versions list "$1" --project "$project" --filter=state=ENABLED \
    --limit=1 --format='value(name)' 2>/dev/null) ]]
}

escrowed=0
for name in secret-key encryption-keys bundle-signing-key database database-migrator run-secrets email backend-worker-token; do
  from="$deployment-$name" file="$work/$name"
  if ! has_value "$from"; then
    echo "$from: no value to escrow."
    continue
  fi
  gcloud secrets versions access latest --secret "$from" --project "$project" --out-file="$file"
  gcloud secrets versions add "$prefix-$name" --project "$escrow_project" --data-file="$file" >/dev/null
  rm -f "$file"
  echo "$from: escrowed as $prefix-$name."
  escrowed=$((escrowed + 1))
done
[[ $escrowed -gt 0 ]] || { echo "Nothing was escrowed: run put-secrets.sh first." >&2; exit 1; }
echo "Done: $escrowed escrowed."
