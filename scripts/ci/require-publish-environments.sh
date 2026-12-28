#!/usr/bin/env bash
# Check before any job references an environment. GitHub can create a missing
# environment on first use, with no tag restriction.
set -euo pipefail
repo=${1:?give the GitHub repository as OWNER/NAME}
for name in npm pypi crates-io; do
  endpoint="repos/$repo/environments/$name"
  if ! gh api "$endpoint" | jq -e '
    .deployment_branch_policy.custom_branch_policies == true and
    .deployment_branch_policy.protected_branches == false' >/dev/null ||
    ! gh api "$endpoint/deployment-branch-policies" | jq -e '
      .total_count == 1 and (.branch_policies | length) == 1 and
      .branch_policies[0].type == "tag" and .branch_policies[0].name == "v*"' >/dev/null; then
    echo "::error::Cannot verify the $name environment. Create it in $repo with only the v* tag rule and allow Actions to read its policies." >&2
    exit 1
  fi
done
