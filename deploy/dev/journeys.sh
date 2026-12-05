#!/usr/bin/env bash
# The lab journeys (deploy/dev/journeys) against the running dev cluster, in Chromium: each
# a whole piece of lab work through Iki's pages. The nightly runs them after the seed
# (make dev-nightly); against a cluster of your own, `make dev-up`, then:
#   deploy/dev/journeys.sh                 # every journey (sets the cluster up if need be)
#   deploy/dev/journeys.sh -k plasmid      # pytest's arguments pick some
# A failed journey prints what its people had on screen, and leaves a screenshot and a
# Playwright trace (`uv run playwright show-trace <zip>`) under build/dev/journeys.
set -euo pipefail

CONTEXT=kind-iki
NS=iki
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=$(cd "$here/../.." && pwd)
kc() { kubectl --context "$CONTEXT" -n "$NS" "$@"; }
fail() { printf '\033[1;31mFAIL\033[0m %s\n' "$*" >&2; exit 1; }

PIDS=()
# Management commands run here, not beside the web server (deploy/dev/ops-pod.sh).
ops="iki-journeys-ops-$(openssl rand -hex 4)"
cleanup() {
  if (( ${#PIDS[@]} )); then
    for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null || true; done
  fi
  kc delete pod "$ops" --ignore-not-found --wait=false >/dev/null 2>&1 || true
}
trap cleanup EXIT

forward() { # forward <target> <local-port> <remote-port>
  kc port-forward "$1" "$2:$3" >/dev/null 2>&1 &
  PIDS+=($!)
  for _ in $(seq 1 50); do
    if nc -z 127.0.0.1 "$2" 2>/dev/null; then return; fi
    sleep 0.2
  done
  fail "port-forward to $1 did not come up"
}

for deployment in $(kc get deploy -o name); do
  kc rollout status "$deployment" --timeout=180s >/dev/null || fail "$deployment did not roll out"
done
web_pod=$(kc get pods -l app.kubernetes.io/component=web -o json | jq -r '
  [.items[] | select(.metadata.deletionTimestamp == null)
            | select([.status.containerStatuses[]?.ready] | all and length > 0)]
  | .[0].metadata.name // empty')
[ -n "$web_pod" ] || fail "no ready web pod"
"$here/ops-pod.sh" "$ops"
forward "pod/$web_pod" 18100 8000
forward svc/keycloak 18180 8080
forward svc/mailpit 18125 8025
# Browsers send uploads straight to object storage, at the address Iki signs them for
# (Tilt's port-forward when it's up).
if ! nc -z 127.0.0.1 8333 2>/dev/null; then forward svc/seaweedfs 8333 8333; fi

evidence=${IKI_JOURNEYS_EVIDENCE:-$root/build/dev/journeys}
rm -rf "$evidence"
mkdir -p "$evidence"
export IKI_JOURNEYS_EVIDENCE=$evidence
export IKI_JOURNEY_IKI_PORT=18100 IKI_JOURNEY_KEYCLOAK_PORT=18180 IKI_JOURNEY_MAILPIT_PORT=18125
export IKI_JOURNEY_WEB="pod/$web_pod" IKI_JOURNEY_OPS="pod/$ops"
cd "$root"
# Not the repository's pytest setup: the journeys use the deployment, not Django's test
# database or the test plugins it builds.
PYTHONPATH=$root uv run --quiet pytest -c /dev/null --rootdir "$root" -p no:django \
  -p no:cacheprovider --import-mode=importlib -v --capture=tee-sys --durations=0 \
  --junitxml="$evidence/junit.xml" deploy/dev/journeys "$@"
