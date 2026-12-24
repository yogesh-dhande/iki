#!/usr/bin/env bash
# The release exercise (roadmap row 62ah, ADR 0344) on the dev cluster with dev-ci's fixture
# plugins: upgrade a plugin, find a problem afterwards, and recover the previous version, its
# records, audit history and files, as an operator would, with Iki's own commands.
#
# 1. A scientist enters compound stocks under fixtures/compound_stocks 1.0.0.
# 2. The operator prepares a recovery point, backs the database up after it, restores the
#    backup into an isolated database, and verifies it there (verify_recovery_point).
# 3. The upgrade to 1.1.0 (a new server image, with a data migration) runs as Helm runs it,
#    with that evidence and no override.
# 4. Under 1.1.0 the scientist enters another stock; then a check finds 1.1.0's defect.
# 5. Rollback: the deploy record from the archived audit stream (rollback_point), the
#    deployment fenced, a new database restored from the backup the record names, the
#    manifest's file versions put back (restore_file_versions), the restored database
#    checked with the source image (verify_rollback, check_restore --external --hashes),
#    then served with the source image, its outside effects reconciled.
# 6. 1.0.0 is active, the records and audit history are as they were at the point, the
#    archived stream still holds the failed upgrade's events, and the files match.
#
# It takes about five minutes (258 seconds on the test VM), more than dev-ci can spare, so
# it's its own target (make dev-release-exercise, or make dev-recovery-ci for a fresh
# cluster). It runs nightly, and before merging changes to recovery (deploy/dev/README.md).
# It leaves the cluster serving 1.0.0 on the restored database.
set -euo pipefail

CONTEXT=kind-iki
NS=iki
DB_POD=iki-db-1
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
suffix=$(openssl rand -hex 4)
OPS="iki-release-v1-$suffix"
OPS2="iki-release-v2-$suffix"
POINT_DB="iki_release_point_$suffix"
ROLLBACK_DB="iki_release_rollback_$suffix"
FAILED_DB="iki_release_failed_$suffix"
OPERATOR=deploy/dev
kc() { kubectl --context "$CONTEXT" -n "$NS" "$@"; }
pass() { printf '\033[1;32m  ok\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31mFAIL\033[0m %s\n' "$*" >&2; exit 1; }
psql_() { kc exec "$DB_POD" -c postgres -- psql -v ON_ERROR_STOP=1 -qtAX "$@"; }
now() { python3 -c 'from datetime import datetime, timezone; print(datetime.now(timezone.utc).isoformat())'; }

work=$(mktemp -d)
migrate_jobs=()
building=""
cleanup() {
  if [[ -n "$building" ]]; then kill "$building" 2>/dev/null || true; fi
  if ((${#migrate_jobs[@]})); then
    kc delete job "${migrate_jobs[@]}" --ignore-not-found --wait=false >/dev/null 2>&1 || true
  fi
  kc delete secret,networkpolicy -l "iki.dev/restore-drill=$suffix" --ignore-not-found --wait=false >/dev/null 2>&1 || true
  kc delete pod "$OPS" "$OPS2" --ignore-not-found --wait=false >/dev/null 2>&1 || true
  for db in "$POINT_DB" "$ROLLBACK_DB" "$FAILED_DB"; do
    psql_ -c "DROP DATABASE IF EXISTS $db WITH (FORCE)" >/dev/null 2>&1 || true
  done
  rm -r -f -- "$work"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# shellcheck source=deploy/dev/recovery-lib.sh
source "$here/recovery-lib.sh"

# iki-server in POD against database DB, with the pod's build, environment and keys.
server() {
  local pod=$1 db=$2
  shift 2
  # shellcheck disable=SC2016 # expanded by the pod's shell, from its own environment
  kc exec -i "pod/$pod" -c web -- sh -c \
    'IKI_DATABASE_URL="${IKI_DATABASE_URL%/*}/$0" IKI_DB_POOL=false exec iki-server "$@"' \
    "$db" "$@"
}
# The lab's side (release_exercise.py): STEP in POD against database DB.
lab() {
  # shellcheck disable=SC2016 # expanded by the pod's shell
  kc exec -i "pod/$1" -c web -- sh -c \
    'IKI_DATABASE_URL="${IKI_DATABASE_URL%/*}/$0" IKI_DB_POOL=false IKI_RELEASE_STEP="$1" \
     IKI_RELEASE_ARG="$2" exec iki-server shell' "$2" "$3" "${4:-}" <"$here/release_exercise.py"
}
# Copies a local file into POD, for a command that reads it.
# shellcheck disable=SC2016 # expanded by the pod's shell
put() { kc exec -i "pod/$1" -c web -- sh -c 'cat >"$0"' "$2" <"$3"; }
# The first line of a command's output that is a JSON object with the key $1: its report,
# among its log lines. It reads to the end, so the command never writes to a closed pipe,
# and says what it didn't find.
report() {
  local found
  found=$(jq -R -c --arg key "$1" 'fromjson? | select(type == "object" and has($key))' | awk 'NR == 1')
  if [[ -z "$found" ]]; then
    echo "no report with \"$1\" in the command's output" >&2
    return 1
  fi
  printf '%s\n' "$found"
}

echo "Iki release exercise: upgrade fixtures/compound_stocks 1.0.0 to 1.1.0, then roll back"
kc get deployment fake-lims >/dev/null 2>&1 ||
  fail "the release exercise needs dev-ci's fixture plugins (IKI_DEV_FIXTURES=1)"
kc rollout status deploy/iki-web --timeout=180s >/dev/null
v1_ref=$(kc get deployment iki-web -o jsonpath='{.spec.template.spec.containers[?(@.name=="web")].image}')
v1_digest=$(web_digest) || fail "could not identify the running server image"
digest=$v1_digest
v1_image="iki-server@$v1_digest"

# 1.1.0's image builds meanwhile, as a deployment builds its own: the same server image with
# the lockfile's compound_stocks pin moved to 1.1.0, then loaded into the cluster.
v2_ref="iki-server:release-exercise-$suffix"
(
  cd "$root"
  config="build/dev/release-v2-config"
  overlays=(fixtures)
  if [[ "${IKI_DEV_SLURM:-0}" == 1 ]]; then overlays+=(slurm); fi
  rm -rf "$config" build/dev/release-v2
  uv run --frozen python deploy/dev/config.py "$config" "${overlays[@]}"
  uv run --frozen python - "$config" <<'PY'
import os
import sys
from pathlib import Path

import yaml

config = Path(sys.argv[1])
lock = yaml.safe_load((config / "plugins.lock.yaml").read_text())
upgraded = Path("deploy/dev/fixtures/upgrades/compound_stocks").resolve()
for pin in lock["plugins"]:
    if pin["name"] == "fixtures/compound_stocks":
        pin["local"] = os.path.relpath(upgraded, config.resolve())
        break
else:
    sys.exit("The fixture lockfile doesn't pin fixtures/compound_stocks.")
(config / "plugins.lock.yaml").write_text(yaml.safe_dump(lock, sort_keys=False))
PY
  uv run --frozen iki deploy build "$config" --allow-local --test-only \
    --output build/dev/release-v2/plugins
  docker build -q -f deploy/plugins.Dockerfile --build-arg IKI_SERVER_IMAGE=iki-server-base:dev \
    -t "$v2_ref" build/dev/release-v2
  kind load docker-image "$v2_ref" --name iki
) >"$work/build-v2.log" 2>&1 &
building=$!

# The scientist's files are scanned as the server scans uploads, by clamd, which takes
# connections only from the server's own pods. This run's pods are let in too, while it runs.
kc get networkpolicy iki-clamd -o json | jq --arg suffix "$suffix" '{
  apiVersion: "networking.k8s.io/v1", kind: "NetworkPolicy",
  metadata: {name: "iki-clamd-release-exercise-\($suffix)", labels: {"iki.dev/restore-drill": $suffix}},
  spec: {podSelector: .spec.podSelector, policyTypes: ["Ingress"],
    ingress: [{from: [{podSelector: {matchLabels: {"iki.dev/release-exercise": $suffix}}}],
      ports: .spec.ingress[0].ports}]}
}' | kc create -f - >/dev/null
"$here/ops-pod.sh" "$OPS" "$v1_ref"
kc label pod "$OPS" "iki.dev/release-exercise=$suffix" >/dev/null

# 1. A scientist's stocks under 1.0.0.
lab "$OPS" iki seed | report seeded >"$work/seeded.json"
# The lab's reference data: a version of the execution fixture's volume in each place its
# runs go, which the rollback must find again where the restored database names it.
# dev-ci's checks retire the versions they build, so the exercise builds its own.
lab "$OPS" iki volumes | report requested >"$work/requested.json"
hrids=$(jq -r '.requested | join(",")' "$work/requested.json")
[[ "$(jq '.requested | length' "$work/requested.json")" -ge 3 ]] ||
  fail "the reference volume wasn't asked for in each place: $(cat "$work/requested.json")"
for _ in $(seq 1 120); do
  lab "$OPS" iki built "$hrids" | report built >"$work/built.json"
  if jq -e '[.built[].state] | all(. == "succeeded" or . == "failed" or . == "timed_out" or . == "cancelled")' \
    "$work/built.json" >/dev/null; then
    break
  fi
  sleep 5
done
jq -e '[.built[] | .state == "succeeded" and (.volumes | length > 0)
  and all(.volumes[]; .[1] == "ready") and (.manifests | length > 0)] | all' "$work/built.json" >/dev/null ||
  fail "the reference volume's builds didn't all succeed: $(cat "$work/built.json")"
pass "two Compute admins built the reference volume in $(jq '.built | length' "$work/built.json") places, each recording what it holds"
before_at=$(now)
lab "$OPS" iki snapshot "$before_at" | report history >"$work/before.json"
jq -e '.plugin_version == "1.0.0" and (.stocks | length >= 3)
  and all(.stocks[]; .has_molar_field == false and .certificate_sha256 != null)' \
  "$work/before.json" >/dev/null || fail "1.0.0's stocks weren't entered: $(cat "$work/before.json")"
pass "a scientist entered compound stocks with their certificates under 1.0.0"

# 2. A verified recovery point: marker, backup after it, isolated restore, verification.
read -r marker _ < <(server "$OPS" iki prepare_recovery_point --image "$v1_image" \
  --operator "$OPERATOR" | tail -1)
[[ -n "$marker" ]] || fail "recovery marker was not written"
point=$(now)
backup="dev-pg-dump:release-exercise-$suffix"
kc exec "$DB_POD" -c postgres -- pg_dump --format=custom --dbname=iki >"$work/point.dump"
[[ -s "$work/point.dump" ]] || fail "pg_dump wrote nothing"
psql_ -c "CREATE DATABASE $POINT_DB OWNER iki"
kc exec -i "$DB_POD" -c postgres -- pg_restore --exit-on-error --dbname="$POINT_DB" <"$work/point.dump"
manifest_uri="dev://release-exercise-$suffix/versions.jsonl"
server "$OPS" "$POINT_DB" verify_recovery_point --marker "$marker" --image "$v1_image" \
  --restorable-at "$point" --backup "$backup" --manifest "$manifest_uri" \
  --manifest-output "/tmp/versions-$suffix.jsonl" --evidence-output "/tmp/evidence-$suffix.json" >&2
# The manifest and evidence are archived outside the deployment, here in this run's directory.
kc exec "pod/$OPS" -c web -- cat "/tmp/versions-$suffix.jsonl" >"$work/versions.jsonl"
kc exec "pod/$OPS" -c web -- cat "/tmp/evidence-$suffix.json" >"$work/evidence.json"
psql_ -c "DROP DATABASE $POINT_DB WITH (FORCE)"
jq -e '.files_checked > 0' "$work/evidence.json" >/dev/null || fail "the point pinned no files"
pass "verified a recovery point on an isolated restore, $(jq .files_checked "$work/evidence.json") file versions"

# 3. The upgrade, with that evidence and no override.
wait "$building" || fail "1.1.0's image didn't build: $(tail -30 "$work/build-v2.log")"
building=""
# Its digest as the cluster names it, as for 1.0.0's: from a pod running it.
"$here/ops-pod.sh" "$OPS2" "$v2_ref"
kc label pod "$OPS2" "iki.dev/release-exercise=$suffix" >/dev/null
image_id=$(kc get pod "$OPS2" -o jsonpath='{.status.containerStatuses[?(@.name=="web")].imageID}')
v2_digest="sha256:${image_id##*sha256:}"
[[ "$v2_digest" =~ ^sha256:[a-f0-9]{64}$ && "$v2_digest" != "$v1_digest" ]] ||
  fail "1.1.0's image didn't load as an image of its own"
pass "built 1.1.0's server image, as a deployment builds its own"
# A standalone dev-recovery-ci starts from Tilt's unpinned install. Record the
# serving build with the same verified point before asking about its successor.
if [[ "$(deployed_last)" != "$v1_digest" ]]; then
  migrate_job source "$work/evidence.json"
  [[ "$migrate_state" == Complete ]] || fail "could not record the serving build: $(tail -30 "$work/source.log")"
fi
if ! deployment_preflight "$OPS" "$OPS2" "$v2_digest" >"$work/preflight.json" ||
   ! jq -e '.verdict == "approved" and .approval' "$work/preflight.json" >/dev/null; then
  fail "the candidate did not pass deployment preflight: $(cat "$work/preflight.json")"
fi
pass "the candidate approved the upgrade from the serving build in a read-only preflight"
upgrade_at=$(now)
migrate_job upgrade "$work/evidence.json" "$v2_ref" "$v2_digest" "$work/preflight.json"
[[ "$migrate_state" == Complete ]] || fail "the upgrade refused its verified point: $(tail -30 "$work/upgrade.log")"
attempt=$(sed -n 's/^Deployment audit record \([0-9a-f-]*\)\.$/\1/p' "$work/upgrade.log" | head -1)
[[ -n "$attempt" ]] || fail "the upgrade recorded no deploy record: $(tail -30 "$work/upgrade.log")"
server "$OPS" iki rollback_point --output - | report schema_version >"$work/recorded.json"
jq -e --arg attempt "$attempt" --arg marker "$marker" --arg v1 "$v1_digest" --arg v2 "$v2_digest" '
  .attempt == $attempt and .recovery.marker == $marker and .finished
  and .source.image_digest == $v1 and .candidate.image_digest == $v2
  and .source.plugin_lockfile_sha256 != .candidate.plugin_lockfile_sha256' \
  "$work/recorded.json" >/dev/null || fail "the deploy record isn't the upgrade's: $(cat "$work/recorded.json")"
pass "the upgrade to 1.1.0 started from the verified point, with no override, and recorded it"

# Retain any windows the outgoing tasks runners published before their pods go.
kc logs -l app.kubernetes.io/component=tasks -c tasks --since-time="$upgrade_at" --tail=-1 >"$work/outgoing.log"

# Every Iki workload on the server image moves to 1.1.0's, as Helm's upgrade would.
kc get deployments,cronjobs -o json >"$work/workloads.json"
moved=$(jq -r --arg old "$v1_ref" '.items[]
  | select(any(.. | objects | select(has("image")); .image == $old))
  | "\(.kind | ascii_downcase)/\(.metadata.name)"' "$work/workloads.json")
[[ -n "$moved" ]] || fail "no workload runs the server image $v1_ref"
retag() { # retag OLD NEW: point the moved workloads at another image
  kc get deployments,cronjobs -o json >"$work/workloads.json"
  jq --arg old "$1" --arg new "$2" --arg moved "$moved" '
    ($moved | split("\n")) as $names
    | .items |= map(select("\(.kind | ascii_downcase)/\(.metadata.name)" as $n | $names | index($n)))
    | .items |= map(del(.metadata.resourceVersion, .metadata.managedFields, .status)
        | walk(if type == "object" and has("image") and .image == $old then .image = $new else . end))
  ' "$work/workloads.json" | kc replace -f - >/dev/null
  kc get deployments,cronjobs -o json >"$work/workloads.json"
}
retag "$v1_ref" "$v2_ref"
for name in $moved; do
  if [[ "$name" == deployment/* ]]; then kc rollout status "$name" --timeout=300s >/dev/null; fi
done
[[ "$(web_digest)" == "$v2_digest" ]] || fail "the web pods don't run 1.1.0's image"
pass "the deployment serves 1.1.0"

# 4. Work under 1.1.0, then the check that finds its defect.
lab "$OPS2" iki use | tee "$work/use.log" | report entered >"$work/entered.json"
later=$(jq -r .entered "$work/entered.json")
lab "$OPS2" iki defect | tee "$work/defect.log" | report wrong >"$work/wrong.json" ||
  fail "the check found nothing wrong with 1.1.0"
python3 - "$work/seeded.json" "$work/wrong.json" <<'PY'
import json
import sys

seeded = json.load(open(sys.argv[1]))["seeded"]
wrong = json.load(open(sys.argv[2]))["wrong"]
for hrid in seeded:
    found = wrong.get(hrid)
    assert found, f"{hrid}'s molar concentration was not found wrong"
    ratio = found["expected_mmol_per_l"] / found["recorded_mmol_per_l"]
    assert abs(ratio - 1000) < 1e-6, f"{hrid} is off by {ratio}, not the defect's 1000"
print(f"  {len(seeded)} stocks' molar concentrations are a thousand times too low")
PY
pass "under 1.1.0 a scientist entered $later, and a check found 1.1.0's defect"
kc delete pod "$OPS2" --wait=false >/dev/null

# Wait for the new task runners to publish the scientist's receipt as well.
certificate=$(jq -r .certificate_id "$work/entered.json")
stock=$(jq -r .entity_id "$work/entered.json")
deadline=$((SECONDS + 120))
while true; do
  kc logs -l app.kubernetes.io/component=tasks -c tasks --since-time="$upgrade_at" --tail=-1 >"$work/incoming.log"
  cat "$work/upgrade.log" "$work/outgoing.log" "$work/incoming.log" >"$work/audit-stream.jsonl"
  if jq -Rse --arg id "$certificate" --arg stock "$stock" '
    [split("\n")[] | fromjson? | select(.logger == "iki.audit")] as $lines |
    [$lines[] | select(.event == "stream.checkpoint") | .window_id] as $sealed |
    any($lines[]; .event == "file.added" and .target_id == $id and (.window_id | IN($sealed[]))) and
    any($lines[]; .revision_id and .target_id == $stock and (.window_id | IN($sealed[])))
  ' "$work/audit-stream.jsonl" >/dev/null; then break; fi
  ((SECONDS < deadline)) || fail "the archived stream lacks the certificate or stock revision window"
  sleep 1
done

# 5. Roll back. What to recover, from the archived stream alone.
server "$OPS" iki rollback_point --audit-stream - --output - <"$work/audit-stream.jsonl" |
  report schema_version >"$work/point.json"
cmp -s <(jq -S '.' "$work/point.json") <(jq -S '.' "$work/recorded.json") ||
  fail "the archived stream's deploy record differs from the database's"
[[ "$(jq -r .recovery.backup "$work/point.json")" == "$backup" ]] || fail "the record names another backup"
restorable_at=$(jq -r .recovery.restorable_at "$work/point.json")
pass "the archived audit stream names the point to recover: $backup at $restorable_at"

# The runbook's hold on a CronJob (docs/disaster-recovery.md#fence-the-deployment), or its lift:
# a server-side apply under the fence's own field manager, which Helm upgrades neither conflict
# with nor lift.
hold() {
  local spec='{}' force=()
  [[ "$2" == on ]] && spec='{"suspend":true}' force=(--force-conflicts)
  printf '{"apiVersion":"batch/v1","kind":"CronJob","metadata":{"name":"%s"},"spec":%s}' "$1" "$spec" |
    kc apply --server-side --field-manager=iki-fence "${force[@]}" -f - >/dev/null
}

# Fence: maintenance suspended, Iki's workloads stopped (ADR 0347).
replicas=$(jq -c '[.items[] | select(.kind == "Deployment") | {(.metadata.name): .spec.replicas}] | add' "$work/workloads.json")
for name in $moved; do
  case "$name" in
    cronjob/*) hold "${name#cronjob/}" on ;;
    deployment/*) kc scale "$name" --replicas=0 >/dev/null ;;
  esac
done
for name in $moved; do
  if [[ "$name" == deployment/* ]]; then
    selector=$(kc get "$name" -o json |
      jq -r '.spec.selector.matchLabels | to_entries | map("\(.key)=\(.value)") | join(",")')
    kc wait --for=delete pod -l "$selector" --timeout=5m >/dev/null 2>&1 ||
      [[ -z "$(kc get pods -l "$selector" -o name)" ]] || fail "$name's pods didn't stop"
  fi
done
# A maintenance Job that started before its CronJob was suspended finishes first.
for _ in $(seq 1 150); do
  running=$(kc get jobs -o json | jq --arg moved "$moved" '($moved | split("\n")) as $names
    | [.items[] | select((.status.active // 0) > 0)
       | select(any(.metadata.ownerReferences[]?; .kind == "CronJob"
           and (.name as $owner | $names | index("cronjob/\($owner)"))))] | length')
  ((running == 0)) && break
  sleep 2
done
((running == 0)) || fail "a maintenance Job is still running after the fence"
pass "fenced the deployment: its maintenance suspended and its server workloads stopped"

# A new database, restored from the backup the record names.
psql_ -c "CREATE DATABASE $ROLLBACK_DB OWNER iki"
kc exec -i "$DB_POD" -c postgres -- pg_restore --exit-on-error --dbname="$ROLLBACK_DB" <"$work/point.dump"
put "$OPS" "/tmp/point-$suffix.json" "$work/point.json"
put "$OPS" "/tmp/archived-$suffix.jsonl" "$work/versions.jsonl"
rollback_files=(--rollback-point "/tmp/point-$suffix.json" --manifest "/tmp/archived-$suffix.jsonl")
server "$OPS" "$ROLLBACK_DB" restore_file_versions "${rollback_files[@]}" --operator "$OPERATOR" \
  --reason "Roll compound stocks back to 1.0.0 after the molar concentration defect" >"$work/files.log" ||
  fail "the manifest's file versions couldn't be recovered: $(cat "$work/files.log")"
server "$OPS" "$ROLLBACK_DB" verify_rollback "${rollback_files[@]}" --image "$v1_image" \
  --operator "$OPERATOR" --json | report ok >"$work/rollback.json" ||
  fail "the restored database isn't 1.0.0's point: $(cat "$work/rollback.json")"
server "$OPS" "$ROLLBACK_DB" check_restore --external --hashes --restored-at "$restorable_at" \
  --operator "$OPERATOR" --json | report ok >"$work/restored.json" ||
  fail "the restored database doesn't pass check_restore: $(cat "$work/restored.json")"
pass "restored $backup and checked it with 1.0.0's image: deploy record, build, keys, files and hashes"

# The volume versions the restored database names, read back where runs mount them and
# compared with what each recorded (ADR 0373): with the provisioner's identity, as the
# runbook runs it, from its Deployment's template with 1.0.0's image.
kc get deployment iki-provisioner -o json | jq --arg name "iki-check-volumes-$suffix" \
  --arg image "$v1_ref" --arg db "$ROLLBACK_DB" --arg suffix "$suffix" '{
    apiVersion: "batch/v1", kind: "Job",
    metadata: {name: $name, labels: {"iki.dev/restore-drill": $suffix}},
    spec: {backoffLimit: 0, template: (.spec.template
      | .spec.restartPolicy = "Never"
      | del(.spec.initContainers)
      | .spec.containers = [.spec.containers[] | select(.name == "provisioner")
          | del(.startupProbe, .livenessProbe, .readinessProbe, .lifecycle)
          | .image = $image
          | .command = ["sh", "-c",
              "IKI_DATABASE_URL=\"${IKI_DATABASE_URL%/*}/$0\" IKI_DB_POOL=false exec iki-server check_restore --volumes --only volumes --json",
              $db]])}
  }' | kc create -f - >/dev/null
volume_job="iki-check-volumes-$suffix"
until kc get job "$volume_job" -o jsonpath='{.status.conditions[*].type}' | grep -qE 'Complete|Failed'; do
  sleep 3
done
kc logs "job/$volume_job" | report ok >"$work/volumes.json" ||
  fail "the restored database's volume versions don't read back: $(kc logs "job/$volume_job" | tail -20)"
kc delete job "$volume_job" --wait=false >/dev/null
jq -e '.ok and any(.checks[]; .name == "Volume versions" and .ok and .checked >= 3)' \
  "$work/volumes.json" >/dev/null || fail "the volume versions weren't all read back: $(cat "$work/volumes.json")"
pass "read $(jq '.checks[] | select(.name == "Volume versions") | .checked' "$work/volumes.json") volume versions back from their snapshots, directories and bucket, as recorded"

# The deployment's database is the restored one now, and the attempt's is kept aside: the dev
# stand-in for pointing the deployment at the restored instance. Both renames are one
# transaction, so the deployment never finds no database; a backend that was told to stop
# can still be listed for a moment, so it tries again.
for try in $(seq 1 15); do
  psql_ -d postgres -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity
    WHERE datname IN ('iki', '$ROLLBACK_DB') AND pid <> pg_backend_pid()" >/dev/null
  if psql_ -d postgres -c "BEGIN; ALTER DATABASE iki RENAME TO $FAILED_DB;
      ALTER DATABASE $ROLLBACK_DB RENAME TO iki; COMMIT;" 2>"$work/switch.err"; then
    break
  fi
  ((try < 15)) || fail "couldn't switch to the restored database: $(cat "$work/switch.err")"
  sleep 1
done
retag "$v2_ref" "$v1_ref"
for name in $moved; do
  case "$name" in
    cronjob/*) hold "${name#cronjob/}" off ;;
    deployment/*)
      kc scale "$name" --replicas="$(jq -r --arg n "${name#deployment/}" '.[$n] // 1' <<<"$replicas")" >/dev/null
      ;;
  esac
done
for name in $moved; do
  if [[ "$name" == deployment/* ]]; then kc rollout status "$name" --timeout=300s >/dev/null; fi
done
server "$OPS" iki recovery_mode reconcile --operator "$OPERATOR" \
  --reason "Compare outside receipts after rolling compound stocks back" --json |
  report active >"$work/recovery.json"
accept=()
while IFS= read -r item; do
  if [[ -n "$item" ]]; then accept+=(--accept "$item"); fi
done < <(jq -r '.items[] | select(.outcome == "unresolved") | .id' "$work/recovery.json")
server "$OPS" iki recovery_mode disable --operator "$OPERATOR" "${accept[@]}" \
  --reason "Rolled back to 1.0.0; 1.1.0's work stays held from replay" >/dev/null
pass "the deployment serves the restored database with 1.0.0's image, recovery reconciled"

# 6. What was recovered.
[[ "$(web_digest)" == "$(jq -r .source.image_digest "$work/point.json")" ]] ||
  fail "the web pods don't run the source image the record names"
lab "$OPS" iki snapshot "$before_at" | report history >"$work/after.json"
jq -e --slurpfile before "$work/before.json" --slurpfile point "$work/point.json" '
  .plugin_version == "1.0.0"
  and .lockfile_sha256 == $point[0].source.plugin_lockfile_sha256
  and .stocks == $before[0].stocks
  and .history == $before[0].history
  and .volumes == $before[0].volumes' "$work/after.json" >/dev/null ||
  fail "1.0.0's records or history differ: $(diff <(jq -S . "$work/before.json") <(jq -S . "$work/after.json"))"
pass "1.0.0 is active, and its stocks, certificates, volume versions and audit history are as they were"
python3 - "$work/audit-stream.jsonl" "$attempt" "$later" "$(jq -r .certificate_id "$work/entered.json")" \
  >"$work/failed-events.txt" <<'PY'
import json
import sys

attempt, later, certificate = sys.argv[2], sys.argv[3], sys.argv[4]
events = []
for line in open(sys.argv[1]):
    if line.startswith("{"):
        event = json.loads(line)
        if event.get("logger") == "iki.audit":
            events.append(event)
wanted = {
    "the deploy record": lambda e: e["event"] == "deployment.migration_started"
    and e["audit_id"] == attempt,
    "its finish": lambda e: e["event"] == "deployment.migration_finished"
    and (e.get("data") or {}).get("started") == attempt,
    f"{later}'s certificate": lambda e: e["event"] == "file.added"
    and e.get("target_id") == certificate,
}
for what, matches in wanted.items():
    found = [e["audit_id"] for e in events if matches(e)]
    assert found, f"the archived stream lacks {what}"
    print(found[0])
PY
ids=$(paste -sd, "$work/failed-events.txt" | sed "s/[^,]*/'&'/g")
[[ "$(psql_ -d iki -c "SELECT count(*) FROM iki_audit_event WHERE id::text IN ($ids)")" == 0 ]] ||
  fail "the restored database holds events of the failed upgrade"
pass "the archived stream still holds the failed upgrade's events, which the restored history doesn't"
echo "Release exercise passed in ${SECONDS}s"
