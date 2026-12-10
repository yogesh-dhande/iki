#!/usr/bin/env bash
# Scans every lockfile for known vulnerabilities (OSV database), for licenses
# outside the allowlist, and for releases less than 3 days old. Used by
# `make check-deps` and CI.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

licenses=$(grep -v '^\s*#' scripts/supply-chain/allowed-licenses.txt | grep -v '^\s*$' | paste -sd, -)
lockfiles=(--lockfile uv.lock --lockfile pnpm-lock.yaml --lockfile worker/Cargo.lock)
shopt -s nullglob
# The published writer SDK and standalone plugin writers have separate locks.
for lock in worker/crates/iki-writer/Cargo.lock {plugins,examples/plugins}/*/writers/*/Cargo.lock; do
  lockfiles+=(--lockfile "$lock")
done
# What the product and the separately run examples install.
for requirements in {plugins,examples/plugins}/*/requirements.txt; do
  lockfiles+=(--lockfile "$requirements")
done
# And what their images install, when an image locks its own packages.
for lock in {plugins,examples/plugins}/*/images/*/uv.lock; do
  lockfiles+=(--lockfile "$lock")
done

echo "==> Plugin images install what they lock (requirements.txt is uv.lock, exported)"
for lock in {plugins,examples/plugins}/*/images/*/uv.lock; do
  image=$(dirname "$lock")
  # Never coloured: uv colours its comments when FORCE_COLOR is set, as CI sets it.
  if ! (cd "$image" && uv export --frozen --no-emit-project --no-header --quiet --color never | diff -u requirements.txt - >&2); then
    echo "$image/requirements.txt isn't its uv.lock: run" \
      "\`uv export --frozen --no-emit-project --no-header -o requirements.txt\` there." >&2
    exit 1
  fi
  echo "$image: requirements.txt matches uv.lock."
done

echo "==> Known vulnerabilities (OSV)"
osv-scanner scan source --config osv-scanner.toml "${lockfiles[@]}"

echo "==> Licenses (allowlist: scripts/supply-chain/allowed-licenses.txt)"
osv-scanner scan source --config osv-scanner.toml --licenses="$licenses" "${lockfiles[@]}"

echo "==> Rust: advisories, licenses, banned crates and sources (cargo-deny)"
(cd worker && cargo deny --locked check)

echo "==> Releases at least 3 days old (uv.lock, Cargo.lock, plugins' pins and images; pnpm refuses them itself)"
uv run --no-project --quiet python scripts/supply-chain/release-age.py

echo "==> Image scan exceptions (.grype.yaml) haven't expired"
uv run --no-project --quiet python scripts/supply-chain/image-exceptions.py
