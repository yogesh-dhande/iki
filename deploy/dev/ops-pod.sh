#!/usr/bin/env bash
# Usage: deploy/dev/ops-pod.sh NAME [IMAGE]
#
# Starts a pod for the dev scripts' management commands (`kubectl exec pod/NAME -c web --
# iki-server ...`) and waits until it runs. It has the web Deployment's build, environment,
# volumes and memory, but none of its labels, so the web Service never sends it traffic. A
# command run in the serving web container instead starts a second Django process inside
# the web server's memory limit. The caller deletes the pod; it stops by itself after six
# hours. IMAGE runs another build of the server than the Deployment's, such as the version
# a release exercise rolls back to.
set -euo pipefail
name=${1:?Name the pod}
image=${2:-}
kc() { kubectl --context kind-iki -n iki "$@"; }

# It idles between commands. CPU requests only place pods, and dev-ci's cluster must place
# on a four-CPU CI runner beside its run pods.
kc get deployment iki-web -o json | jq --arg name "$name" --arg image "$image" '
  {apiVersion: "v1", kind: "Pod", metadata: {name: $name}, spec: .spec.template.spec}
  | .spec.restartPolicy = "Never"
  | .spec.terminationGracePeriodSeconds = 5
  | del(.spec.initContainers)
  | .spec.containers |= map(select(.name == "web")
      | .command = ["sleep"] | .args = ["21600"]
      | (if $image != "" then .image = $image else . end)
      | .resources.requests.cpu = "50m"
      | del(.ports, .startupProbe, .livenessProbe, .readinessProbe, .lifecycle))
' | kc create -f - >/dev/null
kc wait --for=condition=Ready "pod/$name" --timeout=180s >/dev/null
