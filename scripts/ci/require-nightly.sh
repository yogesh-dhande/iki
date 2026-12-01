#!/usr/bin/env bash
# Require a successful Nightly run on main for exactly the commit being tagged.
set -euo pipefail

repo=${1:?give the GitHub repository as OWNER/NAME}
sha=$(git rev-parse "${2:-HEAD}^{commit}")
if ! run=$(gh api --method GET "repos/$repo/actions/workflows/nightly.yml/runs" \
  -f branch=main -f "head_sha=$sha" -f status=success -f per_page=1 \
  --jq '.workflow_runs[] | .html_url'); then
  exit 1
fi
if [[ -z "$run" ]]; then
  printf 'Commit %s needs a passing Nightly on main before release.\n' "$sha" >&2
  exit 1
fi
printf 'Nightly passed for %s: %s\n' "$sha" "$run"
