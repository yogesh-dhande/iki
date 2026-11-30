#!/usr/bin/env bash
# Compare the trial merge with origin/main, like the PR's CI merge commit.
set -euo pipefail

base=$(git merge-base origin/main HEAD || true)
changes=$(EVENT=pull_request BASE="$base" HEAD=HEAD scripts/ci/changes.sh)
suite=pr-with-migrations
if grep -Fxq 'migrations=false' <<< "$changes"; then
  suite=pr
fi
# The coordinator runs the other Python suites separately.
exec uv run pytest -q -p pytest_ci_scope --ci-suite="$suite" server/tests "$@"
