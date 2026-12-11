#!/usr/bin/env bash
# Two independent PostgreSQL instances in a dev kind cluster.
set -euo pipefail
cd "$(dirname "$0")/../.."
context=${1:-kind-iki}
[[ "$context" == kind-* ]] || { echo "Use a local kind context." >&2; exit 2; }
namespace="iki-standby-test-$BASHPID"
work=$(mktemp -d)
forwarders=()
kc() { kubectl --context "$context" -n "$namespace" "$@"; }
cleanup() {
  rc=$?
  if ((rc != 0)); then
    for node in source recovery; do
      if [[ -f "$work/$node.log" ]]; then tail -12 "$work/$node.log" >&2; fi
      kc logs "deployment/$node" --tail=20 2>&1 |
        sed 's/standby-test-local-only/[test password]/g' >&2 || true
    done
  fi
  for pid in "${forwarders[@]}"; do kill "$pid" 2>/dev/null || true; done
  kubectl --context "$context" delete namespace "$namespace" --ignore-not-found --wait=false >/dev/null
  rm -rf "$work"
}
trap cleanup EXIT
kubectl --context "$context" create namespace "$namespace" >/dev/null
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$work/tls.key" -out "$work/tls.crt" \
  -days 1 -subj /CN=source -addext 'subjectAltName=DNS:source' >/dev/null 2>&1
kc create secret tls database-tls --cert="$work/tls.crt" --key="$work/tls.key" >/dev/null
for node in source recovery; do
  kc apply -f - >/dev/null <<YAML
apiVersion: v1
kind: Service
metadata: {name: $node}
spec:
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
          args: ["-c", "wal_level=logical", "-c", "ssl=on", "-c", "ssl_cert_file=/tls/tls.crt", "-c", "ssl_key_file=/tls/tls.key", "-c", "log_statement=ddl"]
          env: [{name: POSTGRES_PASSWORD, value: standby-test-local-only}]
          volumeMounts: [{name: tls, mountPath: /tls, readOnly: true}]
          readinessProbe:
            exec: {command: [pg_isready, -U, postgres, -h, "127.0.0.1"]}
            periodSeconds: 1
YAML
done
for node in source recovery; do
  kc rollout status "deployment/$node" --timeout=120s
  kc port-forward --address 127.0.0.1 "service/$node" :5432 >"$work/$node.log" 2>&1 &
  forwarders+=("$!")
  deadline=$((SECONDS + 20))
  until port=$(sed -n 's/Forwarding from 127\.0\.0\.1:\([0-9]*\) -> 5432/\1/p' "$work/$node.log") &&
    [[ -n "$port" ]]; do
    ((SECONDS < deadline)) || { cat "$work/$node.log" >&2; exit 1; }
    sleep 0.2
  done
  printf 'postgresql://postgres:standby-test-local-only@127.0.0.1:%s/postgres?sslmode=disable' "$port" >"$work/$node.url"
done
export IKI_TEST_DATABASE_URL
IKI_TEST_DATABASE_URL=$(cat "$work/source.url")
export IKI_TEST_RECOVERY_DATABASE_URL
IKI_TEST_RECOVERY_DATABASE_URL=$(cat "$work/recovery.url")
export IKI_TEST_STANDBY_SOURCE_CONNINFO='host=source port=5432 user=postgres password=standby-test-local-only sslmode=verify-full sslrootcert=/tls/tls.crt channel_binding=require options=-crow_security=off'
export IKI_TEST_STANDBY_CONTEXT="$context" IKI_TEST_STANDBY_NAMESPACE="$namespace"
uv run --locked pytest -q server/tests/test_plugin_migrations.py::test_release_across_recovery_standby \
  deploy/live/test_standby_seed.py deploy/live/test_standby_run.py deploy/live/test_rds_audit.py
if kc logs deployment/recovery | rg -q 'standby-test-local-only'; then
  echo "The subscriber's DDL log contains the publisher password." >&2
  exit 1
fi
