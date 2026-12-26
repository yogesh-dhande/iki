#!/usr/bin/env bash
# Build a release's first-party server image (ADR 0400): the release's server image with
# every plugin in plugins/, each pinned to this commit, added as a lab's config repository
# adds its plugins: `iki deploy build` on the lockfile scripts/ci/first_party_lock.py
# writes, then deploy/plugins.Dockerfile on the server image.
#   first-party-image.sh SERVER [docker buildx build options...]
# SERVER is the server image the build starts from, pinned by digest: a registry's
# (ghcr.io/<owner>/iki-server@sha256:...) or a local OCI layout's
# (oci-layout:///path/to/layout@sha256:...). The options say the platform and where the
# image goes, as for any docker buildx build.
# IKI_SERVER_WASM names a folder of the server's verified Wasm (build-server-wasm.yml's
# artifact) for the build to stage instead of building it.
#
# The build takes this commit's plugins from the checkout itself (first_party_lock.py
# --seed-cache), and the lockfile names Iki's repository and the commit, which is what
# the image records.
set -euo pipefail
cd "$(dirname "$0")/../.."
server=${1:?Pass the server image the build starts from, pinned by digest.}
shift
if [[ ! "$server" =~ ^[^@[:space:]]+@sha256:[0-9a-f]{64}$ ]]; then
  echo "Pin the server image by digest: $server" >&2
  exit 2
fi
work=$(mktemp -d)
pin=spec/src/iki_spec/iki_wasm.wasm.sha256
had_pin=0
if [[ -e "$pin" ]]; then had_pin=1; fi
cleanup() {
  rm -rf -- "$work"
  if (( ! had_pin )); then rm -f -- "$pin"; fi
}
trap cleanup EXIT

# iki-spec's Wasm, which `iki deploy build` checks plugins with and puts in their bundles,
# with the pin the server image carries beside it: a pinned build checks it again (ADR 0288).
deploy/dev/build-wasm.sh ${IKI_SERVER_WASM:+"$IKI_SERVER_WASM"} >&2
install -m 0644 server/iki_wasm.wasm.sha256 "$pin"
# The plugin runtime's wheel, which the bundles of plugins that declare it carry: the same
# bytes the server image's iki-spec has (ADR 0288).
scripts/build-plugin-runtime.sh >&2

python3 -IB scripts/ci/first_party_lock.py "$work/config" --seed-cache "$work/cache" >&2
XDG_CACHE_HOME="$work/cache" uv run --frozen iki deploy build "$work/config" \
  --output "$work/context/plugins" >&2

# The writers' builder stage runs as linux/amd64 (ADR 0230): an arm64 machine runs it
# through QEMU, registered from tonistiigi/binfmt's qemu-v10.0.4 (2026-01-29).
if [[ "$(uname -m)" == aarch64 && ! -e /proc/sys/fs/binfmt_misc/qemu-x86_64 ]]; then
  docker run --privileged --rm \
    docker.io/tonistiigi/binfmt@sha256:8f58e6214f4cc9dc83ce8f5acad1ece508eb6b20e696a8c1e9f274481982c541 \
    --install amd64 >&2
fi

base=("--build-arg" "IKI_SERVER_IMAGE=$server")
if [[ "$server" == oci-layout://* ]]; then
  # A local layout is named for the build, which reads the image from it by digest.
  base=("--build-arg" "IKI_SERVER_IMAGE=iki-release-server"
    "--build-context" "iki-release-server=$server")
fi
docker buildx build --file deploy/plugins.Dockerfile "${base[@]}" \
  --provenance=false --sbom=false "$@" "$work/context"
