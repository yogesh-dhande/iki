#!/usr/bin/env bash
# Wait for the verified server index and graph report from Publish images for this tag, and
# the verified first-party server index (ADR 0400), which goes in OUTPUT/first-party.
set -euo pipefail

repo=${1:?Pass the GitHub repository as OWNER/NAME.}
tag=${2:?Pass the release tag.}
commit=${3:?Pass the full release commit.}
output=${4:?Pass the output directory.}

for ((attempt = 0; attempt < 80; attempt++)); do
  runs=$(gh api --method GET "repos/$repo/actions/workflows/publish.yml/runs" \
    -f event=push -f "head_sha=$commit" -f per_page=100)
  run=$(jq -c --arg tag "$tag" --arg commit "$commit" \
    'first(.workflow_runs[] | select(.head_branch == $tag and .head_sha == $commit)) // empty' \
    <<< "$runs")
  if [[ -n "$run" ]]; then
    id=$(jq -r '.id' <<< "$run")
    if gh run download "$id" --repo "$repo" --name verified-server-index --dir "$output" &&
      gh run download "$id" --repo "$repo" --name verified-first-party-index \
        --dir "$output/first-party"; then
      exit 0
    fi
    if [[ $(jq -r '.status' <<< "$run") == completed ]]; then
      echo "Publish images run $id ended without both downloadable verified server indexes." >&2
      exit 1
    fi
  fi
  sleep 30
done
echo "Timed out waiting for the verified server index for $tag ($commit)." >&2
exit 1
