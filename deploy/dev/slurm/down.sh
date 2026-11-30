#!/usr/bin/env bash
# make dev-slurm-down: takes the container Slurm cluster away again, as a lab
# decommissions a login node and its cluster: the worker deregisters (so Compute →
# Workers revokes it), the container stops, and the dev images are built again without
# hpc1's template, so MAFFT runs in pods of its own again.
#   deploy/dev/slurm/down.sh [--no-redeploy]   (make dev-down, whose cluster goes too)
set -euo pipefail
root="$(cd "$(dirname "$0")/../../.." && pwd)"
cd "$root"
state=build/dev/slurm
container=iki-dev-slurm
kc() { kubectl --context kind-iki -n iki "$@"; }
say() { printf '\033[1m==>\033[0m %s\n' "$*"; }

if [[ "$(docker inspect -f '{{.State.Running}}' "$container" 2>/dev/null)" == true ]]; then
  say "Deregistering the login node's worker"
  docker exec -u iki "$container" sh -c \
    'kill -TERM "$(cat ~/iki-worker.pid)" 2>/dev/null; /opt/iki/bin/iki-worker deregister' || true
fi
if docker inspect "$container" >/dev/null 2>&1; then
  say "Removing the Slurm cluster ($container)"
  docker rm -f "$container" >/dev/null
fi

was=$(cat "$state/enabled" 2>/dev/null || echo 0)
echo 0 >"$state/enabled" 2>/dev/null || true
if [[ "$was" == 1 && "${1:-}" != --no-redeploy ]] && kc get deploy iki-web >/dev/null 2>&1; then
  if tilt get session >/dev/null 2>&1; then
    say "Tilt is building the dev images without hpc1's template"
  else
    fixtures=0
    if kc get deploy fake-lims >/dev/null 2>&1; then fixtures=1; fi
    for pid in "$state"/forward-*.pid; do # tilt ci forwards the same ports
      [[ -f "$pid" ]] && { kill "$(cat "$pid")" 2>/dev/null || true; }; rm -f "$pid"
    done
    say "Building the dev images without hpc1's template (tilt ci; IKI_DEV_FIXTURES=$fixtures)"
    IKI_DEV_FIXTURES=$fixtures IKI_DEV_SLURM=0 tilt ci --timeout "${DEV_CI_TIMEOUT:-40m}"
  fi
fi

for pid in "$state"/forward-*.pid; do
  [[ -f "$pid" ]] || continue
  say "Stopping the port-forward to localhost:$(basename "$pid" .pid | cut -d- -f2)"
  kill "$(cat "$pid")" 2>/dev/null || true
  rm -f "$pid"
done
