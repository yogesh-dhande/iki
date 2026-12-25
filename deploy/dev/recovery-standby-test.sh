#!/usr/bin/env bash
# Two independent PostgreSQL instances in a dev kind cluster.
set -euo pipefail
cd "$(dirname "$0")/../.."
context=${1:-kind-iki}
[[ "$context" == kind-* ]] || { echo "Use a local kind context." >&2; exit 2; }
namespace="iki-standby-test-$BASHPID"
work=$(mktemp -d)
publisher_password=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
kc() { kubectl --context "$context" -n "$namespace" "$@"; }
# shellcheck source=deploy/dev/recovery-lib.sh
source deploy/dev/recovery-lib.sh
cleanup() {
  rc=$?
  if ((rc != 0)); then
    for node in source recovery; do
      kc logs "deployment/$node" --tail=20 2>&1 |
        sed "s/$publisher_password/[test password]/g" >&2 || true
    done
  fi
  kubectl --context "$context" delete namespace "$namespace" --ignore-not-found --wait=false >/dev/null
  rm -rf "$work"
}
trap cleanup EXIT
node_ip=$(kubectl --context "$context" get nodes   -o 'jsonpath={.items[0].status.addresses[?(@.type=="InternalIP")].address}')
[[ -n "$node_ip" ]] || { echo "The local kind node has no address." >&2; exit 1; }
kubectl --context "$context" create namespace "$namespace" >/dev/null
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$work/tls.key" -out "$work/tls.crt" \
  -days 1 -subj /CN=source -addext "subjectAltName=DNS:source,IP:${node_ip}" >/dev/null 2>&1
kc create secret tls database-tls --cert="$work/tls.crt" --key="$work/tls.key" >/dev/null
for node in source recovery; do
  kc apply -f - >/dev/null <<YAML
apiVersion: v1
kind: Service
metadata: {name: $node}
spec:
  type: NodePort
  selector: {app: $node}
  ports: [{port: 5432}]
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: $node}
spec:
  selector: {matchLabels: {app: $node}}
  template:
    metadata: {labels: {app: $node}}
    spec:
      securityContext: {fsGroup: 999}
      volumes:
        - name: tls
          secret: {secretName: database-tls, defaultMode: 0640}
      containers:
        - name: postgres
          image: postgres:18.6-trixie@sha256:e3d24f6906d0760bf4da0dae872415391ededefad23fd471c47dc53b0ddf3c42
          args: ["-c", "wal_level=logical", "-c", "ssl=on", "-c", "ssl_cert_file=/tls/tls.crt", "-c", "ssl_key_file=/tls/tls.key", "-c", "log_statement=ddl", "-c", "log_error_verbosity=terse", "-c", "log_min_error_statement=panic", "-c", "log_min_duration_statement=-1", "-c", "log_parameter_max_length=0", "-c", "log_parameter_max_length_on_error=0"]
          env: [{name: POSTGRES_PASSWORD, value: "$publisher_password"}]
          volumeMounts: [{name: tls, mountPath: /tls, readOnly: true}]
          readinessProbe:
            exec: {command: [pg_isready, -U, postgres, -h, "127.0.0.1"]}
            periodSeconds: 1
YAML
done
for node in source recovery; do
  kc rollout status "deployment/$node" --timeout=120s
  # A TLS client can close a port-forward stream with a TCP reset and bring down
  # the entire tunnel. Use the isolated kind node's own address for these tests.
  port=$(kc get service "$node" -o 'jsonpath={.spec.ports[0].nodePort}')
  printf 'postgresql://postgres:%s@%s:%s/postgres' "$publisher_password" "$node_ip" "$port" >"$work/$node.url"
  printf '%s\n' "$port" >"$work/$node.port"
done
export IKI_TEST_DATABASE_URL
IKI_TEST_DATABASE_URL=$(cat "$work/source.url")
export IKI_TEST_RECOVERY_DATABASE_URL
IKI_TEST_RECOVERY_DATABASE_URL=$(cat "$work/recovery.url")
export PGSSLMODE=verify-full PGSSLROOTCERT="$work/tls.crt" PGCHANNELBINDING=require
export IKI_DB_SSLMODE="$PGSSLMODE" IKI_DB_SSLROOTCERT="$PGSSLROOTCERT" IKI_DB_CHANNEL_BINDING="$PGCHANNELBINDING"
export IKI_DB_SSLROOTCERT_SHA256
IKI_DB_SSLROOTCERT_SHA256=$(sha256sum "$work/tls.crt" | cut -d' ' -f1)
export IKI_TEST_STANDBY_SOURCE_CONNINFO
IKI_TEST_STANDBY_SOURCE_CONNINFO="host=source hostaddr=$node_ip port=$(cat "$work/source.port") user=postgres password=$publisher_password sslmode=verify-full sslrootcert=$work/tls.crt channel_binding=require require_auth=scram-sha-256 options=-crow_security=off"
export IKI_TEST_STANDBY_CONTEXT="$context" IKI_TEST_STANDBY_NAMESPACE="$namespace"
uv run --locked pytest -q server/tests/test_plugin_migrations.py::test_release_across_recovery_standby \
  server/tests/test_62ao_drain_audit.py::test_kind_driver_controls_the_owner_guard \
  deploy/live/test_standby_seed.py deploy/live/test_standby_run.py deploy/live/test_rds_audit.py
# The subscriber's DDL log never holds the publisher's password.
logs_hold_no_secret deployment/recovery "$publisher_password"
