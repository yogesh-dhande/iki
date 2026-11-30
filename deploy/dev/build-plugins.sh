#!/usr/bin/env bash
# Compile the deployment's plugins for one of Tilt's two independent image builds.
# IKI_DEV_FIXTURES=1 adds dev-ci's fixture overlay, and IKI_DEV_SLURM=1 the container
# Slurm cluster's (`make dev-slurm`), composed by config.py.
set -euo pipefail
cd "$(dirname "$0")/../.."
image=$1
shift
config=deploy/dev
overlays=()
case "${IKI_DEV_FIXTURES:-0}" in
  0) ;;
  1)
    overlays+=(fixtures)
    set -- "$@" --test-only
    ;;
  *) echo "IKI_DEV_FIXTURES must be 0 (product) or 1 (CI fixtures)." >&2; exit 1 ;;
esac
case "${IKI_DEV_SLURM:-0}" in
  0) ;;
  1) overlays+=(slurm) ;;
  *) echo "IKI_DEV_SLURM must be 0 or 1." >&2; exit 1 ;;
esac
if (( ${#overlays[@]} )); then
  config="build/dev/$image-config"
  rm -rf "$config"
  uv run --frozen python deploy/dev/config.py "$config" "${overlays[@]}"
fi
exec uv run --frozen iki deploy build "$config" --allow-local "$@"
