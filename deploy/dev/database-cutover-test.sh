#!/usr/bin/env bash
# Exercise both directions using the seeded restore-drill dump and its versioned files.
set -euo pipefail
dump=${1:?Supply the seeded restore-drill dump}
postgres_major=${2:-${IKI_DEV_POSTGRES_MAJOR:-18}}
pg_image=$(jq -er --arg major "$postgres_major" '.[$major].standalone'   "$(dirname "$0")/postgres-images.json") || {
  echo "Select PostgreSQL 17 or 18 for the cutover drill." >&2
  exit 1
}
suffix=$(openssl rand -hex 4)
ops="iki-cutover-ops-$suffix"
pg="iki-cutover-pg-$suffix"
preview="iki-cutover-preview-$suffix"
db="iki_cutover_$suffix"
reader="$db"_reader
returned="$db"_return
neighbor="$db"_neighbor
kc() { kubectl --context kind-iki -n iki "$@"; }
pg_command() {
  local side=$1
  shift
  if [[ $side == shared ]]; then
    kc exec -i iki-db-1 -c postgres -- "$@"
  else
    kc exec -i "$pg" -- "$@"
  fi
}
query() {
  local side=$1 database=$2
  shift 2
  pg_command "$side" psql -XqtA -v ON_ERROR_STOP=1 -U postgres -d "$database" "$@"
}
actual_major=$(query shared postgres -c "SELECT current_setting('server_version_num')::integer / 10000")
if [[ "$actual_major" != "$postgres_major" ]]; then
  echo "The source runs PostgreSQL $actual_major, but the cutover drill expects $postgres_major." >&2
  exit 1
fi
drop() { query "$1" postgres -c "DROP DATABASE IF EXISTS $2 WITH (FORCE)"; }
cleanup() {
  local rc=$?
  if (( rc != 0 )); then
    kc get pods "$pg" "$ops" "$preview" -o wide >&2 || true
    kc logs "$preview" >&2 || true
  fi
  kc delete pod "$preview" "$ops" "$pg" --ignore-not-found >&2 || true
  kc delete service "$pg" --ignore-not-found >&2 || true
  kc delete secret "$preview" --ignore-not-found >&2 || true
  for database in "$db" "$returned" "$neighbor"; do drop shared "$database" || true; done
  query shared postgres -c "DROP ROLE IF EXISTS $reader" || true
  rm -rf -- "$work"
}
work=$(mktemp -d)
trap cleanup EXIT
create() { query "$1" postgres -c "CREATE DATABASE $2 WITH OWNER iki TEMPLATE template0 LOCALE 'C'"; }
restore_dump() { pg_command "$1" pg_restore --exit-on-error -U postgres -d "$2" <"$3"; }
dump_db() { pg_command "$1" pg_dump --format=custom -U postgres -d "$2"; }
fence() { query "$1" postgres -c "ALTER DATABASE $2 SET default_transaction_read_only = on"; }
run() {
  local side=$1 database=$2
  shift 2
  # shellcheck disable=SC2016 # expanded by the pod
  kc exec -i "$ops" -- sh -ceu '
    export IKI_DB_POOL=false IKI_DEPLOYMENT_IMAGE="$3"
    if [ "$1" = shared ]; then
      export IKI_DATABASE_URL="${CUTOVER_SHARED_URI%/*}/$2"
    else
      export IKI_DATABASE_URL="postgres://iki:fixture-cutover@$4/$2"
      export IKI_DB_SSLMODE=disable
    fi
    shift 4
    exec iki-server "$@"
  ' sh "$side" "$database" "$image" "$pg" "$@"
}
assert_failed() {
  local code=$1 result=$2
  shift 2
  if "$@" >"$result"; then
    echo "Expected database cutover failure $code" >&2
    return 1
  fi
  jq -e --arg code "$code" \
    '.verdict == "failed" and .approval == null and .reasons[0].code == $code' "$result" >/dev/null \
    || { cat "$result" >&2; return 1; }
}

jq -n --arg name "$pg" --arg image "$pg_image" '{
  apiVersion: "v1", kind: "Pod", metadata: {name: $name, labels: {fixture: $name}},
  spec: {
    restartPolicy: "Never",
    securityContext: {runAsNonRoot: true, runAsUser: 999, runAsGroup: 999, fsGroup: 999,
                      seccompProfile: {type: "RuntimeDefault"}},
    containers: [{
      name: "postgres", image: $image, ports: [{containerPort: 5432}],
      # Record values stay out of the server log, as in every database Iki sets up (ADR 0395).
      args: ["postgres", "-c", "autovacuum_naptime=1s", "-c", "log_error_verbosity=terse",
             "-c", "log_min_error_statement=panic", "-c", "log_min_duration_statement=-1",
             "-c", "log_parameter_max_length=0", "-c", "log_parameter_max_length_on_error=0"],
      securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: ["ALL"]}},
      env: [{name: "POSTGRES_PASSWORD", value: "fixture-cutover"},
            {name: "POSTGRES_INITDB_ARGS", value: "--locale=C --encoding=UTF8"},
            {name: "PGDATA", value: "/data/db"}],
      volumeMounts: [{name: "data", mountPath: "/data"}]
    }],
    volumes: [{name: "data", emptyDir: {}}]
  }
}' | kc create -f -
kc expose pod "$pg" --port=5432
kc wait --for=condition=Ready "pod/$pg" --timeout=180s
# shellcheck disable=SC2016 # expanded by the database pod
kc exec "$pg" -- sh -ceu '
  for _ in $(seq 1 30); do
    if pg_isready -h 127.0.0.1; then exit 0; fi
    sleep 1
  done
  exit 1
'
query dedicated postgres <<'SQL'
CREATE ROLE iki LOGIN PASSWORD 'fixture-cutover';
CREATE ROLE iki_app LOGIN;
SQL
for side in shared dedicated; do
  query "$side" postgres -c "CREATE ROLE $reader LOGIN PASSWORD 'fixture-preview'"
done
create shared "$neighbor"
query shared "$neighbor" -c "CREATE TABLE sentinel AS SELECT 'unchanged'::text AS value"
neighbor_before=$(query shared "$neighbor" -c 'TABLE sentinel')
create shared "$db"
restore_dump shared "$db" "$dump"

# Use the current build, plugins, storage and keys in pods outside the serving selector.
fixture_pod() {
  kc get deployment iki-web -o json | jq --arg name "$1" --arg image "${IKI_CUTOVER_TEST_IMAGE:-}" '
    {apiVersion: "v1", kind: "Pod", metadata: {name: $name}, spec: .spec.template.spec}
    | .spec.restartPolicy = "Never"
    | .spec.terminationGracePeriodSeconds = 5
    | del(.spec.initContainers)
    | if $image == "" then . else .spec.containers[0].image = $image end
  '
}
fixture_pod "$ops" | jq '
  .spec.containers[0] |= (
    .command = ["sleep"] | .args = ["7200"] | del(.startupProbe, .livenessProbe, .readinessProbe, .lifecycle)
    | .env += [{name: "CUTOVER_SHARED_URI", valueFrom: {secretKeyRef: {name: "iki-db-app", key: "uri"}}}]
  )
' | kc create -f -
kc wait --for=condition=Ready "pod/$ops" --timeout=180s
digest=$(kc get pod "$ops" -o jsonpath='{.status.containerStatuses[0].imageID}')
image="iki-server@sha256:${digest##*sha256:}"
[[ $image =~ @sha256:[a-f0-9]{64}$ ]]

wait_for_session() {
  local side=$1 database=$2 application=$3
  for _ in $(seq 1 30); do
    if [[ $(query "$side" postgres -c "SELECT count(*) FROM pg_stat_activity
      WHERE datname='$database' AND application_name='$application'") == 1 ]]; then
      return
    fi
    sleep 1
  done
  echo "Fixture session $application did not connect to $database" >&2
  return 1
}
# pg_terminate_backend only signals: the backend is listed in pg_stat_activity until it exits.
wait_for_no_session() {
  local side=$1 database=$2 application=$3
  for _ in $(seq 1 30); do
    if [[ $(query "$side" postgres -c "SELECT count(*) FROM pg_stat_activity
      WHERE datname='$database' AND application_name='$application'") == 0 ]]; then
      return
    fi
    sleep 1
  done
  echo "Fixture session $application is still connected to $database" >&2
  return 1
}
# The dedicated primary is ours to configure. Identify the worker as postgres,
# then check the same PID through the seal role's restricted view.
vacuum_pid() {
  query dedicated "$1" -c "SELECT pid FROM pg_stat_progress_vacuum
    JOIN pg_stat_activity USING (datid, datname, pid)
    WHERE datname=current_database() AND relid='cutover_vacuum'::regclass
      AND backend_type='autovacuum worker'"
}
wait_for_vacuum() {
  local pid
  for _ in $(seq 1 30); do
    pid=$(vacuum_pid "$1")
    if [[ -n $pid ]]; then
      [[ $(query dedicated postgres -c "SET ROLE iki; SELECT count(*) FROM pg_stat_activity
        WHERE datname='$1' AND pid=$pid AND backend_type IS NULL AND usesysid IS NULL") == 1 ]] ||
        { echo "Expected autovacuum $pid to have no visible type or session user" >&2; return 1; }
      echo "$pid"
      return
    fi
    sleep 1
  done
  echo "No autovacuum reached cutover_vacuum in $1" >&2
  return 1
}
after_drain() {
  local rc
  for _ in $(seq 1 15); do
    rc=0
    "$@" >"$work/drain-result.json" || rc=$?
    if (( rc == 0 )) || ! jq -e '.reasons[0].code == "sessions_active"' \
      "$work/drain-result.json" >/dev/null; then
      cat "$work/drain-result.json"
      return "$rc"
    fi
    sleep 2
  done
  cat "$work/drain-result.json"
  return "$rc"
}
verify() {
  after_drain run "$to" "$to_db" database_cutover verify --seal "/tmp/cutover-$from-seal.json" \
    --copy-reference "kind://$from/$from_db" --replayed-through "$1"
}
preview_destination() {
  local url host sslmode
  if [[ $to == dedicated ]]; then
    host=$pg
    sslmode=disable
  else
    host=$(kc get secret iki-db-app -o jsonpath='{.data.uri}' | base64 -d | cut -d @ -f 2 | cut -d / -f 1)
    sslmode=$(kc get deploy iki-web -o json | jq -r '.spec.template.spec.containers[0].env[]
      | select(.name == "IKI_DB_SSLMODE").value')
  fi
  url="postgres://$reader:fixture-preview@$host/$to_db"
  kc create secret generic "$preview" --from-file=report.json="$work/approval.json" \
    --from-file=seal.json="$work/seal.json" --dry-run=client -o json |
    jq '.immutable = true' | kc create -f -
  fixture_pod "$preview" | jq --arg url "$url" --arg sslmode "$sslmode" \
    --arg image "$image" --arg secret "$preview" '
    .spec.containers[0] |= (
      .env |= map(select(.name as $n | ["IKI_DATABASE_URL", "IKI_DB_SSLMODE", "IKI_DB_POOL",
        "IKI_DEPLOYMENT_IMAGE", "IKI_RECOVERY_MODE_REASON"] | index($n) | not))
      | .env += [
        {name: "IKI_DATABASE_URL", value: $url}, {name: "IKI_DEPLOYMENT_IMAGE", value: $image},
        {name: "IKI_DB_SSLMODE", value: $sslmode}, {name: "IKI_DB_POOL", value: "false"},
        {name: "IKI_RECOVERY_MODE_REASON", value: "Cutover preview"},
        {name: "IKI_DATABASE_CUTOVER_REPORT", value: "/etc/cutover/report.json"}
      ]
      | .volumeMounts += [{name: "cutover", mountPath: "/etc/cutover", readOnly: true}]
    )
    | .spec.volumes += [{name: "cutover", secret: {secretName: $secret}}]
  ' | kc create -f -
  kc wait --for=condition=Ready "pod/$preview" --timeout=180s
  kc exec "$preview" -- python -c '
import json
from urllib.request import urlopen

with urlopen("http://localhost:8000/healthz/ready", timeout=10) as response:
    assert json.load(response)["checks"]["database_cutover"] == "ok"
'
  kc exec "$preview" -- iki-server database_cutover confirm --seal /etc/cutover/seal.json \
    --approval /etc/cutover/report.json >"$work/confirmed.json" ||
    { cat "$work/confirmed.json" >&2; return 1; }
  jq -e '.verdict == "passed" and .operation == "confirm"' "$work/confirmed.json" >/dev/null
  kc delete pod "$preview" --wait=true
  kc delete secret "$preview"
}

move() {
  from=$1 from_db=$2 to=$3 to_db=$4
  local marker point position saved_tail late vacuum
  run "$from" "$from_db" shell -c "
from iki_server.core import recovery
from iki_server.core.models import UsageJournal
from iki_server.entities.models import Entity
from iki_server.files.models import Blob
from iki_server.plugins.models import PluginState
from iki_server.usage import journal
from iki_server.webhooks.models import Webhook
assert Entity.objects.filter(type__startswith='iki/protein.').exists()
assert PluginState.objects.filter(state='active').exists()
assert Blob.objects.exists()
assert Webhook.objects.exclude(secret='').exists()
if not UsageJournal.objects.get(pk=1).tail:
    journal.append([dict(id='storage:2020-01-01', kind='storage',
                         day='2020-01-01', bucket_bytes=10, database_bytes=20)])
recovery.finish(None, '$image')
"
  query "$from" "$from_db" -c \
    "SET ROLE iki;
     CREATE TABLE IF NOT EXISTS cutover_probe(
       id serial PRIMARY KEY, value text, status varchar(40) NOT NULL DEFAULT 'ready',
       CONSTRAINT cutover_status CHECK (status IN ('ready'::varchar, 'done'::varchar)));
     CREATE INDEX IF NOT EXISTS cutover_ready ON cutover_probe(status)
       WHERE status IN ('ready'::varchar, 'done'::varchar);
     INSERT INTO cutover_probe(value) VALUES ('same')"
  if [[ $from == dedicated ]]; then
    # Leave enough dead pages for a cost-limited vacuum to span the seal.
    # The table is empty in both dumps and on both sides of the comparison.
    query dedicated "$from_db" -c "SET ROLE iki;
      CREATE TABLE cutover_vacuum (v text) WITH (
        autovacuum_vacuum_threshold=0, autovacuum_vacuum_scale_factor=0,
        autovacuum_vacuum_cost_delay=100, autovacuum_vacuum_cost_limit=1);
      INSERT INTO cutover_vacuum SELECT repeat('x',1000) FROM generate_series(1,8192);
      DELETE FROM cutover_vacuum"
  fi
  marker=$(run "$from" "$from_db" prepare_recovery_point --image "$image" \
    --operator deploy/dev | tail -1 | cut -d ' ' -f 1)
  point=$(python3 -c 'from datetime import datetime, timezone; print(datetime.now(timezone.utc).isoformat())')
  dump_db "$from" "$from_db" >"$work/before.dump"
  create "$to" "$to_db"
  restore_dump "$to" "$to_db" "$work/before.dump"
  run "$to" "$to_db" verify_recovery_point --marker "$marker" --image "$image" \
    --restorable-at "$point" --backup "kind:$from_db" --manifest "kind:$from_db/versions.jsonl" \
    --manifest-output "/tmp/cutover-$from-versions.jsonl" --evidence-output "/tmp/cutover-$from-point.json"
  run "$from" "$from_db" read_only_mode enable --operator deploy/dev --reason "Move database"
  run "$from" "$from_db" recovery_mode enable --operator deploy/dev --reason "Drain the writers"

  dump_db "$from" "$from_db" >"$work/lagged.dump"

  pg_command "$from" env PGAPPNAME=iki-cutover-late-writer psql -XqtA -U postgres -d "$from_db" \
    -c 'BEGIN; SELECT pg_sleep(120)' >"$work/late.log" 2>&1 &
  late=$!
  wait_for_session "$from" "$from_db" iki-cutover-late-writer
  [[ $(query "$from" postgres -c "SET ROLE iki; SELECT count(*) FROM pg_stat_activity
    WHERE datname='$from_db' AND application_name='iki-cutover-late-writer'
      AND backend_type IS NULL AND usesysid IS NOT NULL") == 1 ]] ||
    { echo "Expected the late writer's login OID to remain visible to iki" >&2; return 1; }
  fence "$from" "$from_db"
  assert_failed sessions_active "$work/late.json" run "$from" "$from_db" database_cutover seal \
    --operator deploy/dev --recovery-evidence "/tmp/cutover-$from-point.json" \
    --seal-output "/tmp/cutover-$from-refused.json"
  query "$from" postgres -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity
    WHERE datname='$from_db' AND application_name='iki-cutover-late-writer'" >/dev/null
  wait "$late" || true
  wait_for_no_session "$from" "$from_db" iki-cutover-late-writer
  if [[ $from == dedicated ]]; then
    vacuum=$(wait_for_vacuum "$from_db")
  fi
  run "$from" "$from_db" database_cutover seal --operator deploy/dev \
    --recovery-evidence "/tmp/cutover-$from-point.json" \
    --seal-output "/tmp/cutover-$from-seal.json" >"$work/source.json" ||
    { cat "$work/source.json" >&2; return 1; }
  if [[ $from == dedicated ]]; then
    [[ $(vacuum_pid "$from_db") == "$vacuum" ]] ||
      { echo "Autovacuum $vacuum did not span the seal" >&2; return 1; }
    echo "Sealed while autovacuum $vacuum was running with its type hidden from iki"
  fi
  kc exec "$ops" -- cat "/tmp/cutover-$from-seal.json" >"$work/seal.json"
  position=$(jq -er '.source_lsn' "$work/seal.json")
  jq -e '.files.checked > 0 and .state.usage.final_cursor != ""' "$work/seal.json" >/dev/null

  drop "$to" "$to_db"
  create "$to" "$to_db"
  restore_dump "$to" "$to_db" "$work/lagged.dump"
  fence "$to" "$to_db"
  assert_failed target_behind "$work/behind.json" verify 0/0
  assert_failed marker_missing "$work/no-marker.json" verify "$position"

  dump_db "$from" "$from_db" >"$work/final.dump"
  drop "$to" "$to_db"
  create "$to" "$to_db"
  restore_dump "$to" "$to_db" "$work/final.dump"
  fence "$to" "$to_db"

  verify "$position" >"$work/unmodified.json" ||
    { cat "$work/unmodified.json" >&2; return 1; }
  jq -e '.verdict == "passed" and .approval != null and .differences == []' \
    "$work/unmodified.json" >/dev/null

  definition_drift() {
    local name=$1 change=$2 repair=$3
    query "$to" "$to_db" -c "BEGIN READ WRITE; $change; COMMIT"
    assert_failed state_mismatch "$work/$name.json" verify "$position"
    jq -e '[.differences[] | select(.name == "cutover_probe") | .fields] == [["definition"]]' \
      "$work/$name.json" >/dev/null
    query "$to" "$to_db" -c "BEGIN READ WRITE; $repair; COMMIT"
  }

  local original_check="ADD CONSTRAINT cutover_status CHECK (status IN ('ready'::varchar, 'done'::varchar))"
  local drop_check="ALTER TABLE cutover_probe DROP CONSTRAINT cutover_status"
  definition_drift changed-check \
    "$drop_check; ALTER TABLE cutover_probe ADD CONSTRAINT cutover_status CHECK (status IN ('ready'::varchar, 'other'::varchar))" \
    "$drop_check; ALTER TABLE cutover_probe $original_check"
  definition_drift missing-check "$drop_check" "ALTER TABLE cutover_probe $original_check"
  definition_drift changed-predicate \
    "DROP INDEX cutover_ready; CREATE INDEX cutover_ready ON cutover_probe(status) WHERE status IN ('ready'::varchar, 'other'::varchar)" \
    "DROP INDEX cutover_ready; CREATE INDEX cutover_ready ON cutover_probe(status) WHERE status IN ('ready'::varchar, 'done'::varchar)"
  definition_drift changed-type "ALTER TABLE cutover_probe ALTER COLUMN value TYPE varchar(120)" \
    "ALTER TABLE cutover_probe ALTER COLUMN value TYPE text"
  definition_drift changed-default "ALTER TABLE cutover_probe ALTER COLUMN status SET DEFAULT 'done'" \
    "ALTER TABLE cutover_probe ALTER COLUMN status SET DEFAULT 'ready'"

  query "$to" "$to_db" -c "BEGIN READ WRITE; UPDATE cutover_probe SET value='edited'; COMMIT"
  assert_failed state_mismatch "$work/same-count.json" verify "$position"
  jq -e '.differences[] | select(.name == "cutover_probe" and .fields == ["sha256"])' \
    "$work/same-count.json" >/dev/null
  query "$to" "$to_db" -c "BEGIN READ WRITE; UPDATE cutover_probe SET value='same';
    SELECT setval('cutover_probe_id_seq', 1000); COMMIT" >/dev/null
  assert_failed state_mismatch "$work/sequence.json" verify "$position"
  jq -e '.differences[] | select(.name == "cutover_probe_id_seq" and .kind == "sequence")' \
    "$work/sequence.json" >/dev/null
  saved_tail=$(jq -er '.state.usage.final_cursor' "$work/seal.json")
  query "$to" "$to_db" -c "BEGIN READ WRITE; UPDATE iki_usage_journal SET tail='missing'; COMMIT"
  assert_failed usage_cursor_unavailable "$work/cursor.json" verify "$position"
  query "$to" "$to_db" -c "BEGIN READ WRITE; UPDATE iki_usage_journal SET tail='$saved_tail';
    DROP SEQUENCE cutover_probe_id_seq CASCADE; COMMIT"
  assert_failed state_mismatch "$work/missing-sequence.json" verify "$position"
  jq -e '.differences[] | select(.name == "cutover_probe_id_seq" and .fields == ["missing"])' \
    "$work/missing-sequence.json" >/dev/null
  [[ $(query "$to" "$to_db" -c 'SHOW default_transaction_read_only') == on ]]

  drop "$to" "$to_db"
  create "$to" "$to_db"
  restore_dump "$to" "$to_db" "$work/final.dump"
  query "$to" "$to_db" <<SQL
GRANT USAGE ON SCHEMA public, iki_views TO $reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public, iki_views TO $reader;
GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO $reader;
-- A public EXECUTE grant would also let the preview role run as a function's owner.
SELECT format('REVOKE EXECUTE ON FUNCTION %s FROM PUBLIC', p.oid::regprocedure)
FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE p.prosecdef AND n.nspname IN ('public', 'iki_views')
\gexec
SELECT format('GRANT EXECUTE ON FUNCTION %s TO iki_app', p.oid::regprocedure)
FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE p.prosecdef AND n.nspname IN ('public', 'iki_views')
\gexec
SQL
  fence "$to" "$to_db"
  # Leave a short-lived read session open over the start of verification.
  pg_command "$to" env PGAPPNAME=iki-cutover-draining-reader psql -XqtA -U postgres -d "$to_db" \
    -c 'SELECT pg_sleep(10)' >"$work/reader.log" 2>&1 &
  local draining_reader=$!
  wait_for_session "$to" "$to_db" iki-cutover-draining-reader
  verify "$position" >"$work/approval.json" ||
    { cat "$work/approval.json" >&2; return 1; }
  wait "$draining_reader"
  jq -e '.verdict == "passed" and .approval != null' "$work/approval.json" >/dev/null
  preview_destination

  after_drain run "$from" "$from_db" database_cutover rollback --seal "/tmp/cutover-$from-seal.json" \
    --destination-stayed-fenced >"$work/rollback.json" ||
    { cat "$work/rollback.json" >&2; return 1; }
  jq -e '.verdict == "passed" and .operation == "rollback"' "$work/rollback.json" >/dev/null
  [[ $(query shared "$neighbor" -c 'TABLE sentinel') == "$neighbor_before" ]]
  printf 'Passed database cutover %s -> %s, including retry, readiness and rollback\n' "$from" "$to"
}

move shared "$db" dedicated "$db"
query dedicated postgres -c "ALTER DATABASE $db RESET default_transaction_read_only"
run dedicated "$db" recovery_mode disable --operator deploy/dev --reason "Prepare reverse drill"
run dedicated "$db" read_only_mode disable --operator deploy/dev --reason "Prepare reverse drill"
move dedicated "$db" shared "$returned"
[[ $(query shared "$db" -c 'SHOW default_transaction_read_only') == on ]]
[[ $(query shared "$db" -c 'SELECT count(*) FROM cutover_probe') == 1 ]]
