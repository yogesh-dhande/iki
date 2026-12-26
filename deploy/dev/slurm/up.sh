#!/usr/bin/env bash
# make dev-slurm: connects the container Slurm cluster `hpc1` (this directory) to the
# running dev cluster, as a lab connects its own (ADR 0133), and leaves it running.
#
#  1. The deployment gets hpc1's Slurm template, and binds the protein plugin's MAFFT
#     environment to it (compute.yaml in slurm/): the dev images are built again with
#     it, by Tilt if it's running, or else by `tilt ci`.
#  2. The cluster's image and a Linux iki-worker are built, or reused.
#  3. The cluster starts in a container, its own login node. Its worker reaches the
#     server and object storage at the addresses the deployment gives workers
#     (iki-web.iki.svc and seaweedfs.iki.svc), which resolve to this machine, where the
#     dev cluster's port-forwards are: its front door, as browsers use it. No
#     NetworkPolicy changes.
#  4. As the operator, `iki-server create_registration_token`: a Container registration
#     token for hpc1. On the login node, `iki-worker register` with it; then the dev
#     admin revokes the token under Compute → Workers, its work done. The worker serves
#     the cluster with `iki-worker start` and IKI_SLURM_WORK_DIR.
#
# Run it again at any time: it does only what isn't done. `make dev-slurm-down` stops it.
set -euo pipefail
root="$(cd "$(dirname "$0")/../../.." && pwd)"
cd "$root"
here=deploy/dev/slurm
state=build/dev/slurm
container=iki-dev-slurm
image=iki-slurm-e2e:dev
kc() { kubectl --context kind-iki -n iki "$@"; }
say() { printf '\033[1m==>\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31mFAIL\033[0m %s\n' "$*" >&2; exit 1; }
connect() { uv run --quiet python -m deploy.dev.slurm.connect "$@"; }
in_cluster() { docker exec -u iki "$container" "$@"; }

# --- The dev cluster ----------------------------------------------------------------
if [[ "$(docker inspect -f '{{.State.Running}}' iki-control-plane 2>/dev/null)" == false ]]; then
  say "Starting the stopped kind cluster"
  docker start iki-control-plane >/dev/null
fi
kc get deploy iki-web >/dev/null 2>&1 || fail "the dev cluster isn't up: run make dev-up (or make dev-ci) first"
fixtures=0
if kc get deploy fake-lims >/dev/null 2>&1; then fixtures=1; fi

# --- 1. The deployment's compute ----------------------------------------------------
mkdir -p "$state"
templated() { # the running server's compute has hpc1's template
  kc exec deploy/iki-web -c web -- python -c "
import sys
from iki_server.runs import catalog
sys.exit('hpc1-batch' not in catalog.compute().templates)" >/dev/null 2>&1
}
if [[ "$(cat "$state/enabled" 2>/dev/null)" != 1 ]]; then echo 1 >"$state/enabled"; fi
if ! templated; then
  if tilt get session >/dev/null 2>&1; then
    say "Tilt is building the dev images with hpc1's Slurm template (deploy/dev/slurm/compute.yaml)"
    for _ in $(seq 1 240); do templated && break; sleep 10; done
  else
    for pid in "$state"/forward-*.pid; do # tilt ci forwards the same ports
      [[ -f "$pid" ]] && { kill "$(cat "$pid")" 2>/dev/null || true; }; rm -f "$pid"
    done
    say "Building the dev images with hpc1's Slurm template (tilt ci; IKI_DEV_FIXTURES=$fixtures)"
    IKI_DEV_FIXTURES=$fixtures IKI_DEV_SLURM=1 tilt ci --timeout "${DEV_CI_TIMEOUT:-40m}"
  fi
  templated || fail "the server doesn't have hpc1's template yet; see Tilt (http://localhost:10350)"
fi
for deployment in iki-web iki-worker iki-tasks; do
  kc rollout status "deploy/$deployment" --timeout=600s >/dev/null
done
say "The deployment has hpc1's template hpc1-batch, and binds iki/protein.alignment-tools to it"

# --- 2. The cluster's image, and its worker -------------------------------------------
worker="$state/iki-worker"
sources=(worker/crates worker/Cargo.lock worker/Dockerfile "$here/Dockerfile" "$here/start.sh"
  "$here"/*.conf)
if [[ ! -x "$worker" ]] || ! docker image inspect "$image" >/dev/null 2>&1 ||
  [[ -n "$(find "${sources[@]}" -newer "$worker" -print -quit)" ]]; then
  say "Building the Slurm cluster's image and a Linux iki-worker (linux/amd64)"
  "$here/build.sh" "$state" >"$state/build.log" 2>&1 || fail "the build failed: see $state/build.log"
fi

# --- 3. The cluster, its own login node -------------------------------------------------
# The front door: Tilt's port-forwards, or this script's own while Tilt isn't running.
forward() { # forward <service> <port>
  if nc -z 127.0.0.1 "$2" 2>/dev/null; then return; fi
  say "Forwarding localhost:$2 to $1 (stopped by make dev-slurm-down)"
  nohup sh -c "trap 'kill \$child 2>/dev/null; exit 0' TERM INT
    while :; do
      kubectl --context kind-iki -n iki port-forward svc/$1 $2:$2 & child=\$!
      wait \$child; sleep 1
    done" >"$state/forward-$2.log" 2>&1 &
  echo $! >"$state/forward-$2.pid"
  for _ in $(seq 1 50); do nc -z 127.0.0.1 "$2" 2>/dev/null && return; sleep 0.2; done
  fail "the port-forward to $1 didn't come up: $(tail -3 "$state/forward-$2.log")"
}
forward iki-web 8000
forward keycloak 8080
forward seaweedfs 8333

running="$(docker inspect -f '{{.State.Running}}' "$container" 2>/dev/null || true)"
if [[ -n "$running" ]] && [[ "$(docker inspect -f '{{.Image}}' "$container")" != "$(docker image inspect -f '{{.Id}}' "$image")" ]]; then
  say "Replacing the Slurm cluster with its new image"
  if [[ "$running" == true ]]; then
    in_cluster /opt/iki/bin/iki-worker deregister 2>/dev/null || true
  fi
  docker rm -f "$container" >/dev/null
  running=
fi
if [[ "$running" == false ]]; then
  say "Starting the stopped Slurm cluster"
  docker start "$container" >/dev/null
elif [[ -z "$running" ]]; then
  say "Starting the Slurm cluster hpc1 ($container)"
  docker run -d --name "$container" --hostname slurm --platform linux/amd64 --privileged \
    --add-host iki-web.iki.svc:host-gateway --add-host seaweedfs.iki.svc:host-gateway \
    --label org.ikisci.dev=slurm "$image" >/dev/null
fi
for _ in $(seq 1 120); do
  if docker exec "$container" sh -c 'sinfo -h -N -o %t | grep -Eq "^(idle|mix|alloc)"' 2>/dev/null; then break; fi
  sleep 2
done
docker exec "$container" scontrol ping >/dev/null 2>&1 || fail "the Slurm cluster didn't start: $(docker logs --tail 20 "$container" 2>&1)"

# The worker, and the deployment's plugins' code: the dev plugins come from local
# directories, which the server can't give workers as bundles (ADR 0059), so the login
# node gets the code the deployment's worker image has, as a site would install it.
changed=0
want=$(shasum -a 256 <"$worker" | cut -d' ' -f1)
have=$(docker exec "$container" sh -c 'sha256sum </opt/iki/bin/iki-worker' 2>/dev/null | cut -d' ' -f1 || true)
if [[ "$want" != "$have" ]]; then
  docker exec "$container" install -d /opt/iki/bin
  docker cp "$worker" "$container:/opt/iki/bin/iki-worker"
  changed=1
fi
# Without the image's plugins.json, which lists the environments built into it: on a
# cluster, jobs run in their environments' images, and the worker has the code alone.
want=$(kc exec deploy/iki-worker -c worker -- cat /opt/iki/plugins/plugins.json | shasum -a 256 | cut -d' ' -f1)
have=$(docker exec "$container" cat /opt/iki/plugins.sha256 2>/dev/null || true)
if [[ "$want" != "$have" ]]; then
  docker exec "$container" sh -c 'rm -rf /opt/iki/plugins && install -d /opt/iki/plugins'
  kc exec deploy/iki-worker -c worker -- tar -C /opt/iki/plugins --exclude ./plugins.json -cf - . |
    docker exec -i "$container" tar -xf - -C /opt/iki/plugins --no-same-owner
  docker exec "$container" sh -c "echo $want >/opt/iki/plugins.sha256"
  changed=1
fi

# --- 4. Registered, as an admin and the login node's administrator would ----------------
env=(IKI_URL=http://iki-web.iki.svc:8000 IKI_ALLOW_HTTP=1 IKI_SLURM_WORK_DIR=/scratch/iki
  IKI_PLUGINS_DIR=/opt/iki/plugins)
saved=$(in_cluster sh -c 'cat ~/.config/iki/worker.json 2>/dev/null' | jq -r '.id // empty' || true)
if [[ -z "$saved" ]] || ! connect registered "$saved"; then
  if [[ -n "$saved" ]]; then
    in_cluster env "${env[@]}" /opt/iki/bin/iki-worker deregister
  fi
  say "Registering the login node: a Container token for hpc1, as the operator makes one"
  token=$(kc exec deploy/iki-web -c web -- iki-server create_registration_token \
    --operator iki-dev --tier container --slurm-cluster hpc1 --auto-approve \
    --expires-in-days 1 --label "hpc1 login node (make dev-slurm)")
  token_id=$(connect token-id "${token: -4}")
  registering=0
  printf '%s' "$token" | docker exec -i -u iki "$container" env "${env[@]}" sh -c '
    umask 077
    credential=$(mktemp)
    trap "rm -f \"$credential\"" EXIT
    cat >"$credential"
    /opt/iki/bin/iki-worker register --token-file "$credential" --name hpc1-login1
  ' || registering=$?
  connect revoke-token "$token_id"
  (( registering == 0 )) || fail "the login node couldn't register"
  changed=1
fi

alive() { in_cluster sh -c 'kill -0 "$(cat ~/iki-worker.pid)"' 2>/dev/null; }
if alive && (( changed )); then
  say "Restarting the login node's worker"
  in_cluster sh -c 'kill -TERM "$(cat ~/iki-worker.pid)"'
  for _ in $(seq 1 60); do alive || break; sleep 1; done
fi
if ! alive; then
  say "Starting the login node's worker: iki-worker start, with IKI_SLURM_WORK_DIR=/scratch/iki"
  before=$(in_cluster sh -c 'touch ~/iki-worker.log && wc -l <~/iki-worker.log')
  docker exec -d -u iki "${env[@]/#/--env=}" "$container" sh -c \
    'echo $$ > ~/iki-worker.pid; exec /opt/iki/bin/iki-worker start >>~/iki-worker.log 2>&1'
  for _ in $(seq 1 60); do
    in_cluster tail -n "+$((before + 1))" /home/iki/iki-worker.log 2>/dev/null |
      grep -q "Waiting for the cluster's jobs" && break
    sleep 1
    alive || fail "the worker stopped: $(in_cluster tail -n 5 /home/iki/iki-worker.log)"
  done
fi
connect online

cat <<INFO

The Slurm cluster hpc1 is connected, and keeps running until make dev-slurm-down.
  Admin → Compute → Slurm     http://localhost:8000/admin/compute/slurm/
  Runs on it                  iki/protein.align_multiple (Align proteins with MAFFT)
  A run, end to end           uv run python -m deploy.dev.slurm.connect check
  The worker's log            docker exec $container tail -f /home/iki/iki-worker.log
  Slurm's queue               docker exec $container squeue
INFO
