#!/usr/bin/env bash
# Maintain one issue for main's nightly runs. The workflow serializes updates.
set -euo pipefail

title='Nightly test failures'
issue=$(gh issue list --repo "$REPO" --state all --label nightly --limit 100 --json number,title \
  --jq '.[] | select(.title == "Nightly test failures") | .number')

if [[ "$RESULT" == success ]]; then
  if [[ -n "$issue" ]] && [[ $(gh issue view --repo "$REPO" "$issue" --json state --jq .state) == OPEN ]]; then
    gh issue close --repo "$REPO" "$issue" --comment "Passed in $RUN_URL."
  fi
  exit
fi

body=$(mktemp)
trap 'rm -f "$body"' EXIT
failures=$(python3 scripts/ci/nightly_failures.py "$1")
{
  printf 'The [nightly run](%s) failed.\n\n' "$RUN_URL"
  if [[ -n "$failures" ]]; then
    printf 'Pytest reported these failures and errors. See the run for setup or runner failures.\n\n'
    printf '%s\n' "$failures" | sed 's/^/    /'
  else
    printf 'No failing test names were recorded. See the run log for setup, collection or runner errors.\n'
  fi
} > "$body"

if [[ -n "$issue" ]]; then
  gh api --method PATCH "repos/$REPO/issues/$issue" -F "body=@$body" -f state=open --silent
else
  if ! gh label list --repo "$REPO" --search nightly --json name --jq '.[].name' | grep -Fxq nightly; then
    gh label create nightly --repo "$REPO" --description 'Scheduled test failures' --color B60205
  fi
  gh issue create --repo "$REPO" --title "$title" --label nightly --body-file "$body"
fi
