#!/usr/bin/env bash
# The runbook's fence around Helm upgrades, on the dev cluster, with the Helm CI pins: the
# commands docs/disaster-recovery.md gives to hold the CronJobs and to lift that hold, run as
# written, around upgrades of the chart's CronJobs into recovery mode and out of it.
#
# Helm 4 applies a chart server-side and refuses to change a field another field manager
# owns. A fence that suspended the CronJobs with `kubectl patch` failed the upgrade that left
# recovery mode, and every planned upgrade made while file expiry was fenced. Live run
# ikic-12072111 found it, where nothing short of a live run had looked. Here a CronJob must
# run only once neither the fence nor recovery mode holds it, and no upgrade may conflict.
#
# The chart's CronJobs are installed alone, as a release of their own in a namespace of
# their own: what Helm applies is what the chart renders for them, nothing else of the
# chart's starts, and the dev deployment in the iki namespace is left alone.
set -euo pipefail

CONTEXT=kind-iki
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
NS="iki-fence-test-$(openssl rand -hex 3)"
CRONJOBS=(iki-maintenance iki-backup-health)
pass() { printf '\033[1;32m  ok\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31mFAIL\033[0m %s\n' "$*" >&2; exit 1; }
kc() { kubectl --context "$CONTEXT" -n "$NS" "$@"; }

pinned=$(sed -n 's/^  HELM_VERSION: "\(.*\)"$/\1/p' "$ROOT/.github/workflows/ci.yml")
found=$(helm version --template '{{.Version}}')
[[ -n "$pinned" && "$found" == "$pinned" ]] ||
  fail "this checks the Helm CI pins (${pinned:-none found in ci.yml}); helm here is $found"

work=$(mktemp -d)
cleanup() {
  helm --kube-context "$CONTEXT" uninstall iki -n "$NS" >/dev/null 2>&1 || true
  kubectl --context "$CONTEXT" delete namespace "$NS" --wait=false >/dev/null 2>&1 || true
  rm -r -f -- "$work"
}
trap cleanup EXIT
kubectl --context "$CONTEXT" create namespace "$NS" >/dev/null

# The runbook's two blocks, from the fence's section: the hold, and its lift.
section=$(awk '/^## Fence the deployment$/ {on = 1; next} on && /^## / {exit} on' \
  "$ROOT/docs/disaster-recovery.md")
# The console blocks that apply under the fence's field manager, with or without the hold.
blocks() { awk -v held="$1" '/^```console$/ {body = ""; inside = 1; next}
  inside && /^```$/ {
    inside = 0
    if (body ~ /field-manager=iki-fence/ && (body ~ /"suspend":true/) == held) printf "%s", body
    next
  }
  inside {body = body $0 "\n"}' <<<"$section"; }
hold=$(blocks 1)
lift=$(blocks 0)
for block in "$hold" "$lift"; do
  [[ -n "$block" ]] || fail "the runbook's fence section has no hold or no lift block"
  # Every command names the iki namespace, the dev deployment's: they run in this one instead.
  [[ "$(grep -c 'kubectl ' <<<"$block")" == "$(grep -c 'kubectl -n iki ' <<<"$block")" ]] ||
    fail "a fence command doesn't name its namespace: $block"
done
runbook() {
  bash -euo pipefail -c "${1//kubectl -n iki /kubectl --context $CONTEXT -n $NS }" >"$work/runbook.log" 2>&1 ||
    fail "the runbook's $2 failed: $(tail -3 "$work/runbook.log")"
}

# The chart's CronJobs, rendered as Helm would install them, as a chart of their own.
mkdir -p "$work/chart/templates" "$work/chart/files"
printf 'apiVersion: v2\nname: iki-cronjobs\nversion: 0.1.0\n' >"$work/chart/Chart.yaml"
printf '{{ .Files.Get "files/cronjobs.yaml" }}\n' >"$work/chart/templates/cronjobs.yaml"
cat >"$work/values.yaml" <<'EOF'
environment: prod
publicUrl: https://iki.example.com
allowedHosts: [iki.example.com]
secretKey: {existingSecret: iki-secret-key}
encryptionKeys: {existingSecret: iki-encryption-keys}
database: {existingSecret: iki-db-app, migrator: {existingSecret: iki-db-owner}}
forwardedAllowIps: 10.0.0.0/16
backupHealth: {provider: gcp, database: iki-db, project: iki-project}
EOF
upgrade() {
  helm template iki "$ROOT/deploy/helm/iki" -n "$NS" -f "$work/values.yaml" --set "recoveryMode=$1" \
    --show-only templates/maintenance-cronjob.yaml --show-only templates/backup-health.yaml \
    >"$work/chart/files/cronjobs.yaml"
  helm --kube-context "$CONTEXT" upgrade --install iki "$work/chart" -n "$NS" >"$work/helm.log" 2>&1 ||
    fail "$2: the upgrade with recoveryMode=$1 failed: $(tail -3 "$work/helm.log")"
}
expect() {
  local cronjob suspended
  for cronjob in "${CRONJOBS[@]}"; do
    suspended=$(kc get cronjob "$cronjob" -o jsonpath='{.spec.suspend}')
    [[ "${suspended:-false}" == "$1" ]] || fail "$2: $cronjob's suspend is ${suspended:-unset}, not $1"
  done
  pass "$2"
}

upgrade false "installed"
expect false "the chart's CronJobs run outside recovery mode"
runbook "$hold" hold
expect true "the fence holds them"
upgrade true "an incident"
expect true "recovery mode holds them too, and Helm took the fence's field without a conflict"
upgrade false "leaving recovery mode"
expect true "leaving recovery mode keeps the fence's hold, with no conflict"
runbook "$lift" lift
expect false "lifting the fence runs them again"

runbook "$hold" hold
upgrade false "a planned upgrade"
upgrade false "a second planned upgrade"
expect true "planned upgrades keep file expiry fenced, with no conflict"
upgrade true "an incident during the hold"
runbook "$lift" lift
expect true "lifting the fence in recovery mode leaves recovery mode's hold"
upgrade false "leaving recovery mode"
expect false "and leaving recovery mode then runs them"

upgrade true "a recovery cluster"
expect true "recovery mode alone holds them"
upgrade false "leaving recovery mode"
expect false "and alone lets them go"
# A pause and resume made with kubectl patch, as before the fence had a manager of its own:
# the resume leaves kubectl-patch owning suspend=false.
for cronjob in "${CRONJOBS[@]}"; do
  kc patch cronjob "$cronjob" --type=merge -p '{"spec":{"suspend":true}}' >/dev/null
  kc patch cronjob "$cronjob" --type=merge -p '{"spec":{"suspend":false}}' >/dev/null
done
runbook "$hold" hold
expect true "the fence's hold lands over an earlier kubectl patch"
upgrade true "an incident after it"
upgrade false "leaving recovery mode"
runbook "$lift" lift
expect false "and its lift lets them go"
pass "Helm upgrades neither conflict with the runbook's fence nor lift it (helm $found)"
