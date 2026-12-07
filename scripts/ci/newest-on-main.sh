#!/usr/bin/env bash
# Whether a push to main should still start the post-merge suites: no newer code is on main.
#
# The suites share one concurrency slot, and whichever run enters it cancels the one inside.
# Push runs can reach the slot out of order (an older commit's run can queue behind a newer
# one's), so a run whose commit main has moved past must stay out, or it cancels newer suites.
# A newer push that changed only documentation runs no suites (changes.sh), so it does not
# make this run stale; any newer code change does, because that push's own run tests it.
#
#   REPO     OWNER/NAME
#   SHA      the commit this run tests
#   GH_TOKEN a token that can read the repository's refs
#
# Prints and writes newest=true or newest=false to $GITHUB_OUTPUT, and says why in the step
# summary. Fails rather than guess when it cannot read main.
set -euo pipefail

repo=${REPO:?give the GitHub repository as OWNER/NAME}
sha=${SHA:?give the commit this run tests}
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

head=
for attempt in 1 2 3; do
  if head=$(gh api "repos/$repo/git/ref/heads/main" --jq .object.sha) &&
    [[ $head =~ ^[0-9a-f]{40}$ ]]; then
    break
  fi
  head=
  if ((attempt < 3)); then sleep $((attempt * 10)); fi
done
if [[ -z $head ]]; then
  echo "::error::Could not read the head of main from the GitHub API."
  exit 1
fi

if [[ $head == "$sha" ]]; then
  newest=true
  why="$sha is the head of main."
else
  # The checkout may predate the newest push. Fetching main brings it, or a descendant.
  if ! git cat-file -e "$head^{commit}" 2>/dev/null; then
    git fetch --quiet --no-tags origin main
  fi
  if ! git cat-file -e "$head^{commit}" 2>/dev/null; then
    echo "::error::Could not fetch $head, the head of main."
    exit 1
  fi
  if ! git merge-base --is-ancestor "$sha" "$head"; then
    newest=false
    why="$sha is no longer on main (its head is $head), so its post-merge suites were skipped."
  else
    code=$(EVENT=push BASE=$sha HEAD=$head GITHUB_OUTPUT=/dev/null "$here/changes.sh" |
      sed -n 's/^code=//p')
    if [[ $code == true ]]; then
      newest=false
      why="Main has moved on from $sha to $head, with code changes. The newer push's run tests them, so this run skipped its post-merge suites rather than cancel that run's."
    else
      newest=true
      why="Main has moved on from $sha to $head, but only documentation changed since, which runs no post-merge suites."
    fi
  fi
fi

echo "$why"
echo "$why" >>"${GITHUB_STEP_SUMMARY:-/dev/null}"
echo "newest=$newest" | tee -a "${GITHUB_OUTPUT:-/dev/null}"
