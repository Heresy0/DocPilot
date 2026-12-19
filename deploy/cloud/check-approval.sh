#!/usr/bin/env bash
set -euo pipefail
[[ $GITHUB_REPOSITORY == Heresy0/DocPilot && $GITHUB_REF == refs/heads/release/docpilot ]]
# Public repository metadata. Fail closed, including a missing environment or API error.
url="https://api.github.com/repos/Heresy0/DocPilot/environments/production-docpilot"
curl --disable -fsS --max-time 20 "$url" |
  jq -e '.name == "production-docpilot" and .deployment_branch_policy.custom_branch_policies
         and any(.protection_rules[]; .type == "required_reviewers" and (.reviewers | length > 0))' >/dev/null
curl --disable -fsS --max-time 20 "$url/deployment-branch-policies" |
  jq -e '.total_count == 1 and .branch_policies[0].type == "branch"
         and .branch_policies[0].name == "release/docpilot"' >/dev/null
