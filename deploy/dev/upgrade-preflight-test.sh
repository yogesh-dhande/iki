#!/usr/bin/env bash
# Check an older published build against a published candidate in a disposable kind cell.
# Usage: deploy/dev/upgrade-preflight-test.sh SOURCE@sha256:... CANDIDATE@sha256:...
set -euo pipefail
cd "$(dirname "$0")/../.."

source_image=${1:?Supply the published source server image by digest}
candidate_image=${2:?Supply the published candidate server image by digest}
for image in "$source_image" "$candidate_image"; do
  [[ "$image" =~ @sha256:[a-f0-9]{64}$ ]] || { echo "Pin $image by digest" >&2; exit 1; }
  gh attestation verify "oci://$image" --repo yogesh-dhande/iki \
    --predicate-type https://slsa.dev/provenance/v1 >&2
  docker pull "$image" >&2
done
source_digest=${source_image##*@}
candidate_digest=${candidate_image##*@}
[[ "$source_digest" != "$candidate_digest" ]] || { echo 'Use two distinct images' >&2; exit 1; }
revision() {
  docker image inspect --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}' "$1"
}
source_revision=$(revision "$source_image")
candidate_revision=$(revision "$candidate_image")
for commit in "$source_revision" "$candidate_revision"; do
  [[ "$commit" =~ ^[a-f0-9]{40}$ ]] || { echo 'The images need their published build revisions' >&2; exit 1; }
done

server_version() {
  docker run --rm --entrypoint python "$1" -c 'from iki_server import __version__; print(__version__)'
}
source_version=$(server_version "$source_image")
candidate_version=$(server_version "$candidate_image")

work=$(mktemp -d)
cluster="iki-upgrade-$(openssl rand -hex 4)"
kc() { kubectl --kubeconfig "$work/kubeconfig" "$@"; }
cleanup() {
  local rc=$?
  if (( rc != 0 )); then
    kc get pods -o wide >&2 || true
    kc logs source >&2 || true
    kc logs candidate >&2 || true
    kc logs bootstrap >&2 || true
  fi
  kind delete cluster --name "$cluster" --kubeconfig "$work/kubeconfig" >&2
  rm -rf -- "$work"
}
trap cleanup EXIT
kind create cluster --name "$cluster" --config deploy/dev/kind-config.yaml \
  --kubeconfig "$work/kubeconfig" --wait 120s >&2
pg_image="postgres:18.6-trixie@sha256:e3d24f6906d0760bf4da0dae872415391ededefad23fd471c47dc53b0ddf3c42"
kc run pg --image="$pg_image" --restart=Never --env=POSTGRES_PASSWORD=fixture-db \
  --env=POSTGRES_DB=iki --port=5432 --expose >&2
kc wait --for=condition=ready pod/pg --timeout=180s >&2
kc exec -i pg -- sh >&2 <<'SQL_READY'
  for attempt in $(seq 1 60); do
    if pg_isready -h 127.0.0.1 -d iki; then exit 0; fi
    sleep 1
  done
  exit 1
SQL_READY

for build in source candidate; do
  if [[ "$build" == source ]]; then
    image=$source_image revision=$source_revision
  else
    image=$candidate_image revision=$candidate_revision
  fi
  python3 deploy/stock-plugins/manifest.py "$build-stock" "$image" "$revision" \
    | kc create -f - >&2
done
plugin_lock=$(kc get configmap source-stock -o json | jq -er '.data["lock.json"] | fromjson | .lockfile_sha256')

printf 'IKI_SECRET_KEY=%s\nIKI_ENCRYPTION_KEYS=%s\n' \
  "$(openssl rand -hex 32)" "$(openssl rand -base64 32 | tr '+/' '-_')" >"$work/config"
printf '%s\n' IKI_ENVIRONMENT=dev IKI_ALLOWED_HOSTS=localhost IKI_DB_SSLMODE=disable \
  IKI_DB_POOL=false IKI_HTTPS=false >>"$work/config"
kc create secret generic fixture-config --from-env-file="$work/config" >&2

pod() {
  jq -n --arg name "$1" --arg image "$2" --arg database "$3" \
    --argjson command "$4" --arg plugins "${5:-}" '{
    apiVersion: "v1", kind: "Pod", metadata: {name: $name},
    spec: {restartPolicy: "Never", containers: [{
      name: "iki", image: $image, imagePullPolicy: "IfNotPresent", command: $command,
      envFrom: [{secretRef: {name: "fixture-config"}}],
      env: [{name: "IKI_DATABASE_URL", value: $database}, {name: "IKI_DEPLOYMENT_IMAGE", value: $image}]
    }]}
  } | if $plugins == "" then . else
    (if $plugins == "external" then "/etc/iki/external" else "/etc/iki/stock-plugins" end) as $path
    | .spec.containers[0].env += [{name: "PYTHONPATH", value: $path}]
    | .spec.containers[0].volumeMounts = [{name: "plugins", mountPath: ($path + "/iki_installed_plugins"), readOnly: true}]
    | .spec.volumes = [{name: "plugins", configMap: {name: $plugins}}]
    | if $plugins == "external" then
      .spec.volumes[0].configMap.items = [
        {key: "__init__.py", path: "__init__.py"},
        {key: "lock.json", path: "lock.json"}
      ]
      | .spec.containers[0].volumeMounts += [
        {name: "external-app", mountPath: ($path + "/iki_plugin_example__note"), readOnly: true}
      ]
      | .spec.volumes += [{name: "external-app", configMap: {name: "external-app"}}]
    else . end
  end' | kc create -f - >&2
  kc wait --for=condition=ready "pod/$1" --timeout=180s >&2
}
kc exec -i pg -- psql -v ON_ERROR_STOP=1 -U postgres -d iki >&2 <<'SQL'
CREATE ROLE fixture_app LOGIN PASSWORD 'fixture-app';
CREATE ROLE fixture_reader LOGIN PASSWORD 'fixture-reader';
ALTER ROLE fixture_reader SET default_transaction_read_only TO on;
SQL
owner_url=postgres://postgres:fixture-db@pg/iki
pod bootstrap "$source_image" "$owner_url" '["sleep", "3600"]' source-stock
kc exec bootstrap -- iki-server migrate_deployment --operator iki-dev --require-recovery \
  --role fixture_app --deployment-image "$source_image" >&2
kc exec bootstrap -- iki-server shell -c \
  'from iki_server.accounts.models import User; User.objects.create_user("operator@example.invalid")' >&2

kc exec -i pg -- psql -v ON_ERROR_STOP=1 -U postgres -d iki >&2 <<'SQL'
GRANT CONNECT ON DATABASE iki TO fixture_reader;
GRANT USAGE ON SCHEMA public TO fixture_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO fixture_reader;
SQL
app_url=postgres://fixture_app:fixture-app@pg/iki
reader_url=postgres://fixture_reader:fixture-reader@pg/iki
pod source "$source_image" "$app_url" '["iki-server", "serve"]' source-stock
pod candidate "$candidate_image" "$reader_url" '["sleep", "3600"]' candidate-stock
web_is_ready() {
  kc exec source -- python -c 'from urllib.request import urlopen; assert urlopen("http://localhost:8000/healthz/ready").status == 200'
}
for attempt in 1 2 3 4 5; do
  if web_is_ready; then break; fi
  sleep "$attempt"
done
web_is_ready

snapshot() {
  # pg_dump can vary its one-use psql marker. All schema and table rows must match.
  kc exec pg -- pg_dump -U postgres -d iki --no-owner --no-privileges \
    | sed '/^\\restrict /d; /^\\unrestrict /d'
}
snapshot >"$work/before.sql"
source_version=$(kc exec source -- python -c 'from iki_server import __version__; print(__version__)')
# Management commands run in the idle pods with the same build, never beside the web server.
kc exec bootstrap -- iki-server shell -c '
from iki_server.entities import registry
assert set(registry.plugins()) == {"iki/core"}
assert registry.installed()["lock"]["plugins"] == []
'
psql_db() {
  kc exec -i pg -- psql -v ON_ERROR_STOP=1 -U postgres -qtAX -d "$1" "${@:2}"
}
recorded_lock() {
  psql_db "$1" -c "SELECT data->'candidate'->>'plugin_lockfile_sha256'
    FROM iki_audit_event WHERE action='deployment.migration_finished' ORDER BY occurred_at DESC LIMIT 1"
}
[[ "$(recorded_lock iki)" == "$plugin_lock" ]]
[[ "$(psql_db iki -c 'SELECT revision FROM iki_plugin_baseline')" == "$plugin_lock" ]]
jq -n --arg version "$source_version" --arg source "$source_digest" \
  --arg candidate "$candidate_digest" --arg commit "$source_revision" --arg hash "$plugin_lock" '{
  source: {version: $version, image_digest: $source, build_revision: $commit, plugin_lockfile_sha256: $hash},
  candidate_image_digest: $candidate,
  candidate_plugin_lockfile_sha256: $hash,
  capacity: {available_bytes: 10737418240, extra_required_bytes: 0, evidence: "Isolated kind fixture"}
}' >"$work/request.json"
for run in 1 2; do
  if ! kc exec -i candidate -- iki-server deployment_preflight --request /dev/stdin \
    <"$work/request.json" >"$work/report-$run.json"; then
    cat "$work/report-$run.json" >&2
    exit 1
  fi
  jq -es 'length == 1 and .[0].verdict == "approved"' "$work/report-$run.json" >/dev/null
done
refuses() {
  local expected=$1
  shift
  if "$@" >"$work/refusal.log" 2>&1 || ! grep -Fq "$expected" "$work/refusal.log"; then
    cat "$work/refusal.log" >&2
    echo "Expected refusal: $expected" >&2
    exit 1
  fi
}
apply() {
  local pod=$1 image=$2
  shift 2
  kc exec -i "$pod" -- iki-server migrate_deployment --operator iki-dev --no-grant --require-recovery \
    --deployment-image "$image" --deployment-preflight /dev/stdin "$@"
}
refuses "No verified recovery point was supplied" apply candidate "$candidate_image" \
  <"$work/report-1.json"
refuses "Deployment preflight drift (candidate)" apply bootstrap "$source_image" \
  <"$work/report-1.json"
diff -u "$work/report-1.json" "$work/report-2.json"
web_is_ready
jq -e --arg candidate_revision "$candidate_revision" '
  .verdict == "approved" and .version_path.status == "direct" and .approval != null
  and .source_migration_revision != null and .source_anchor != null
  and .candidate.build_revision == $candidate_revision
  and .source.build_revision != .candidate.build_revision
  and .capacity.status == "sufficient" and (.plugins | length > 0)
  and (.migration_plan | last.phase == "plugin_sync")
' "$work/report-1.json" >/dev/null

# Add a minimal compiled plugin and its deployment lock to the same candidate image.
printf 'APPS = ["iki_plugin_example__note"]\nIKI_VERSION = %s\n' \
  "$(python3 -c 'import sys; print(repr(sys.argv[1]))' "$candidate_version")" >"$work/__init__.py"
: >"$work/empty.py"
kc exec candidate -- python -c '
import json
from iki_spec.model import Plugin, plugin_to_dict
print(json.dumps({"plugin": plugin_to_dict(Plugin(name="example/note", version="1.0"))}))
' >"$work/manifest.json"
jq -n '{apiVersion: "iki/v1", kind: "PluginLock", plugins: [{name: "example/note"}]}' \
  >"$work/external-lock.yaml"
external_lock=$(shasum -a 256 "$work/external-lock.yaml" | cut -d' ' -f1)
jq -n --arg hash "$external_lock" --slurpfile lock "$work/external-lock.yaml" '{
  lockfile_sha256: $hash, lock: $lock[0], plugins: [{name: "example/note", version: "1.0"}]
}' >"$work/lock.json"
kc create configmap external --from-file="$work/__init__.py" --from-file="$work/lock.json" >&2
kc create configmap external-app --from-file="__init__.py=$work/empty.py" --from-file="$work/manifest.json" >&2
pod changed-lock "$candidate_image" "$owner_url" '["sleep", "3600"]' external
kc exec changed-lock -- iki-server shell -c '
from iki_server.entities import registry
assert registry.plugins()["example/note"].version == "1.0"
'
refuses 'Deployment preflight drift (candidate)' apply changed-lock "$candidate_image" \
  <"$work/report-1.json"
snapshot >"$work/after.sql"
diff -u "$work/before.sql" "$work/after.sql"

# Create a restorable point the same way the runbook does. Keep the artifact and run
# the real verification command in a source-build pod connected to the restored copy.
verified_point() {
  local pod=$1 database=$2 copy=$3 plugins=${4:-}
  local marker point
  read -r marker _ < <(kc exec "$pod" -- iki-server prepare_recovery_point \
    --operator 'Kind preflight check' --image "$source_image" | tail -1)
  point=$(python3 -c 'from datetime import datetime, timezone; print(datetime.now(timezone.utc).isoformat())')
  kc exec pg -- pg_dump -U postgres -Fc "$database" >"$work/$database.dump"
  psql_db postgres -v "restored_database=$copy" <<'SQL'
CREATE DATABASE :"restored_database";
SQL
  kc exec -i pg -- pg_restore --exit-on-error -U postgres -d "$copy" <"$work/$database.dump"
  pod "$copy" "$source_image" "${owner_url%/*}/$copy" '["sleep", "3600"]' "$plugins"
  kc exec "$copy" -- iki-server verify_recovery_point --image "$source_image" \
    --marker "$marker" --restorable-at "$point" --backup "kind:$database.dump" \
    --manifest "kind:$database.file-manifest" --manifest-output "/tmp/manifest.jsonl" \
    --evidence-output "/tmp/evidence.json" >&2
  kc exec "$copy" -- cat /tmp/evidence.json >"$work/$database-evidence.json"
}

verified_point bootstrap iki restored source-stock
pod changed-db "$candidate_image" "${owner_url%/*}/restored" '["sleep", "3600"]' candidate-stock
refuses 'Invalid deployment preflight approval' apply changed-db "$candidate_image" \
  <"$work/report-1.json"
pod apply "$candidate_image" "$owner_url" '["sleep", "3600"]' candidate-stock
kc exec -i apply -- sh -c 'cat >/tmp/evidence.json' <"$work/iki-evidence.json"
apply apply "$candidate_image" --recovery-evidence /tmp/evidence.json <"$work/report-1.json" >&2
[[ "$(recorded_lock iki)" == "$plugin_lock" ]]
[[ "$(psql_db iki -c "SELECT data->'candidate'->>'image_digest' FROM iki_audit_event
  WHERE action='deployment.migration_finished' ORDER BY occurred_at DESC LIMIT 1")" == "$candidate_digest" ]]
[[ "$(psql_db iki -c "SELECT count(*) FROM iki_audit_event
  WHERE action='deployment.migration_started' AND data ? 'recovery'")" == 1 ]]

# Reconcile a second database whose latest successful migration recorded the image
# and plugin baseline while serving with the published build's original configuration.
psql_db postgres -c 'CREATE DATABASE legacy'
pod legacy "$source_image" "${owner_url%/*}/legacy" '["sleep", "3600"]'
kc exec legacy -- iki-server migrate_deployment --operator iki-dev --no-grant --require-recovery \
  --deployment-image "$source_image" >&2
[[ -z "$(recorded_lock legacy)" ]]
psql_db legacy -c 'GRANT CONNECT ON DATABASE legacy TO fixture_reader;
GRANT USAGE ON SCHEMA public TO fixture_reader; GRANT SELECT ON ALL TABLES IN SCHEMA public TO fixture_reader'
pod legacy-candidate "$candidate_image" "${reader_url%/*}/legacy" '["sleep", "3600"]' candidate-stock
refuses 'source_identity_unavailable' kc exec -i legacy-candidate -- iki-server deployment_preflight \
  --request /dev/stdin <"$work/request.json"
verified_point legacy legacy legacy-restored
pod reconcile "$source_image" "${owner_url%/*}/legacy" '["sleep", "3600"]' source-stock
reconcile() {
  kc exec reconcile -- iki-server shell -c \
    "from iki_installed_plugins.reconcile import reconcile; reconcile('$1')"
}
refuses 'No verified recovery point was supplied' reconcile ""
psql_db legacy -c "INSERT INTO iki_plugin_state (name, state, version, sha)
  VALUES ('example/note', 'purged', '1.0', 'example')"
refuses 'The database has a history of additional plugins' reconcile ""
psql_db legacy -c "DELETE FROM iki_plugin_state WHERE name='example/note'"
kc exec -i reconcile -- sh -c 'cat >/tmp/evidence.json' <"$work/legacy-evidence.json"
reconcile /tmp/evidence.json >&2
[[ "$(recorded_lock legacy)" == "$plugin_lock" ]]
[[ "$(psql_db legacy -c 'SELECT revision FROM iki_plugin_baseline')" == "$plugin_lock" ]]
kc exec -i legacy-candidate -- iki-server deployment_preflight --request /dev/stdin \
  <"$work/request.json" | jq -e '.verdict == "approved"' >/dev/null
echo 'Stock preflight approved both fresh and reconciled deployments. Apply required verified recovery and rejected changed builds, databases and plugin locks.' >&2
cat "$work/report-1.json"
