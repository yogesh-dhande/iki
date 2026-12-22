# shellcheck shell=bash
# What the dev cluster's recovery scripts share (restore-test.sh, release-exercise.sh,
# recovery-standby-test.sh).
# Source it after setting `work` (a scratch directory), `suffix` (this run's), `digest` (the
# serving image's) and `migrate_jobs=()`; it sets `migrate_state` and `CHART`.
# shellcheck disable=SC2154,SC2034 # the sourcing script's variables, and the ones it reads

CHART="$(dirname "${BASH_SOURCE[0]}")/../helm/iki"

# Rollout completion can leave the previous ReplicaSet's pods Running and Ready
# while they terminate. Every ready web pod still serving must agree on the digest.
web_digest() {
  kc get pods -l app.kubernetes.io/component=web -o json | jq -er '
    [.items[]
     | select(.metadata.deletionTimestamp == null)
     | select(any(.status.conditions[]?; .type == "Ready" and .status == "True"))
     | ([.status.containerStatuses[]? | select(.name == "web") | .imageID][0] // "")
     | sub("^.*sha256:"; "sha256:")]
    | unique
    | if length == 1 and (.[0] // "" | test("^sha256:[a-f0-9]{64}$"))
      then .[0] else error("expected one image digest across ready web pods") end'
}

# Succeeds only when it has read all of a pod's logs and searched them without finding the
# secret. The whole log is read before it's searched, so a search that stops at the first
# match can't cut the log short and hide it; and a log it can't read, or a search that
# can't run, fails rather than passing as a clean log.
#   logs_hold_no_secret RESOURCE SECRET  (RESOURCE as kubectl logs takes it: deployment/NAME)
logs_hold_no_secret() {
  local logs found=0
  logs=$(kc logs "$1") || { echo "Couldn't read $1's logs." >&2; return 1; }
  grep -q -F -- "$2" <<<"$logs" || found=$?
  case $found in
    0) echo "$1's logs contain the secret." >&2; return 1 ;;
    1) return 0 ;;
    *) echo "Couldn't search $1's logs for the secret." >&2; return 1 ;;
  esac
}

# Runs the chart's migration Job (templates/migrate-job.yaml) beside the serving web pod, as
# Helm runs it before an upgrade: rendered from the chart with this cluster's values, as the
# Tiltfile renders them. Its database URLs come from the chart's own Secret references.
#   migrate_job NAME [EVIDENCE [IMAGE DIGEST]]
# With an evidence file, the evidence reaches the Job as the chart's evidence Secret; without
# one, the Job has neither evidence nor the dev cluster's recovery override. IMAGE and DIGEST
# are the candidate build (Tilt's reference to it, and its digest); by default the serving
# one. Sets migrate_state to Complete or Failed and writes the logs to $work/NAME.log.
migrate_job() {
  local name="iki-migrate-$1-$suffix" evidence=${2:-} image=${3:-} candidate=${4:-$digest}
  local uid conditions="" deadline=$((SECONDS + 1900)) here
  here=$(dirname "${BASH_SOURCE[0]}")
  local values=(-f "$here/values-dev.yaml")
  if kc get deployment fake-lims >/dev/null 2>&1; then values+=(-f "$here/fixtures/values.yaml"); fi
  local settings=(--set migrate.recovery.overrideReason= --set migrate.recovery.overrideOperator=
    --set "image.digest=$candidate")
  migrate_jobs+=("$name")
  if [[ -n "$evidence" ]]; then
    settings+=(--set "migrate.recovery.evidenceSecret=$name")
    jq -n --arg name "$name" --arg suffix "$suffix" --rawfile evidence "$evidence" '{
      apiVersion: "v1", kind: "Secret", type: "Opaque", immutable: true,
      metadata: {name: $name, labels: {"iki.dev/restore-drill": $suffix}},
      stringData: {"evidence.json": $evidence}
    }' | kc create -f - >/dev/null
  fi
  # The chart names the image by its digest; the pod runs Tilt's reference to the same build.
  if [[ -z "$image" ]]; then
    image=$(kc get deployment iki-web -o jsonpath='{.spec.template.spec.containers[?(@.name=="web")].image}')
  fi
  [[ -n "$image" ]] || fail "could not find the web Deployment's image"
  helm template iki "$CHART" --namespace "$NS" "${values[@]}" "${settings[@]}" \
      --show-only templates/migrate-job.yaml |
    kc create --dry-run=client -o json -f - |
    jq --arg name "$name" --arg image "$image" '
      .metadata.name = $name
      | del(.metadata.annotations)
      | (.spec.template.spec.initContainers[]?, .spec.template.spec.containers[]) |= (.image = $image)
    ' | kc create -f - >/dev/null
  if [[ -n "$evidence" ]]; then
    # The Job owns its Secret, so Kubernetes removes both even if this script can't.
    uid=$(kc get job "$name" -o jsonpath='{.metadata.uid}')
    kc patch secret "$name" --type=merge -p "$(jq -cn --arg name "$name" --arg uid "$uid" \
      '{metadata: {ownerReferences: [{apiVersion: "batch/v1", kind: "Job", name: $name, uid: $uid}]}}')" >/dev/null
  fi
  until [[ " $conditions" == *" Complete "* || " $conditions" == *" Failed "* ]]; do
    ((SECONDS < deadline)) || fail "the migration Job $name didn't finish"
    sleep 2
    conditions=$(kc get job "$name" -o jsonpath='{range .status.conditions[?(@.status=="True")]}{.type}{" "}{end}')
  done
  kc logs "job/$name" --all-containers >"$work/$1.log" 2>&1 || true
  if [[ " $conditions" == *" Complete "* ]]; then migrate_state=Complete; else migrate_state=Failed; fi
}
