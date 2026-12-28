#!/usr/bin/env bash
# Build the release wheels in isolation, with the server image's portable Wasm.
# Usage: scripts/ci/pack-python.sh OUT [SERVER_WASM]
set -euo pipefail
cd "$(dirname "$0")/../.."
mkdir -p "${1:?give an empty wheel directory}"
out=$(realpath "$1")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
deploy/dev/build-wasm.sh "${2:-}"

# Give the build backends just the tracked sources and release inputs. In particular
# iki-spec checks the staged modules instead of rebuilding them with the host's Rust.
git ls-files -z -- LICENSE NOTICE cli spec codegen sdk/python server worker/crates/iki-writer |
  tar --null -T - -cf - | tar -C "$work" -xf -
spec=spec/src/iki_spec
cp "$spec"/{iki_wasm.wasm,rust-standard-library.html} server/iki_wasm.wasm.sha256 "$work/$spec/"
cp "$spec"/modules/*.{wasm,wasm.notices.html} "$work/$spec/modules/"
cp "$spec"/plugin_runtime/*.whl "$work/$spec/plugin_runtime/"
for project in sdk/python spec codegen server cli; do
  uv build --wheel --no-sources --exclude-newer '3 days' --out-dir "$out" "$work/$project"
done
uv run --locked --isolated --only-group release-manifest python scripts/ci/check_wheels.py "$out" > "$work/local"

# Only constrain external dependencies. Resolve the CLI's entire Iki graph from the
# wheels above, including the server on Python 3.14. No checkout on the import path.
uv export --locked --only-group lab-tests --no-emit-local --no-hashes --no-header --no-annotate > "$work/pins"
for version in 3.12 3.14; do
  venv="$work/python-$version"
  uv venv --python "$version" "$venv"
  uv pip install --python "$venv" --constraints "$work/pins" -c "$work/local" "$out"/iki_cli-*.whl
  uv pip check --python "$venv"
  "$venv/bin/python" -I scripts/ci/check_wheels.py "$out" --installed
  (
    cd "$work"
    "$venv/bin/iki" --help
    "$venv/bin/python" -I "$OLDPWD/cli/tests/test_bundle_verify.py"
  )
done
