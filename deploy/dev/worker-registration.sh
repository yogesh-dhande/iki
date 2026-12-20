#!/usr/bin/env bash
# Gives the dev cluster's workers a registration token (see the Tiltfile), the
# way an operator bootstraps a pool: made inside the cluster and stored in the
# Secret the chart reads. Does nothing if the Secret exists; delete it to make
# a new token.
set -euo pipefail
kc() { kubectl --context kind-iki -n iki "$@"; }
if kc get secret iki-worker-registration >/dev/null 2>&1; then
  echo "The workers' registration token is in the iki-worker-registration Secret."
  exit 0
fi
# Not beside the web server, which would share its memory limit (deploy/dev/ops-pod.sh).
ops="iki-registration-ops-$(openssl rand -hex 4)"
trap 'kc delete pod "$ops" --ignore-not-found --wait=false >/dev/null 2>&1 || true' EXIT
"$(dirname "$0")/ops-pod.sh" "$ops"
kc exec "pod/$ops" -c web -- iki-server create_registration_token --operator iki-dev --auto-approve \
    --tier backend --label "Dev backend pool" \
  | kc create secret generic iki-worker-registration --from-file=token=/dev/stdin
