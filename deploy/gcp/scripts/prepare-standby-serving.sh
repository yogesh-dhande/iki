#!/usr/bin/env bash
# Run under recovery credentials after detaching the subscription.
set -euo pipefail

if [[ $# -ne 2 ]]; then
  echo "Usage: $0 <recovery-project> <instance>" >&2
  exit 2
fi
project=$1
instance=$2

describe() {
  gcloud sql instances describe "$instance" --project "$project" --format=json
}

publisher_attached() {
  jq -r '
    .settings.ipConfiguration.pscConfig
    | if type == "object" then
        [.networkAttachmentUri, .pscNetworkAttachmentUri] | any(. != null and . != "")
      else error("Cloud SQL did not report its PSC configuration")
      end
  '
}

wait_for_operation() {
  local operation
  operation=$(jq -er '.name | strings | select(length > 0)')
  gcloud sql operations wait "$operation" --project "$project" --timeout "$1" --quiet >&2
}

database=$(describe)
attached=$(publisher_attached <<<"$database")
if [[ $attached == true ]]; then
  gcloud beta sql instances patch "$instance" --project "$project" --quiet --async --format=json \
    --clear-psc-network-attachment-uri | wait_for_operation 900
  database=$(describe)
  attached=$(publisher_attached <<<"$database")
  if [[ $attached == true ]]; then
    echo "Cloud SQL still has its publisher network attachment." >&2
    exit 1
  fi
fi

availability=$(jq -er '.settings.availabilityType | strings' <<<"$database")
if [[ $availability != REGIONAL ]]; then
  gcloud sql instances patch "$instance" --project "$project" --quiet --async --format=json \
    --availability-type=REGIONAL | wait_for_operation 1900
  database=$(describe)
fi
attached=$(publisher_attached <<<"$database")
if [[ $attached == true ]] || ! jq -e '
  .state == "RUNNABLE" and .settings.availabilityType == "REGIONAL"
' <<<"$database" >/dev/null; then
  echo "Cloud SQL must be runnable and regional with publisher egress removed." >&2
  exit 1
fi
