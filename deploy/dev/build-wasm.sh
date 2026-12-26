#!/usr/bin/env bash
# Builds the WebAssembly modules in Docker, as the server image does, into iki-spec:
# iki-wasm, which `iki deploy build` checks plugins' rules and guards with (ADR 0127); the
# two worker modules and the standard library report beside them; and the modules
# first-party plugins' actions call, which `iki deploy build` puts in their bundles
# (ADR 0200). The dev cluster's builds run it first, so they need no Rust here.
#   deploy/dev/build-wasm.sh [ARTIFACT]
# ARTIFACT is a folder of the server's Wasm that build-server-wasm.yml exported: its files
# are checked and staged instead of building them, as on an arm64 machine, which can't
# emulate the amd64 build.
set -euo pipefail
cd "$(dirname "$0")/../.."
artifact=${1:-}
# The server's and the worker's builds may run it at once: each writes its own copy,
# then moves it into place.
tmp="$(mktemp -d spec/src/iki_spec/iki_wasm.XXXXXX)"
container=""
trap '[[ -z "$container" ]] || docker rm "$container" >/dev/null; rm -rf "$tmp"' EXIT
names=(iki_wasm.wasm iki_previews.wasm oligo-measurement.wasm dna-annotation.wasm
  rust-standard-library.html plasmid-tools.wasm oligo-checks.wasm)
if [[ -n "$artifact" ]]; then
  for name in "${names[@]}"; do
    install -m 0644 "$artifact/$name" "$tmp/$name"
  done
else
  image=$(scripts/build-wasm-image.sh)
  container="$(docker create --platform linux/amd64 "$image")"
  for file in /src/worker/target/wasm32-unknown-unknown/release/iki_wasm.wasm \
    /src/worker/target/wasm32-unknown-unknown/release/iki_previews.wasm \
    /src/worker/oligo-measurement.wasm /src/worker/dna-annotation.wasm \
    /src/worker/rust-standard-library.html /src/plugins/plasmid/data/plasmid-tools.wasm \
    /src/plugins/dna/data/oligo-checks.wasm; do
    name="${file##*/}"
    docker cp "$container:$file" - | tar -xO > "$tmp/$name"
    chmod 644 "$tmp/$name"
  done
fi
# Verify the staged canonical bytes before replacing any installed resource.
scripts/verify-server-wasm.sh --portable-only "$tmp"
mkdir -p spec/src/iki_spec/modules
# Browsers alone run the previews' readers: the web app's image build has its own copy.
rm "$tmp/iki_previews.wasm"
for module in plasmid-tools.wasm oligo-checks.wasm oligo-measurement.wasm dna-annotation.wasm; do
  install -m 0644 "$tmp/rust-standard-library.html" "spec/src/iki_spec/modules/$module.notices.html"
  mv "$tmp/$module" spec/src/iki_spec/modules/
done
mv "$tmp"/* spec/src/iki_spec/
# And the plugin runtime's wheel, which `iki deploy build` installs into the environments
# that declare it (ADR 0288); its build is the same on every machine.
scripts/build-plugin-runtime.sh
