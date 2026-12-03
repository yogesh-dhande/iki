#!/usr/bin/env bash
# Check an older published build against a published candidate in a disposable kind cell.
# Usage: deploy/dev/upgrade-preflight-test.sh SOURCE@sha256:... CANDIDATE@sha256:...
set -euo pipefail
cd "$(dirname "$0")/../.."

source_image=${1:?Supply the published source server image by digest}
candidate_image=${2:?Supply the published candidate server image by digest}
for image in "$source_image" "$candidate_image"; do
  [[ "$image" =~ @sha256:[a-f0-9]{64}$ ]] || { echo "Pin $image by digest" >&2; exit 1; }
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

# Use the shipped core plugin and an empty deployment lock, as build writes it. Mount
# that metadata read-only so the published images themselves stay pinned and unchanged.
cat >"$work/plugins.lock.yaml" <<'EOF'
apiVersion: iki/v1
kind: PluginLock
plugins: []
EOF
plugin_lock=$(shasum -a 256 "$work/plugins.lock.yaml" | cut -d' ' -f1)
jq -n --arg hash "$plugin_lock" '{
  lockfile_sha256: $hash, lock: {apiVersion: "iki/v1", kind: "PluginLock", plugins: []}, plugins: []
}' >"$work/lock.json"
lock_for() {
  python3 -c 'import sys; print(f"APPS = []\nIKI_VERSION = {sys.argv[1]!r}")' "$2" >"$work/__init__.py"
  kc create configmap "$1" --from-file="$work/lock.json" --from-file="$work/__init__.py" >&2
}
lock_for source-plugins "$source_version"
lock_for candidate-plugins "$candidate_version"

printf 'IKI_SECRET_KEY=%s\nIKI_ENCRYPTION_KEYS=%s\n' \
  "$(openssl rand -hex 32)" "$(openssl rand -base64 32 | tr '+/' '-_')" >"$work/config"
printf '%s\n' IKI_ENVIRONMENT=dev IKI_ALLOWED_HOSTS=localhost IKI_DB_SSLMODE=disable \
  IKI_DB_POOL=false IKI_HTTPS=false >>"$work/config"
kc create secret generic fixture-config --from-env-file="$work/config" >&2

pod() {
  jq -n --arg name "$1" --arg image "$2" --arg database "$3" \
    --argjson command "$4" --arg plugins "$5" '{
    apiVersion: "v1", kind: "Pod", metadata: {name: $name},
    spec: {restartPolicy: "Never", containers: [{
      name: "iki", image: $image, imagePullPolicy: "IfNotPresent", command: $command,
      envFrom: [{secretRef: {name: "fixture-config"}}],
      env: [{name: "IKI_DATABASE_URL", value: $database}, {name: "IKI_DEPLOYMENT_IMAGE", value: $image}],
      volumeMounts: [{name: "plugins", mountPath: "/opt/iki/plugins/iki_installed_plugins", readOnly: true}]
    }], volumes: [{name: "plugins", configMap: {name: $plugins}}]}
  }' | kc create -f - >&2
  kc wait --for=condition=ready "pod/$1" --timeout=180s >&2
}
kc exec -i pg -- psql -v ON_ERROR_STOP=1 -U postgres -d iki >&2 <<'SQL'
CREATE ROLE fixture_app LOGIN PASSWORD 'fixture-app';
CREATE ROLE fixture_reader LOGIN PASSWORD 'fixture-reader';
ALTER ROLE fixture_reader SET default_transaction_read_only TO on;
SQL
owner_url=postgres://postgres:fixture-db@pg/iki
pod bootstrap "$source_image" "$owner_url" '["sleep", "3600"]' source-plugins
kc exec bootstrap -- iki-server migrate_deployment --require-recovery \
  --role fixture_app --deployment-image "$source_image" >&2
kc exec bootstrap -- iki-server shell -c \
  'from iki_server.accounts.models import User; User.objects.create_user("operator@example.invalid")' >&2
kc exec bootstrap -- iki-server prepare_recovery_point --operator "Dev check" --image "$source_image" >&2

kc exec -i pg -- psql -v ON_ERROR_STOP=1 -U postgres -d iki >&2 <<'SQL'
GRANT CONNECT ON DATABASE iki TO fixture_reader;
GRANT USAGE ON SCHEMA public TO fixture_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO fixture_reader;
SQL
app_url=postgres://fixture_app:fixture-app@pg/iki
reader_url=postgres://fixture_reader:fixture-reader@pg/iki
pod source "$source_image" "$app_url" '["iki-server", "serve"]' source-plugins
pod candidate "$candidate_image" "$reader_url" '["sleep", "3600"]' candidate-plugins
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
if kc exec -i candidate -- iki-server migrate_deployment --no-grant --require-recovery \
  --deployment-image "$candidate_image" --deployment-preflight /dev/stdin \
  <"$work/report-1.json" >"$work/migration.log" 2>&1; then
  echo "Upgrade passed without recovery evidence" >&2
  exit 1
fi
grep -q 'No verified recovery point was supplied' "$work/migration.log" || {
  cat "$work/migration.log" >&2
  exit 1
}
snapshot >"$work/after.sql"
diff -u "$work/before.sql" "$work/after.sql"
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
cat "$work/report-1.json"
