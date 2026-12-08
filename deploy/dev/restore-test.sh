#!/usr/bin/env bash
# The automated restore test (ADR 0099), on the dev cluster: back the database up, restore it
# into a new database, and check the restore with `iki-server check_restore`, against the
# same files bucket and keys. It must hold everything the live database held when the
# backup began, and every file its records name must be in storage. It drops the restored
# database when it's done. Run after `tilt ci` and the e2e checks, so there's data.
#
# Nothing here runs in the serving web container: a management command beside the web
# server would share its memory limit. The commands run in a pod of their own, and the
# guarded migration runs as the chart's own migration Job, as Helm runs it.
set -euo pipefail

CONTEXT=kind-iki
NS=iki
DB_POD=iki-db-1
postgres_major=${1:-${IKI_DEV_POSTGRES_MAJOR:-18}}
RESTORED=iki_restore_test
suffix=$(openssl rand -hex 4)
OPS="iki-restore-ops-$suffix"
kc() { kubectl --context "$CONTEXT" -n "$NS" "$@"; }
pass() { printf '\033[1;32m  ok\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31mFAIL\033[0m %s\n' "$*" >&2; exit 1; }
psql_() { kc exec "$DB_POD" -c postgres -- psql -v ON_ERROR_STOP=1 -qtAX "$@"; }
postgres_run() {
  kc get pod "$DB_POD" -o jsonpath='{.metadata.uid}{"/"}{.status.containerStatuses[?(@.name=="postgres")].restartCount}'
}

work=$(mktemp -d)
migrate_jobs=()
drop() { psql_ -c "DROP DATABASE IF EXISTS $RESTORED WITH (FORCE)" >/dev/null 2>&1 || true; }
cleanup() {
  # A Job takes its pod and evidence Secret with it; the label finds a Secret whose Job never started.
  if ((${#migrate_jobs[@]})); then
    kc delete job "${migrate_jobs[@]}" --ignore-not-found --wait=false >/dev/null 2>&1 || true
  fi
  kc delete secret -l "iki.dev/restore-drill=$suffix" --ignore-not-found --wait=false >/dev/null 2>&1 || true
  kc delete pod "$OPS" --ignore-not-found --wait=false >/dev/null 2>&1 || true
  drop
  rm -r -f -- "$work"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# check_restore with the web pod's build and settings, against the database named $1.
check() {
  local db=$1
  shift
  # shellcheck disable=SC2016 # expanded by the pod's shell, from its own environment
  kc exec "pod/$OPS" -c web -- sh -c \
    'IKI_DATABASE_URL="${IKI_DATABASE_URL%/*}/$0" IKI_DB_POOL=false exec iki-server check_restore --json "$@"' \
    "$db" "$@"
}

# Read the journal through the same pager used by the operator endpoint.
usage() {
  # shellcheck disable=SC2016 # expanded by the pod's shell
  kc exec "pod/$OPS" -c web -- sh -c \
    'IKI_DATABASE_URL="${IKI_DATABASE_URL%/*}/$0" IKI_DB_POOL=false exec iki-server usage_export --cursor "$1"' \
    "$1" "$2" | tail -1
}

# Work on the named copy using the normal deployment identity.
db_command() {
  local db=$1
  shift
  # shellcheck disable=SC2016 # expanded by the pod's shell
  kc exec "pod/$OPS" -c web -- sh -c \
    'IKI_DATABASE_URL="${IKI_DATABASE_URL%/*}/$0" IKI_DB_POOL=false exec iki-server "$@"' \
    "$db" "$@"
}

recovery_fixture() {
  # shellcheck disable=SC2016 # expanded by the pod's shell
  kc exec -i "pod/$OPS" -c web -- sh -c \
    'IKI_DATABASE_URL="${IKI_DATABASE_URL%/*}/$0" IKI_DB_POOL=false \
     IKI_DEV_RECOVERY_STEP="$1" IKI_DEV_RECOVERY_FIXTURE="$2" exec iki-server shell' \
    "$1" "$2" "${3:-}" <"$(dirname "$0")/recovery_fixture.py"
}

# migrate_job, shared with the release exercise.
# shellcheck source=deploy/dev/recovery-lib.sh
source "$(dirname "$0")/recovery-lib.sh"

echo "Iki restore test on PostgreSQL $postgres_major"
actual_major=$(psql_ -d postgres -c "SELECT current_setting('server_version_num')::integer / 10000")
[[ "$actual_major" == "$postgres_major" ]] ||
  fail "the dev cluster uses PostgreSQL $actual_major, but the restore drill expects $postgres_major"
kc rollout status deploy/iki-web --timeout=180s >/dev/null
"$(dirname "$0")/ops-pod.sh" "$OPS"
postgres_at_start=$(postgres_run)
[[ "$postgres_at_start" =~ ^[^/]+/[0-9]+$ ]] || fail "could not identify the running Postgres container"

# What the live deployment holds, just before the backup begins.
check iki --sample 50 >"$work/live.json" || fail "the live deployment doesn't pass check_restore: $(cat "$work/live.json")"
pass "the live deployment passes check_restore"
recovery_fixture iki file-cutoff >/dev/null
pass "materialized the file version at the database cutoff and carried its later receipt"
usage iki "" >"$work/usage-live.json"
fixture=$(recovery_fixture iki stage | tail -1)

image_id=$(kc get pods -l app.kubernetes.io/component=web \
  -o jsonpath='{.items[0].status.containerStatuses[?(@.name=="web")].imageID}')
digest="sha256:${image_id##*sha256:}"
[[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]] || fail "could not identify the running server image"
image="iki-server@$digest"
source_marker=$(kc exec "pod/$OPS" -c web -- iki-server prepare_recovery_point \
  --image "$image" --operator deploy/dev | tail -1)
read -r marker marker_time <<<"$source_marker"
[ -n "$marker_time" ] || fail "recovery marker was not written"
point=$(python3 -c 'from datetime import datetime, timezone; print(datetime.now(timezone.utc).isoformat())')
started=$(date +%s)
kc exec "$DB_POD" -c postgres -- pg_dump --format=custom --dbname=iki >"$work/iki.dump"
size=$(wc -c <"$work/iki.dump" | tr -d ' ')
[ "$size" -gt 0 ] || fail "pg_dump wrote nothing"
pass "backed the database up ($size bytes)"
recovery_fixture iki release "$fixture"
pass "a worker and a webhook receiver completed work after the database snapshot"

drop
psql_ -c "CREATE DATABASE $RESTORED OWNER iki"
kc exec -i "$DB_POD" -c postgres -- pg_restore --exit-on-error --dbname="$RESTORED" <"$work/iki.dump"
pass "restored it into $RESTORED in $(($(date +%s) - started)) seconds"
check "$RESTORED" --restored-at "$point" --operator deploy/dev >"$work/restored.json" ||
  fail "the fenced restore doesn't pass check_restore: $(cat "$work/restored.json")"

usage "$RESTORED" "" >"$work/usage-restored.json"
saved_cursor=$(python3 - "$work/usage-live.json" "$work/usage-restored.json" <<'PY_USAGE'
import json
import sys

with open(sys.argv[1]) as stream:
    before = json.load(stream)
with open(sys.argv[2]) as stream:
    after = json.load(stream)
assert before["deployment_id"] == after["deployment_id"], "usage deployment identity changed"
if before["records"]:
    assert before == after, "the restored usage journal did not replay its first page"
print(before["next_cursor"])
PY_USAGE
)
if [ -n "$saved_cursor" ]; then
  usage "$RESTORED" "$saved_cursor" >"$work/usage-resumed.json"
  python3 - "$saved_cursor" "$work/usage-resumed.json" <<'PY_CURSOR'
import json
import sys

with open(sys.argv[2]) as stream:
    assert json.load(stream)["cursor"] == sys.argv[1], "the restored cursor cannot resume"
PY_CURSOR
fi
pass "the restore keeps the usage identity and previously available cursors"


# Every file's size, and a sample's bytes against their SHA-256.
check "$RESTORED" --hashes --sample 20 >"$work/hashed.json" || fail "the restore's files don't match their SHA-256: $(cat "$work/hashed.json")"
pass "the restore passes check_restore, files' sizes and a sample's SHA-256 too"

python3 - "$work/live.json" "$work/restored.json" <<'EOF'
import json
import sys

def report(path: str) -> dict:
    """The report's line, among the log lines Iki writes to stdout too."""
    for line in open(path):
        if line.startswith("{"):
            found = json.loads(line)
            if "checks" in found:
                return found
    sys.exit(f"no report in {path}")


live, restored = report(sys.argv[1]), report(sys.argv[2])
lost = {
    name: (n, restored["counts"].get(name, 0))
    for name, n in live["counts"].items()
    if restored["counts"].get(name, 0) < n
}
if lost:
    sys.exit(f"the restore holds less than the live deployment did: {lost}")
if (live["data_until"] or "") > (restored["data_until"] or ""):
    sys.exit(f"the restore's data ends at {restored['data_until']}, before {live['data_until']}")
files = {c["name"]: c["checked"] for c in restored["checks"]}["Files in storage"]
if live["counts"]["file_contents"] and not files:
    sys.exit("no file was checked")
print(f"  holds {restored['counts']}; data until {restored['data_until']}; {files} files checked")
EOF
pass "the restore holds everything the live deployment did when the backup began"

# Verify an actual restore with the source deployment's image and keys. Each manifest line
# names the version that was hashed, including those read without a version in the app.
# shellcheck disable=SC2016 # expanded by the pod's shell
kc exec "pod/$OPS" -c web -- sh -ceu '
    temp=$(mktemp -d)
    trap "rm -rf \"$temp\"" EXIT
    IKI_DATABASE_URL="${IKI_DATABASE_URL%/*}/$1" IKI_DB_POOL=false \
      iki-server verify_recovery_point --marker "$2" --image "$3" --restorable-at "$4" \
      --backup dev-pg-dump --manifest dev/versions.jsonl \
      --manifest-output "$temp/versions.jsonl" --evidence-output "$temp/evidence.json" >&2
    cat "$temp/evidence.json"
  ' sh "$RESTORED" "$marker" "$image" "$point" >"$work/evidence.json"
python3 - "$work/evidence.json" <<'EOF2'
import json
import sys

with open(sys.argv[1]) as stream:
    evidence = json.load(stream)
if evidence["files_checked"] < 1:
    sys.exit("verified recovery point did not pin any file versions")
EOF2
pass "verified a recovery point from the restored database and its file versions"

db_command "$RESTORED" recovery_mode reconcile --operator deploy/dev --reason "Inspect the restored copy"
unresolved=$(recovery_fixture "$RESTORED" verify "$fixture" | tail -1)
pass "the fenced restore reported zero worker demand with eligible work waiting"
resume=(recovery_mode disable --operator deploy/dev
  --reason "Dispose of the test copy after proving the completed work will not repeat")
while IFS= read -r item; do
  if [[ -n "$item" ]]; then resume+=(--accept "$item"); fi
done < <(python3 -c 'import json, sys; print("\n".join(json.loads(sys.argv[1])))' "$unresolved")
db_command "$RESTORED" "${resume[@]}"
recovery_fixture "$RESTORED" resumed "$fixture"
pass "reconciled the worker and webhook without repeating them, then resumed the queue"

# The migration Job, as the migrator, must stop before doing any work without evidence,
# unless the database last finished deploying this very build with nothing to migrate
# (ADR 0344, 2026-12-07): so on a fresh cluster, not after this test's own earlier run.
deployed_last() {
  psql_ -d iki -c "SELECT data->'candidate'->>'image_digest' FROM iki_audit_event
    WHERE action='deployment.migration_finished' ORDER BY occurred_at DESC, id DESC LIMIT 1"
}
if [[ "$(deployed_last)" != "$digest" ]]; then
  migrate_job refused
  [[ "$migrate_state" == Failed ]] || fail "migration without recovery evidence was allowed"
  grep -q 'No verified recovery point was supplied' "$work/refused.log" ||
    fail "migration refused for the wrong reason: $(tail -30 "$work/refused.log")"
  pass "the migration Job stopped before writing without evidence"
fi

# shellcheck disable=SC2016 # expanded by the pod's shell
kc exec -i "pod/$OPS" -c web -- sh -ceu '
    evidence=$(mktemp)
    trap "rm -f \"$evidence\"" EXIT
    cat >"$evidence"
    IKI_DB_POOL=false iki-server record_restore_drill --evidence "$evidence" --operator deploy/dev
    iki-server shell -c "from iki_server.core.backup_health import status; h = status(); assert h.pitr == \"disabled\" and h.last_restore_drill_at is not None"
  ' <"$work/evidence.json"
pass "backup health records the drill and reports the dev database has no point-in-time recovery"

# The same Job with the verified evidence, as an upgrade supplies it.
migrate_job migration "$work/evidence.json"
[[ "$(postgres_run)" == "$postgres_at_start" ]] || fail "Postgres restarted during the restore drill"
[[ "$migrate_state" == Complete ]] || fail "migration refused its verified point: $(tail -30 "$work/migration.log")"
grep -q 'Deployment audit record' "$work/migration.log" || fail "migration had no audit record"
pass "the migration Job ran from the verified point and recorded the attempt"

# Run again, it deploys the build the database just finished deploying: nothing to migrate,
# so no evidence and no override, as when a restored deployment leaves recovery mode.
migrate_job unchanged
[[ "$migrate_state" == Complete ]] || fail "the unchanged migration wasn't let through: $(tail -30 "$work/unchanged.log")"
attempt=$(sed -n 's/^Deployment audit record \([0-9a-f-]*\)\.$/\1/p' "$work/unchanged.log" | head -1)
[[ -n "$attempt" && "$(psql_ -d iki -c "SELECT action FROM iki_audit_event WHERE id='$attempt'")" == deployment.unchanged ]] ||
  fail "the unchanged migration wasn't recorded as such: $(tail -30 "$work/unchanged.log")"
pass "the same build with nothing to migrate needed no recovery point, and recorded that"
pass "Postgres stayed up throughout the restore drill"

# Preflight through the candidate command with a read-only session while the web still serves.
kc exec "pod/$OPS" -c web -- iki-server shell -c '
import json
from django.conf import settings
from iki_server.entities import registry
print(json.dumps([settings.IKI_VERSION, settings.IKI_BUILD_REVISION,
                  registry.installed()["lockfile_sha256"]]))
' | tail -1 | jq -e --arg digest "$digest" '{
  source: {image_digest: $digest, version: .[0], build_revision: .[1], plugin_lockfile_sha256: .[2]},
  candidate_image_digest: $digest,
  candidate_plugin_lockfile_sha256: .[2],
  capacity: {available_bytes: 10737418240, evidence: "Dev fixture capacity"}
}' >"$work/preflight-request.json"
for run in 1 2; do
  # shellcheck disable=SC2016 # expanded by the pod's shell
  kc exec -i "pod/$OPS" -c web -- sh -c '
    export IKI_DEPLOYMENT_IMAGE="$1" IKI_DB_POOL=false PGOPTIONS="-c default_transaction_read_only=on"
    exec iki-server deployment_preflight --request /dev/stdin
  ' sh "$image" <"$work/preflight-request.json" >"$work/preflight-$run.json"
  jq -e '.verdict == "approved" and .version_path.status == "direct"
    and .capacity.status == "sufficient" and (.plugins | length > 0)
    and (.migration_plan | last.phase == "plugin_sync")' "$work/preflight-$run.json" >/dev/null
done
jq -S 'del(.capacity.database_bytes, .capacity.required_bytes, .approval)' \
  "$work/preflight-1.json" >"$work/preflight-1.stable"
jq -S 'del(.capacity.database_bytes, .capacity.required_bytes, .approval)' \
  "$work/preflight-2.json" >"$work/preflight-2.stable"
diff -u "$work/preflight-1.stable" "$work/preflight-2.stable"
pass "deployment preflight agrees in successive read-only checks"

# The cutover drill starts pods of its own; free this one's memory first.
kc delete pod "$OPS" --wait=true >/dev/null
"$(dirname "$0")/database-cutover-test.sh" "$work/iki.dump" "$postgres_major"
