#!/usr/bin/env bash
# Creates (or reuses) the local kind cluster and installs what Tilt doesn't
# manage: the CloudNativePG operator, the CSI snapshot driver, and generated
# development secrets.
# Safe to run repeatedly.
set -euo pipefail

CLUSTER=iki
CONTEXT="kind-${CLUSTER}"
NAMESPACE=iki
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# CloudNativePG operator chart, pinned by version and OCI digest. Helm refuses
# to install it if the digest doesn't match.
CNPG_CHART="oci://ghcr.io/cloudnative-pg/charts/cloudnative-pg:0.29.1@sha256:3245fa051bb21d0dd9246272f57a2760b4234817a164a3167d2a1e7fb9f63fd9"

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

fixtures=${IKI_DEV_FIXTURES:-0}
case "$fixtures" in
  0|1) ;;
  *) die "IKI_DEV_FIXTURES must be 0 (product) or 1 (CI fixtures)." ;;
esac

for tool in docker kind kubectl helm tilt openssl python3; do
  command -v "$tool" >/dev/null || die "$tool is not installed (see deploy/dev/README.md)"
done
docker info >/dev/null 2>&1 || die "Docker is not running"

kc() { kubectl --context "$CONTEXT" "$@"; }
if kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  # Removing installed plugins would leave their data behind (ADR 0034).
  if [[ "$fixtures" == 0 ]]; then
    lims=$(kc -n "$NAMESPACE" get deployment fake-lims --ignore-not-found -o name)
    if [[ -n "$lims" ]]; then
      die "This cluster has the CI fixture plugins installed. Use IKI_DEV_FIXTURES=1 to keep working with its data, or use a fresh kind cluster for product-only development."
    fi
  fi
  log "Reusing kind cluster '$CLUSTER'"
else
  log "Creating kind cluster '$CLUSTER'"
  kind create cluster --config "$HERE/kind-config.yaml" --wait 120s
fi
kubectl config use-context "$CONTEXT" >/dev/null

log "Installing the CloudNativePG operator"
helm upgrade --install cnpg "$CNPG_CHART" \
  --kube-context "$CONTEXT" \
  --namespace cnpg-system --create-namespace \
  --wait --timeout 5m >/dev/null

kc apply -f "$HERE/manifests/namespace.yaml" >/dev/null

# Images built on this machine are never pulled (manifests/local-images.yaml). The API server
# takes a moment to start applying the policy, and nothing that runs one may be created before.
log "Keeping locally built images from being pulled"
kc apply -f "$HERE/manifests/local-images.yaml" >/dev/null
pull_policies() {
  kc -n "$NAMESPACE" create --dry-run=server -f - \
    -o jsonpath='{.spec.initContainers[*].imagePullPolicy} {.spec.containers[*].imagePullPolicy}' <<'POD'
apiVersion: v1
kind: Pod
metadata: { name: local-image-check }
spec:
  securityContext: { runAsNonRoot: true, seccompProfile: { type: RuntimeDefault } }
  initContainers:
    - &container
      name: local-init
      image: iki-check:dev
      imagePullPolicy: IfNotPresent
      securityContext: { allowPrivilegeEscalation: false, capabilities: { drop: [ALL] } }
  containers:
    - { <<: *container, name: local }
    - { <<: *container, name: published, image: registry.example.org/iki-check:dev }
POD
}
policies=
for _ in $(seq 60); do
  policies=$(pull_policies 2>&1) || true
  [[ "$policies" == "Never Never IfNotPresent" ]] && break
  sleep 0.5
done
[[ "$policies" == "Never Never IfNotPresent" ]] ||
  die "Pods would pull locally built images: expected pull policies 'Never Never IfNotPresent', got '$policies'"

# The provisioner lists snapshots during each reconciliation, even with no setup builds.
# Volume snapshots (the CSI host-path driver), for managed volumes: server-side
# apply, since the CRDs are too big for the last-applied annotation.
log "Installing the CSI host-path driver and snapshot controller"
# The snapshot class needs its CRD established first: apply, wait, apply again.
kc apply --server-side --force-conflicts -f "$HERE/manifests/csi-hostpath.yaml" >/dev/null 2>&1 || true
kc wait --for=condition=Established --timeout=60s \
  crd/volumesnapshotclasses.snapshot.storage.k8s.io \
  crd/volumesnapshots.snapshot.storage.k8s.io \
  crd/volumesnapshotcontents.snapshot.storage.k8s.io >/dev/null
kc apply --server-side --force-conflicts -f "$HERE/manifests/csi-hostpath.yaml" >/dev/null
kc -n kube-system rollout status statefulset/csi-hostpathplugin --timeout=180s >/dev/null
kc -n kube-system rollout status deploy/snapshot-controller --timeout=180s >/dev/null

if [[ "$fixtures" == 1 ]]; then
  kc apply -f "$HERE/fixtures/namespaces.yaml" >/dev/null
  # The shared file system's and bucket's directories for Iki
  # (manifests/shared-filesystem.yaml, manifests/bucket.yaml): on the node,
  # writable by runs' user, as a deployment's administrator makes them.
  log "Making the shared file system's and bucket's directories for Iki"
  for d in iki-shared iki-bucket; do
    docker exec "${CLUSTER}-control-plane" sh -c \
      "mkdir -p /var/local/$d/iki && chown 10001:10001 /var/local/$d/iki && chmod 0750 /var/local/$d/iki"
  done
fi

# Browsers resolve the dev identity providers' *.localhost names to loopback.
# Inside kind, resolve them to the Services so issuer URLs agree. The fixture
# cluster also resolves PubChem to its local replay service.
corefile=$(kc -n kube-system get configmap coredns -o jsonpath='{.data.Corefile}')
patched=$corefile
rewrites=(
  "keycloak.iki.localhost keycloak.iki.svc.cluster.local"
  "shibboleth.iki.localhost shibboleth.iki.svc.cluster.local"
)
if [[ "$fixtures" == 1 ]]; then
  rewrites+=("pubchem.ncbi.nlm.nih.gov fake-pubchem.iki.svc.cluster.local")
fi
for names in "${rewrites[@]}"; do
  rewrite="rewrite name exact $names answer auto"
  if ! grep -qF "$rewrite" <<<"$patched"; then
    log "Pointing ${names%% *} at the in-cluster Service (CoreDNS)"
    patched=$(awk -v rule="    $rewrite" '{print} /^\.:53 \{/ {print rule}' <<<"$patched")
  fi
done
if [[ "$corefile" != "$patched" ]]; then
  kc -n kube-system create configmap coredns --from-literal=Corefile="$patched" \
    --dry-run=client -o yaml | kc apply -f - >/dev/null
  kc -n kube-system rollout restart deploy/coredns >/dev/null
  kc -n kube-system rollout status deploy/coredns --timeout=120s >/dev/null
fi

# Random development credentials, created once per cluster and never written
# to the repo. `make dev-creds` prints them.
rand() { openssl rand -base64 "$1" | tr -d '/+=\n' | cut -c1-"$2"; }
ensure_secret() {
  local name="$1"; shift
  if kc -n "$NAMESPACE" get secret "$name" >/dev/null 2>&1; then
    return
  fi
  log "Generating secret $name"
  kc -n "$NAMESPACE" create secret generic "$name" "$@" >/dev/null
}

ensure_secret iki-secret-key --from-literal=secret-key="$(rand 64 64)"
# The app's database role, iki_app: CloudNativePG reads the basic-auth Secret
# to create it; Iki reads the URI. (The schema owner's Secret, iki-db-app,
# comes from CloudNativePG itself.)
if ! kc -n "$NAMESPACE" get secret iki-db-runtime >/dev/null 2>&1; then
  app_password="$(rand 32 32)"
  log "Generating secrets iki-db-runtime-role and iki-db-runtime"
  kc -n "$NAMESPACE" create secret generic iki-db-runtime-role --type=kubernetes.io/basic-auth \
    --from-literal=username=iki_app --from-literal=password="$app_password" >/dev/null
  kc -n "$NAMESPACE" label secret iki-db-runtime-role cnpg.io/reload=true >/dev/null
  kc -n "$NAMESPACE" create secret generic iki-db-runtime \
    --from-literal=uri="postgresql://iki_app:${app_password}@iki-db-rw.${NAMESPACE}:5432/iki" >/dev/null
fi
# Fernet key: URL-safe base64 of 32 random bytes.
ensure_secret iki-encryption-keys --from-literal=keys="$(openssl rand -base64 32 | tr '+/' '-_')"
# Bundle signing key (ADR 0096): an Ed25519 seed, 32 random bytes in base64url.
ensure_secret iki-bundle-key --from-literal=key="$(openssl rand 32 | base64 | tr '+/' '-_' | tr -d '=')"
# The cluster trusts its own bundles under its environment's name (values-dev.yaml), so
# dev-ci imports a project's bundle again. Pods read it when they start.
if ! kc -n "$NAMESPACE" get configmap iki-bundle-trust >/dev/null 2>&1; then
  seed=$(kc -n "$NAMESPACE" get secret iki-bundle-key -o jsonpath='{.data.key}' | base64 -d)
  public=$(cd "$HERE/../.." && IKI_BUNDLE_SEED="$seed" uv run --quiet python -c \
    "import os; from iki_spec.bundles import keys; print(keys.public_text(keys.private_key(os.environ['IKI_BUNDLE_SEED'])))")
  log "Trusting the cluster's own bundles"
  kc -n "$NAMESPACE" create configmap iki-bundle-trust --from-literal=trusted="dev=$public" >/dev/null
fi
ensure_secret keycloak-dev \
  --from-literal=KC_BOOTSTRAP_ADMIN_USERNAME=admin \
  --from-literal=KC_BOOTSTRAP_ADMIN_PASSWORD="$(rand 24 24)" \
  --from-literal=IKI_DEV_OIDC_CLIENT_SECRET="$(rand 32 32)" \
  --from-literal=IKI_DEV_USER_PASSWORD="$(rand 18 18)"
# Store one independently generated base32 TOTP seed per development account.
otp_seed() { python3 -c 'import base64, secrets; print(base64.b32encode(secrets.token_bytes(20)).decode())'; }
ensure_secret keycloak-dev-otp \
  --from-literal=IKI_DEV_OTP_ALICE="$(otp_seed)" \
  --from-literal=IKI_DEV_OTP_BOB="$(otp_seed)" \
  --from-literal=IKI_DEV_OTP_CAROL="$(otp_seed)"
if ! kc -n "$NAMESPACE" get secret shibboleth-dev >/dev/null 2>&1; then
  log "Generating Shibboleth development credentials"
  (
    certs=$(mktemp -d)
    trap 'rm -rf "$certs"' EXIT
    campus_password=$(rand 24 24)
    # Apache's portable htpasswd format. The shared fixture password is randomly generated.
    password_hash=$(printf '%s\n' "$campus_password" | openssl passwd -apr1 -stdin)
    printf '%s:%s\n' ada "$password_hash" bea "$password_hash" tess "$password_hash" >"$certs/htpasswd"
    openssl req -new -x509 -newkey rsa:2048 -nodes -sha256 -days 365 \
      -subj '/CN=Iki dev campus' -keyout "$certs/signing-key" -out "$certs/signing-cert" 2>/dev/null
    ensure_secret shibboleth-dev --from-literal=password="$campus_password" \
      --from-file=htpasswd="$certs/htpasswd" --from-file=signing-key="$certs/signing-key" \
      --from-file=signing-cert="$certs/signing-cert"
  )
fi
ensure_secret grafana-dev --from-literal=admin-password="$(rand 24 24)"
if ! kc -n "$NAMESPACE" get secret seaweedfs-s3 >/dev/null 2>&1; then
  access_key="iki$(rand 24 17)"
  secret_key="$(rand 48 40)"
  s3_json=$(printf '{"identities":[{"name":"iki","credentials":[{"accessKey":"%s","secretKey":"%s"}],"actions":["Admin","Read","Write","List","Tagging"]}]}' \
    "$access_key" "$secret_key")
  ensure_secret seaweedfs-s3 \
    --from-literal=access-key="$access_key" \
    --from-literal=secret-key="$secret_key" \
    --from-literal=s3.json="$s3_json"
fi

if [[ "$fixtures" == 1 ]]; then
  # A certificate authority for the dev cluster's fake services that runs reach
  # over HTTPS (the fake LIMS, FoldCloud and PubChem): runs check TLS end to end,
  # through the egress proxy using the dev cluster's own CA.
  # Workers and the egress proxy trust iki-dev-ca's bundle: the public CAs
  # (certifi's, from the project's environment) and this one.
  if ! kc -n "$NAMESPACE" get secret fake-lims-tls >/dev/null 2>&1 ||
    ! kc -n "$NAMESPACE" get secret fake-foldcloud-tls >/dev/null 2>&1 ||
    ! kc -n "$NAMESPACE" get secret fake-pubchem-tls >/dev/null 2>&1; then
    log "Generating the dev CA and the fake services' certificates"
    certs=$(mktemp -d)
    trap 'rm -rf "$certs"' EXIT
    printf 'basicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n' >"$certs/ca.ext"
    openssl req -new -newkey rsa:2048 -nodes -subj "/CN=Iki dev CA" \
      -keyout "$certs/ca.key" -out "$certs/ca.csr" 2>/dev/null
    openssl x509 -req -in "$certs/ca.csr" -signkey "$certs/ca.key" -days 3650 \
      -extfile "$certs/ca.ext" -out "$certs/ca.crt" 2>/dev/null
    for service in fake-lims fake-foldcloud fake-pubchem; do
      host="$service.iki.svc"
      if [[ "$service" == fake-pubchem ]]; then host=pubchem.ncbi.nlm.nih.gov; fi
      printf 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:%s\nauthorityKeyIdentifier=keyid\n' \
        "$host" >"$certs/$service.ext"
      openssl req -new -newkey rsa:2048 -nodes -subj "/CN=$host" \
        -keyout "$certs/$service.key" -out "$certs/$service.csr" 2>/dev/null
      openssl x509 -req -in "$certs/$service.csr" -CA "$certs/ca.crt" -CAkey "$certs/ca.key" \
        -CAcreateserial -days 825 -extfile "$certs/$service.ext" -out "$certs/$service.crt" 2>/dev/null
    done
    public=$(cd "$HERE/../.." && uv run --quiet python -c "import certifi; print(certifi.where())")
    cat "$public" "$certs/ca.crt" >"$certs/bundle.pem"
    # Created, not applied: the bundle is too big for apply's annotation.
    kc -n "$NAMESPACE" delete secret iki-dev-ca --ignore-not-found >/dev/null
    kc -n "$NAMESPACE" create secret generic iki-dev-ca \
      --from-file=bundle.pem="$certs/bundle.pem" >/dev/null
    for service in fake-lims fake-foldcloud fake-pubchem; do
      kc -n "$NAMESPACE" delete secret "$service-tls" --ignore-not-found >/dev/null
      kc -n "$NAMESPACE" create secret tls "$service-tls" \
        --cert="$certs/$service.crt" --key="$certs/$service.key" >/dev/null
    done
  fi
  # The secrets plugins' actions declare (runSecrets): the example LIMS connector's
  # token, which the fake LIMS checks too, and the example models plugin's API
  # key and webhook secret, which the fake FoldCloud checks and signs with.
  ensure_secret iki-run-secrets
  ensure_run_secret() {
    local key="$1" value="$2"
    if [ -z "$(kc -n "$NAMESPACE" get secret iki-run-secrets -o "jsonpath={.data.${key//./\\.}}")" ]; then
      log "Adding $key to iki-run-secrets"
      kc -n "$NAMESPACE" patch secret iki-run-secrets --type merge \
        -p "{\"stringData\":{\"$key\":\"$value\"}}" >/dev/null
    fi
  }
  ensure_run_secret acme__lims_connector.LIMS_TOKEN "$(rand 32 32)"
  ensure_run_secret acme__hosted_models.FOLDCLOUD_API_KEY "$(rand 32 32)"
  ensure_run_secret acme__hosted_models.FOLDCLOUD_WEBHOOK_SECRET \
    "whsec_$(openssl rand -base64 32)"
fi
# The egress proxy's key for calling outside APIs (egressProxy.gatewayKey, ADR 0130).
if ! kc -n "$NAMESPACE" get secret iki-egress-gateway >/dev/null 2>&1; then
  log "Generating the egress proxy's gateway key"
  gateway=$(mktemp)
  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$gateway" 2>/dev/null
  kc -n "$NAMESPACE" create secret generic iki-egress-gateway \
    --from-file=key.pem="$gateway" >/dev/null
  rm -f "$gateway"
fi

log "Cluster ready. Next: 'tilt up' (interactive) or 'tilt ci' (headless)."
