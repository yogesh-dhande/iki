#!/usr/bin/env bash
# Keeps what a failed dev cluster run leaves for finding out why: every pod's logs in
# full, each container's own file, with the logs of a container's previous run when it
# restarted (an OOM-killed SeaweedFS, say); the pods as described, with their last
# states; the events of every namespace; and what the node had left to place pods on.
# `make dev-ci` runs it when a step fails, and so does CI, which keeps the directory.
#   deploy/dev/collect-logs.sh DIR
set -uo pipefail

CONTEXT=kind-iki
dir=${1:?usage: deploy/dev/collect-logs.sh DIR}
mkdir -p "$dir/logs"
kc() { kubectl --context "$CONTEXT" --request-timeout=60s "$@"; }

if ! kc get namespaces >/dev/null 2>&1; then
  echo "The kind-iki cluster doesn't answer: no logs to keep." >"$dir/README"
  exit 0
fi
kc get pods -A -o wide >"$dir/pods.txt" 2>&1
kc describe pods -A >"$dir/pods-described.txt" 2>&1
kc get events -A --sort-by=.lastTimestamp -o wide >"$dir/events.txt" 2>&1
kc get deployments,statefulsets,jobs,services,persistentvolumeclaims -A -o wide >"$dir/objects.txt" 2>&1
kc describe nodes >"$dir/nodes.txt" 2>&1

# One line per container: namespace, pod, container, and how often it restarted.
# shellcheck disable=SC2016 # a Go template's variables, not the shell's
kc get pods -A -o go-template='{{range .items}}{{$ns := .metadata.namespace}}{{$pod := .metadata.name}}{{range .status.initContainerStatuses}}{{$ns}} {{$pod}} {{.name}} {{.restartCount}}
{{end}}{{range .status.containerStatuses}}{{$ns}} {{$pod}} {{.name}} {{.restartCount}}
{{end}}{{end}}' 2>/dev/null | while read -r ns pod container restarts; do
  [[ -n $container ]] || continue
  mkdir -p "$dir/logs/$ns"
  base="$dir/logs/$ns/$pod.$container"
  kc -n "$ns" logs "$pod" -c "$container" --timestamps </dev/null >"$base.log" 2>&1
  if [[ ${restarts:-0} != 0 ]]; then
    kc -n "$ns" logs "$pod" -c "$container" --timestamps --previous </dev/null >"$base.previous.log" 2>&1
  fi
done

echo "Dev cluster logs and events: $(cd "$dir" && pwd)"
