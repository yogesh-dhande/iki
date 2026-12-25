#!/usr/bin/env bash
# End-to-end checks against the running dev cluster (after `tilt ci` or
# `tilt up`). Each check prints what it verified; any failure exits non-zero.
set -euo pipefail

CONTEXT=kind-iki
NS=iki
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
kc() { kubectl --context "$CONTEXT" -n "$NS" "$@"; }
pass() { printf '\033[1;32m  ok\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31mFAIL\033[0m %s\n' "$*" >&2; exit 1; }
secret() { kc get secret "$1" -o "jsonpath={.data.$2}" | base64 -d; }

PIDS=()
# Management commands run here, not beside the web server (deploy/dev/ops-pod.sh).
ops="iki-e2e-ops-$(openssl rand -hex 4)"
loader=""
stderr_pg=""
cleanup() {
  if (( ${#PIDS[@]} )); then
    for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null || true; done
  fi
  kc delete pod "$ops" --ignore-not-found --wait=false >/dev/null 2>&1 || true
  if [[ -n "$loader" ]]; then
    kc delete pod "$loader" --ignore-not-found --wait=false >/dev/null 2>&1 || true
  fi
  if [[ -n "$stderr_pg" ]]; then
    kc delete pod "$stderr_pg" --ignore-not-found --wait=false >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

forward() { # forward <target> <local-port> <remote-port>
  kc port-forward "$1" "$2:$3" >/dev/null 2>&1 &
  PIDS+=($!)
  for _ in $(seq 1 50); do
    if nc -z 127.0.0.1 "$2" 2>/dev/null; then return; fi
    sleep 0.2
  done
  fail "port-forward to $1 did not come up"
}

# `make dev-slurm` connects a Slurm cluster in a container and binds MAFFT's environment
# to it; then the checks expect its runs there, and run one more through it. CI doesn't.
IKI_DEV_SLURM=${IKI_DEV_SLURM:-$(cat "$here/../../build/dev/slurm/enabled" 2>/dev/null || echo 0)}
export IKI_DEV_SLURM

locks=("$here/plugins.lock.yaml")
sso_args=(--check)
case ${IKI_DEV_FIXTURES:-0} in
  0) profile=product ;;
  1)
    profile=fixtures
    locks+=("$here/fixtures/plugins.lock.yaml")
    sso_args+=(--fixtures --operator-bootstrap --lims-port 18091 --foldcloud-port 18092 --shibboleth-port 18081)
    ;;
  *) fail "IKI_DEV_FIXTURES must be 0 or 1" ;;
esac
# The product checks run several at once, each in its own project (sso.py's --jobs, at most
# the CPUs); IKI_E2E_SERIAL=1 runs them one at a time, in order, to read one's output alone.
case ${IKI_E2E_SERIAL:-0} in
  0) ;;
  1) sso_args+=(--serial) ;;
  *) fail "IKI_E2E_SERIAL must be 0 or 1" ;;
esac
echo "Iki dev cluster end-to-end checks ($profile)"

# Wait for every rollout in progress, so logs, execs and port-forwards hit the current
# pods: a dependency's new image (SeaweedFS's, say) replaces its pod too, and a forward to
# its Service can land on the old one as it shuts down.
for deployment in $(kc get deploy -o name); do
  kc rollout status "$deployment" --timeout=180s >/dev/null || fail "$deployment did not roll out"
done

# A port-forward to the Service could land on a pod that is still shutting
# down after the rollout; forward to a ready pod that isn't terminating.
web_pod=$(kc get pods -l app.kubernetes.io/component=web -o json | jq -r '
  [.items[] | select(.metadata.deletionTimestamp == null)
            | select([.status.containerStatuses[]?.ready] | all and length > 0)]
  | .[0].metadata.name // empty')
[ -n "$web_pod" ] || fail "no ready web pod"
"$here/ops-pod.sh" "$ops"
forward "pod/$web_pod" 18000 8000
forward svc/keycloak 18080 8080
forward svc/seaweedfs 18333 8333
# The address Iki signs upload URLs for (Tilt's port-forward when it's up): sso.py's
# checks and the files checks below send parts there, as a browser does.
if ! nc -z 127.0.0.1 8333 2>/dev/null; then forward svc/seaweedfs 8333 8333; fi
forward svc/otel-lgtm 13200 3200
forward svc/mailpit 18025 8025
forward svc/webhook-receiver 18090 8080
if [[ "$profile" == fixtures ]]; then
  forward svc/shibboleth 18081 8081
  forward svc/fake-lims 18091 8080
  forward svc/fake-foldcloud 18092 8080
else
  services=$(kc get service fake-lims fake-foldcloud fake-pubchem --ignore-not-found -o name)
  [[ -z "$services" ]] || fail "product cluster runs fixture services: $services"
fi

# Check the running images against the selected source pins before the seed makes records.
expected=$(uv run --quiet python - "${locks[@]}" <<'PYTHON'
import sys
from pathlib import Path

import yaml

names = [
    pin["name"]
    for path in sys.argv[1:]
    for pin in yaml.safe_load(Path(path).read_text())["plugins"]
    if pin["state"] != "purged"
]
print("\n".join(sorted(names)))
PYTHON
)
check_image_plugins() {
  local names
  names=$(kc exec "$1" -c "$2" -- cat "$3" |
    jq -r '[.plugins[] | select(.state != "purged") | .name] | sort[]')
  [[ "$names" == "$expected" ]] || fail "$2 plugin names differ from the $profile lock: $names"
}
check_image_plugins "pod/$web_pod" web /opt/iki/plugins/iki_installed_plugins/lock.json
check_image_plugins deploy/iki-worker worker /opt/iki/plugins/plugins.json
pass "the running server and worker include the plugins pinned for $profile"

# --- Iki web ------------------------------------------------------------------
ready=$(curl -fsS http://127.0.0.1:18000/healthz/ready)
[ "$ready" = '{"status": "ok", "checks": {"database": "ok", "migrations": "ok", "database_role": "ok"}}' ] \
  || fail "readiness: $ready"
pass "web is ready: Postgres reachable over verified TLS, migrations applied, least-privileged role"

# The migrate Job ran the plugins' migrations, their guards' sync and the app role's grants
# as one transaction (ADR 0134), so old pods never saw a table without its guards.
migrated=$(kc logs job/iki-migrate -c migrate 2>&1) || fail "no log from the migrate Job: $migrated"
grep -q "committed in one transaction" <<<"$migrated" \
  || fail "the migrate Job didn't commit in one transaction: $(tail -5 <<<"$migrated")"
grep -q "^Granted app privileges to " <<<"$migrated" || fail "the migrate Job granted nothing"
pass "the migrate Job migrated, synced the plugins' guards and granted the app role in one transaction"

# The app's role may write rows, but not change the schema or the audit log.
denied=$(kc exec "pod/$ops" -c web -- iki-server shell -c '
from django.db import connection
for statement in (
    "UPDATE iki_audit_event SET action = action",
    "DELETE FROM iki_audit_event",
    "CREATE TABLE e2e_sneaky (id int)",
    "INSERT INTO django_migrations (app, name, applied) VALUES (1, 1, now())",
):
    try:
        with connection.cursor() as cursor:
            cursor.execute(statement)
        print("ALLOWED", statement)
    except Exception as error:
        print("denied" if "permission denied" in str(error) else f"ERROR {error}")
' 2>&1)
[ "$(grep -c '^denied$' <<<"$denied")" = 4 ] || fail "app role has too much power: $denied"
pass "the app's database role can't change the schema, migration history or audit log"

# PostgreSQL's server log keeps record values out (ADR 0395). Iki's own connection, as the
# app's role, makes the errors whose DETAIL, CONTEXT, statement or parameters would quote
# a submitted value: unique and check violations with Django's inlined values and with
# bound parameters, a COPY row repeating a key and a COPY row of broken JSON. A statement
# also runs longer than a slow-statement log would allow. CloudNativePG writes PostgreSQL's
# CSV log, which keeps an error's DETAIL and CONTEXT whatever log_error_verbosity says, so
# its PostgreSQL logs no errors: the log must hold the session's closing line, no error of
# it, and the value nowhere.
server_log_check=$(kc exec -i "pod/$ops" -c web -- iki-server shell 2>&1 <<'PYTHON'
import secrets

import psycopg
from django.db import connection

marker = "e2e-record-value-" + secrets.token_hex(8)
print("marker", marker)
codes = []

def attempt(run):
    try:
        run()
    except Exception as error:
        cause = error if isinstance(error, psycopg.Error) else error.__cause__
        codes.append(getattr(cause, "sqlstate", None) or type(error).__name__)
    else:
        codes.append("ok")

def copy(*rows):
    with connection.cursor() as cursor, cursor.copy("COPY e2e_server_log FROM STDIN") as out:
        for row in rows:
            out.write_row(row)

with connection.cursor() as cursor:
    cursor.execute("SELECT pg_backend_pid()")
    print("session", *cursor.fetchone())
    cursor.execute("""SELECT current_setting('server_version_num')::int / 10000,
        current_setting('log_error_verbosity'), current_setting('log_min_error_statement'),
        current_setting('log_min_duration_statement'), current_setting('log_parameter_max_length'),
        current_setting('log_parameter_max_length_on_error'), current_setting('log_min_messages')""")
    print("settings", *cursor.fetchone())
    cursor.execute("CREATE TEMP TABLE e2e_server_log (id text PRIMARY KEY CHECK (length(id) < 40), doc jsonb)")
    cursor.execute("INSERT INTO e2e_server_log VALUES (%s, %s)", [marker, "{}"])
    attempt(lambda: cursor.execute("INSERT INTO e2e_server_log VALUES (%s, %s)", [marker, "{}"]))
    attempt(lambda: cursor.execute("INSERT INTO e2e_server_log VALUES (%s, %s)", [marker + "-" * 40, "{}"]))
    attempt(lambda: cursor.execute("SELECT pg_sleep(0.6), %s", [marker]))
bound = psycopg.Cursor(connection.connection)
attempt(lambda: bound.execute("INSERT INTO e2e_server_log VALUES (%s, %s)", [marker, "{}"]))
attempt(lambda: copy((marker + "-copy", "{}"), (marker + "-copy", "{}")))
attempt(lambda: copy((marker + "-json", "{\"note\": \"" + marker)))
with connection.cursor() as cursor:
    cursor.execute("DO $$ BEGIN RAISE LOG 'e2e server log check done'; END $$")
print("codes", *codes)
PYTHON
) || fail "the server log check couldn't run: $server_log_check"
marker=$(sed -n 's/^marker //p' <<<"$server_log_check")
session=$(sed -n 's/^session //p' <<<"$server_log_check")
read -r _ major server_log_settings <<<"$(grep '^settings ' <<<"$server_log_check")"
[[ "$server_log_settings" == "terse panic -1 0 0 log" ]] \
  || fail "PostgreSQL $major's log settings are not the ones that keep record values out: $server_log_check"
[[ "$(sed -n 's/^codes //p' <<<"$server_log_check")" == "23505 23514 ok 23505 23505 22P02" ]] \
  || fail "the server log check didn't make the errors it meant to: $server_log_check"
# Holds the whole log before it's searched, so a search can't stop short of the value; a log
# it can't read, or a search that can't run, fails rather than passing as a clean log.
log_holds_no_marker() { # log_holds_no_marker WHAT LOG
  local found=0
  grep -q -F -- "$marker" <<<"$2" || found=$?
  case $found in
    0) fail "$1's server log holds a submitted record value: $(grep -F -- "$marker" <<<"$2" | head -3)" ;;
    1) ;;
    *) fail "couldn't search $1's server log" ;;
  esac
}
db_pod=$(kc get pods -l cnpg.io/cluster=iki-db,cnpg.io/instanceRole=primary -o jsonpath='{.items[0].metadata.name}')
# The session's records, as PostgreSQL logged them: severity and message.
session_records() {
  jq -Rr --arg session "$session" 'fromjson? | .record? // empty
    | select(.process_id == $session) | "\(.error_severity) \(.message)"' <<<"$db_log"
}
for _ in $(seq 1 30); do
  db_log=$(kc logs "pod/$db_pod" -c postgres) || fail "couldn't read PostgreSQL's log"
  grep -qx "LOG e2e server log check done" <<<"$(session_records)" && break
  sleep 1
done
grep -qx "LOG e2e server log check done" <<<"$(session_records)" \
  || fail "PostgreSQL $major's log never showed the check's session"
if grep -q '^\(ERROR\|WARNING\) ' <<<"$(session_records)"; then
  fail "PostgreSQL $major logged the check's errors: $(grep '^\(ERROR\|WARNING\) ' <<<"$(session_records)" | head -5)"
fi
log_holds_no_marker "PostgreSQL $major (CloudNativePG)" "$db_log"
pass "PostgreSQL $major under CloudNativePG logs no unique, check, COPY or JSON error, and no record value"

# The cloud databases write PostgreSQL's own stderr log, with Cloud SQL's flags and RDS's
# parameters: there each error is logged by its message alone, with no DETAIL, CONTEXT,
# statement or parameters. The same errors, against this major's own image, with them.
stderr_pg="iki-e2e-pg-$(openssl rand -hex 4)"
stderr_image=$(jq -er --arg major "$major" '.[$major].standalone' "$here/postgres-images.json") \
  || fail "no standalone PostgreSQL $major image in postgres-images.json"
jq -n --arg name "$stderr_pg" --arg image "$stderr_image" '{
  apiVersion: "v1", kind: "Pod", metadata: {name: $name, labels: {fixture: $name}},
  spec: {
    restartPolicy: "Never",
    securityContext: {runAsNonRoot: true, runAsUser: 999, runAsGroup: 999, fsGroup: 999,
                      seccompProfile: {type: "RuntimeDefault"}},
    containers: [{
      name: "postgres", image: $image,
      args: ["postgres", "-c", "log_statement=ddl", "-c", "log_error_verbosity=terse",
             "-c", "log_min_error_statement=panic", "-c", "log_min_duration_statement=-1",
             "-c", "log_parameter_max_length=0", "-c", "log_parameter_max_length_on_error=0"],
      securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: ["ALL"]}},
      env: [{name: "POSTGRES_PASSWORD", value: "e2e-server-log"}, {name: "PGDATA", value: "/data/db"}],
      volumeMounts: [{name: "data", mountPath: "/data"}]
    }],
    volumes: [{name: "data", emptyDir: {}}]
  }
}' | kc create -f - >/dev/null
kc wait --for=condition=Ready "pod/$stderr_pg" --timeout=180s >/dev/null \
  || fail "the stderr-logging PostgreSQL $major didn't start"
for _ in $(seq 1 30); do
  if kc exec "$stderr_pg" -- pg_isready -q -h 127.0.0.1; then break; fi
  sleep 1
done
# psql inlines values in the statement, as Django does, and \bind sends them as parameters.
psql_out=$(kc exec -i "$stderr_pg" -- psql -X -q -U postgres 2>&1 <<SQL

CREATE TABLE e2e_server_log (id text PRIMARY KEY CHECK (length(id) < 40), doc jsonb);
INSERT INTO e2e_server_log VALUES ('$marker', '{}');
INSERT INTO e2e_server_log VALUES ('$marker', '{}');
INSERT INTO e2e_server_log VALUES ('$marker----------------------------------------', '{}');
INSERT INTO e2e_server_log VALUES (\$1, '{}') \bind '$marker' \g
COPY e2e_server_log FROM STDIN;
$marker-copy	{}
$marker-copy	{}
\.
COPY e2e_server_log FROM STDIN;
$marker-json	{"note": "$marker
\.
SELECT pg_sleep(0.6), '$marker';
DO \$\$ BEGIN RAISE LOG 'e2e server log check done'; END \$\$;
SQL
) || true
for _ in $(seq 1 30); do
  stderr_log=$(kc logs "pod/$stderr_pg") || fail "couldn't read the stderr-logging PostgreSQL's log"
  grep -q "e2e server log check done" <<<"$stderr_log" && break
  sleep 1
done
# Each error's message, and any line that would carry a value: DETAIL, CONTEXT, the
# statement, a hint, the query, or a slow statement.
logged=$(grep -oE 'ERROR: +(duplicate key|new row|invalid input)|(DETAIL|CONTEXT|STATEMENT|HINT|QUERY):|LOG: +duration' <<<"$stderr_log" \
  | sed -E 's/: +/:/; s/ .*//' | sort | uniq -c | awk '{print $2 "=" $1}' | tr '\n' ' ')
[[ "$logged" == "ERROR:duplicate=3 ERROR:invalid=1 ERROR:new=1 " ]] \
  || fail "the stderr-logging PostgreSQL $major didn't log the errors by message alone: $logged; psql: $psql_out"
log_holds_no_marker "PostgreSQL $major (stderr)" "$stderr_log"
kc delete pod "$stderr_pg" --wait=false >/dev/null
pass "PostgreSQL $major logging to stderr, as on Cloud SQL and RDS, logs each error by message alone, with no record value"

status=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:18000/e2e-probe?token=e2e-secret")
[ "$status" = 404 ] || fail "unknown path returned $status"
sleep 1

logs=$(kc logs "pod/$web_pod" -c web --since=10m)
echo "$logs" | jq -e -s 'length > 0' >/dev/null || fail "web logs are not JSON lines"
pass "every web log line is JSON"
request=$(echo "$logs" | jq -c 'select(.event == "request" and .path == "/e2e-probe")' | tail -1)
[ -n "$request" ] || fail "no request log line for /e2e-probe"
echo "$logs" | grep -q "e2e-secret" && fail "query string leaked into logs"
pass "request logged without its query string"
trace_id=$(echo "$request" | jq -r .trace_id)
[[ "$trace_id" =~ ^[0-9a-f]{32}$ ]] || fail "request log has no trace_id"

for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:13200/api/v2/traces/$trace_id" 2>/dev/null \
      | jq -e '[.. | objects | select(.key? == "service.name") | .value.stringValue] | index("iki-server")' >/dev/null; then
    pass "trace $trace_id reached Tempo through the OTLP collector"
    trace_ok=1
    break
  fi
  sleep 2
done
[ -n "${trace_ok:-}" ] || fail "trace $trace_id never reached Tempo"

# --- Network policy -------------------------------------------------------------
probe() { # probe <host> <port>: exit 0 if a TCP connection succeeds within 3s
  kc exec "pod/$web_pod" -c web -- python -c \
    "import socket,sys; s=socket.socket(); s.settimeout(3); sys.exit(s.connect_ex(('$1', $2)))" \
    2>/dev/null
}
probe iki-db-rw 5432 || fail "web pod cannot reach Postgres"
probe keycloak.iki.localhost 8080 || fail "web pod cannot reach Keycloak (the identity provider)"
probe mailpit 1025 || fail "web pod cannot reach the mail server (Mailpit)"
probe seaweedfs 8333 || fail "web pod cannot reach object storage (SeaweedFS)"
if probe otel-lgtm 3000; then fail "web pod reached Grafana; only the OTLP port is allowed"; fi
pass "egress is default-deny: Postgres, Keycloak, OTLP, SMTP and S3 allowed, everything else blocked"
tasks_probe() { # as probe, from a task runner
  kc exec deploy/iki-tasks -c tasks -- python -c \
    "import socket,sys; s=socket.socket(); s.settimeout(3); sys.exit(s.connect_ex(('$1', $2)))" \
    2>/dev/null
}
tasks_probe webhook-receiver 8080 || fail "task runners cannot reach the webhook receiver"
if probe webhook-receiver 8080; then fail "web pod reached the webhook receiver; only task runners send"; fi
pass "only task runners reach webhook receivers"
tasks_probe seaweedfs 8333 || fail "task runners cannot reach object storage (SeaweedFS)"
pass "task runners reach object storage"
worker_python() { # runs Python in a worker pod, as a run's command would
  kc exec deploy/iki-worker -c worker -- /opt/iki/envs/iki__dna/sequence-tools/bin/python -I -c "$1" 2>/dev/null
}
if worker_python "import socket,sys; s=socket.socket(); s.settimeout(3); sys.exit(s.connect_ex(('1.1.1.1', 443)))"; then
  fail "a worker pod reached the internet directly; runs go through the egress proxy"
fi
refused=$(worker_python "
import socket
s = socket.create_connection(('iki-egress-proxy', 3128), timeout=5)
s.sendall(b'CONNECT eutils.ncbi.nlm.nih.gov:443 HTTP/1.1\r\n\r\n')
print(s.recv(200).split(b'\r\n')[0].decode())") || fail "a worker pod cannot reach the egress proxy"
[ "$refused" = "HTTP/1.1 407 Proxy Authentication Required" ] ||
  fail "the egress proxy answered a CONNECT without credentials with: $refused"
if probe iki-egress-proxy 3128; then fail "web pod reached the egress proxy; only workers do"; fi
pass "workers reach the internet only through the egress proxy, which wants a run's credentials"
worker_probe() { # as probe, from a worker pod, as a run's command would
  worker_python "import socket,sys; s=socket.socket(); s.settimeout(3); sys.exit(s.connect_ex(('$1', $2)))"
}
worker_probe iki-web 8000 || fail "a worker pod cannot reach the server (the web pods)"
worker_probe seaweedfs 8333 || fail "a worker pod cannot reach object storage (SeaweedFS)"
if worker_probe keycloak.iki.localhost 8080; then fail "a worker pod reached Keycloak; workers reach only the server, storage and the proxy"; fi
if worker_probe iki-db-rw 5432; then fail "a worker pod reached Postgres; workers never reach the database"; fi
pass "workers reach the server and object storage, and not the identity provider or the database"

# --- Export sandbox (ADR 0230) ------------------------------------------------------
# The fixture build has a plugin writer (acme/liquid_handling's Tecan worklist), so
# it runs the sandbox. Its pod must hold nothing and reach nothing; sso.py exports a
# file through it.
if [[ "$profile" == fixtures ]]; then
  forward deploy/iki-sandbox 18191 8091
  sandbox_ready=$(curl -sS -w ' HTTP %{http_code}' http://127.0.0.1:18191/healthz/ready)
  [[ "$sandbox_ready" == *" HTTP 200" ]] || fail "the sandbox isn't ready: $sandbox_ready"
  pass "the sandbox is ready: every writer module in the image loaded and passed its checks"

  # Addresses read from outside, so the sandbox's missing DNS can't make a probe pass.
  cluster_ip() { kubectl --context "$CONTEXT" -n "$1" get service "$2" -o 'jsonpath={.spec.clusterIP}'; }
  pod_ip() { kc get pods -l "$1" -o 'jsonpath={.items[0].status.podIP}'; }
  api_endpoint=$(kubectl --context "$CONTEXT" -n default get endpointslices \
    -l kubernetes.io/service-name=kubernetes -o 'jsonpath={.items[0].endpoints[0].addresses[0]}:{.items[0].ports[0].port}')
  db_ip=$(cluster_ip "$NS" iki-db-rw)
  targets=(
    "$db_ip:5432"
    "$(pod_ip cnpg.io/cluster=iki-db):5432"
    "$(cluster_ip "$NS" iki-web):8000"
    "$(pod_ip app.kubernetes.io/component=web):8000"
    "$(cluster_ip "$NS" seaweedfs):8333"
    "$(cluster_ip "$NS" iki-egress-proxy):3128"
    "$(cluster_ip kube-system kube-dns):53"
    "$(cluster_ip default kubernetes):443"
    "$api_endpoint"
    "169.254.169.254:80"
    "1.1.1.1:443"
  )
  for target in "${targets[@]}"; do
    [[ "$target" =~ ^[0-9a-f.:]+:[0-9]+$ ]] || fail "couldn't read an address to probe from the sandbox: '$target'"
  done
  # The same probe reaches Postgres from a web pod, so a refusal below is the policy's.
  probe "$db_ip" 5432 || fail "web pod cannot reach Postgres at $db_ip:5432 (the probe's control)"
  isolation=$(kc exec deploy/iki-sandbox -c sandbox -- /opt/iki/venv/bin/python -I -c '
import os
import socket
import sys
import threading

problems = []
if os.path.exists("/var/run/secrets/kubernetes.io/serviceaccount"):
    problems.append("a service account token is mounted")
# The server image sets IKI_STATIC_ROOT (a path) for every container; nothing else.
IMAGE = {"IKI_STATIC_ROOT"}


def unwanted(names):
    return sorted(
        n for n in names
        if (n.startswith(("IKI_", "AWS_", "GOOGLE_")) or "DATABASE" in n) and n not in IMAGE
    )


with open("/proc/1/environ", "rb") as f:
    launcher = [e.split(b"=", 1)[0].decode() for e in f.read().split(b"\0") if e]
if unwanted(os.environ):
    problems.append(f"the container has {unwanted(os.environ)}")
# The launcher re-executes itself with nothing in its environment at all.
if launcher:
    problems.append(f"the sandbox process has {sorted(launcher)}")
found = {}


def look_up():
    try:
        found["address"] = [a[4][0] for a in socket.getaddrinfo("kubernetes.default.svc", 443)]
    except OSError as error:
        found["error"] = error


lookup = threading.Thread(target=look_up, daemon=True)
lookup.start()
lookup.join(30)
for address in found.get("address", ()):
    problems.append(f"DNS resolved kubernetes.default.svc to {address}")
for target in sys.argv[1:]:
    host, port = target.rsplit(":", 1)
    s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
    s.settimeout(3)
    try:
        if s.connect_ex((host, int(port))) == 0:
            problems.append(f"connected to {target}")
    except OSError:
        pass
    finally:
        s.close()
print("\n".join(problems) or "isolated")
sys.exit(1 if problems else 0)
' "${targets[@]}" 2>&1) || fail "the sandbox isn't isolated: $isolation"
  [[ "$isolation" == isolated ]] || fail "the sandbox's isolation check said: $isolation"
  pass "the sandbox has no service account token and no IKI_, DATABASE, AWS_ or GOOGLE_ variables"
  pass "the sandbox resolves no names and reaches nothing: Postgres, web, S3, the egress proxy, DNS, the Kubernetes API (${targets[7]}, $api_endpoint), the metadata service, the internet"

  sandbox_ip=$(pod_ip app.kubernetes.io/component=sandbox)
  probe iki-sandbox 8090 || fail "web pod cannot reach the sandbox"
  tasks_probe iki-sandbox 8090 || fail "task runners cannot reach the sandbox"
  if probe "$sandbox_ip" 8091; then fail "web pod reached the sandbox's health port; only exports are open"; fi
  if worker_probe iki-sandbox 8090; then fail "a worker pod reached the sandbox; only web pods and task runners do"; fi
  if worker_probe "$sandbox_ip" 8090; then fail "a worker pod reached the sandbox's pod directly"; fi
  pass "web pods and task runners reach the sandbox's export port; workers don't, nor anyone its health port"
else
  sandbox=$(kc get deploy iki-sandbox --ignore-not-found -o name)
  [[ -z "$sandbox" ]] || fail "product cluster runs the export sandbox: $sandbox"
fi

# --- Keycloak -------------------------------------------------------------------
issuer=$(curl -fsS http://127.0.0.1:18080/realms/iki/.well-known/openid-configuration | jq -r .issuer)
[ "$issuer" = "http://keycloak.iki.localhost:8080/realms/iki" ] || fail "unexpected issuer: $issuer"
pass "Keycloak serves the iki realm (issuer $issuer)"

# --- Sign-in ----------------------------------------------------------------------
# The setup wizard or bootstrap Job, then Keycloak's real login page. Unbuffered: each check's
# line shows when it passed, not all of them at the end, so a slow or stuck check is plain.
PYTHONUNBUFFERED=1 uv run --directory "$here/../.." --quiet python -m deploy.dev.sso "${sso_args[@]}" \
  --iki-port 18000 --keycloak-port 18080 --mailpit-port 18025 --webhook-port 18090 --web "pod/$web_pod" --ops "pod/$ops"

# --- Slurm (make dev-slurm) ----------------------------------------------------------
if [[ "$IKI_DEV_SLURM" == 1 ]]; then
  docker exec iki-dev-slurm scontrol ping >/dev/null 2>&1 ||
    fail "the dev cluster binds MAFFT to the Slurm cluster, which isn't running: run make dev-slurm"
  uv run --directory "$here/../.." --quiet python -m deploy.dev.slurm.connect \
    --iki-port 18000 --keycloak-port 18080 check
fi

# --- SeaweedFS (S3) ---------------------------------------------------------------
anon=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:18333/)
[ "$anon" = 403 ] || fail "anonymous S3 request returned $anon"
buckets=$(curl -fsS --aws-sigv4 "aws:amz:us-east-1:s3" \
  --user "$(secret seaweedfs-s3 access-key):$(secret seaweedfs-s3 secret-key)" \
  http://127.0.0.1:18333/)
echo "$buckets" | grep -q "<Name>iki</Name>" || fail "bucket iki missing: $buckets"
pass "S3 rejects anonymous requests and lists bucket iki with signed ones"

# --- Files -----------------------------------------------------------------------
# A part URL signed with the web pod's settings, for the address browsers use
# (localhost:8333, Tilt's port-forward), takes bytes from this machine; Iki
# then assembles the part and reads it back. Nothing is left behind.
e2e_key="e2e/$(date +%s)-$RANDOM"
signed=$(kc exec "pod/$ops" -c web -- python -m iki_server.manage shell -c "
from iki_server.files import storage
upload = storage.start_multipart('$e2e_key')
print(upload, storage.part_url('$e2e_key', upload, 1))" | tail -1)
multipart=${signed%% *}
url=${signed#* }
case "$url" in http://localhost:8333/*) ;; *) fail "part URL doesn't name the public endpoint: $url" ;; esac
payload="iki end-to-end $e2e_key"
curl -fsS -X PUT --data-binary "$payload" "$url" >/dev/null || fail "PUT to the signed part URL failed"
expected=$(printf '%s' "$payload" | shasum -a 256 | cut -d' ' -f1)
got=$(kc exec "pod/$ops" -c web -- python -m iki_server.manage shell -c "
from iki_server.files import storage
parts = storage.uploaded_parts('$e2e_key', '$multipart')
storage.complete_multipart('$e2e_key', '$multipart', {1: parts[1][0][1]})
print(storage.digest('$e2e_key')[0])
storage.delete('$e2e_key')" | tail -1)
[ "$got" = "$expected" ] || fail "the stored bytes hash to $got, not $expected"
pass "a part sent to a URL signed with the web pod's settings is stored intact (SHA-256 $expected)"

# Registering in place: with the web pod's settings, Iki pins a version of an object
# in the lab bucket, which a later write doesn't change, and signs a download of it.
lab_key="runs/e2e-$(date +%s)-$RANDOM.csv"
pinned=$(kc exec "pod/$ops" -c web -- python -m iki_server.manage shell -c "
from iki_server.files import storage
s3 = storage.client_for('lab-data')
first = s3.put_object(Bucket='lab-data', Key='$lab_key', Body=b'well,od600\\nA1,0.42\\n')['VersionId']
s3.put_object(Bucket='lab-data', Key='$lab_key', Body=b'overwritten')
assert storage.versioned('lab-data')
assert storage.head('lab-data', '$lab_key', first)['version'] == first
sha, size = storage.digest_object('lab-data', '$lab_key', first)
print(sha, storage.download_url('s3://lab-data/$lab_key', first, 'plate.csv', 'text/csv'))" | tail -1)
lab_sha=${pinned%% *}
lab_url=${pinned#* }
fetched=$(curl -fsS "$lab_url" | shasum -a 256 | cut -d' ' -f1)
want=$(printf 'well,od600\nA1,0.42\n' | shasum -a 256 | cut -d' ' -f1)
[ "$lab_sha" = "$want" ] && [ "$fetched" = "$want" ] ||
  fail "the pinned version reads as $lab_sha and downloads as $fetched, not $want"
kc exec "pod/$ops" -c web -- python -m iki_server.manage shell -c "
from iki_server.files import storage
s3 = storage.client_for('lab-data')
for v in s3.list_object_versions(Bucket='lab-data', Prefix='$lab_key').get('Versions', []):
    s3.delete_object(Bucket='lab-data', Key='$lab_key', VersionId=v['VersionId'])" >/dev/null
pass "a registered object's version is pinned: a later write doesn't change what downloads"

# --- Sample data -------------------------------------------------------------------
# The installer's seed (iki-server load_samples): a project of its own, in a registry no team
# is offered for new projects, loaded once however often it runs.
before=$(kc exec "pod/$ops" -c web -- iki-server shell -c "
from iki_server.audit.models import AuditEvent
print(AuditEvent.objects.filter(action='samples.started').count())" | tail -1)
# From a pod labelled as a task runner's: a load scans its files, and the file scanner admits
# only Iki's web and task pods. Not in the task runner itself, whose memory it would share.
loader="iki-e2e-samples-$(openssl rand -hex 4)"
IKI_OPS_POD_AS=tasks "$here/ops-pod.sh" "$loader"
first=$(kc exec "pod/$loader" -c web -- iki-server load_samples --operator iki-dev --json | tail -1)
second=$(kc exec "pod/$loader" -c web -- iki-server load_samples --operator iki-dev --json | tail -1)
kc delete pod "$loader" --wait=false >/dev/null
project=$(jq -r .project_id <<<"$first")
[ -n "$project" ] && [ "$project" = "$(jq -r .project_id <<<"$second")" ] ||
  fail "two loads of the sample named different projects: $first, then $second"
if [ "$before" = 0 ]; then
  [ "$(jq -r .created <<<"$first")" = true ] || fail "the first load of the sample made nothing: $first"
fi
[ "$(jq -r .created <<<"$second")" = false ] || fail "loading the sample again made it again: $second"
offered=$(kc exec "pod/$ops" -c web -- iki-server shell -c "
from iki_server.org.models import Registry, Team
from iki_server.org.registries import for_team
chosen = Registry.objects.get(pk='$(jq -r .registry_id <<<"$first")')
print(sum(for_team(team).filter(pk=chosen.pk).exists() for team in Team.objects.all()))" | tail -1)
[ "$offered" = 0 ] || fail "the sample's registry is offered to $offered team(s) for new projects"
pass "the sample loads into project $(jq -r .project <<<"$first") once, in a registry no team is offered"

echo "All end-to-end checks passed."
