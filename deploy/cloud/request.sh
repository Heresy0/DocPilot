#!/usr/bin/env bash
set +x
set -euo pipefail
[[ $GITHUB_REF == refs/heads/release/docpilot && $GITHUB_REPOSITORY == Heresy0/DocPilot ]]
[[ $GITHUB_SHA =~ ^[0-9a-f]{40}$ && $(git rev-parse HEAD) == "$GITHUB_SHA" ]]
[[ $SSH_HOST =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*$ && -n $SSH_PRIVATE_KEY && -n $SSH_KNOWN_HOSTS ]]
if [[ $APP_HOST =~ ^[0-9.]+$ ]]; then
  [[ "$SSH_HOST" == "$APP_HOST" ]] || { echo 'SSH target differs from tunnel approval.' >&2; exit 1; }
fi
umask 077
dir=$(mktemp -d)
trap 'rm -f -- "$dir/key" "$dir/known_hosts"; rmdir -- "$dir"' EXIT
printf '%s\n' "$SSH_PRIVATE_KEY" > "$dir/key"
printf '%s\n' "$SSH_KNOWN_HOSTS" > "$dir/known_hosts"
unset SSH_PRIVATE_KEY SSH_KNOWN_HOSTS
ssh-keygen -F "$SSH_HOST" -f "$dir/known_hosts" >/dev/null
head=$(gh api "repos/$GITHUB_REPOSITORY/git/ref/heads/release/docpilot" --jq '.object.sha')
[[ $head == "$GITHUB_SHA" ]] || { echo 'Newer release available. Approval expired.' >&2; exit 1; }
python3 deploy/cloud/ops.py request |
  env -u GH_TOKEN ssh -F /dev/null -T -i "$dir/key" \
    -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes \
    -o UserKnownHostsFile="$dir/known_hosts" -o GlobalKnownHostsFile=/dev/null \
    -o ClearAllForwardings=yes -o ConnectTimeout=12 -o ServerAliveInterval=20 -o ServerAliveCountMax=4 \
    -l docpilot-deploy -- "$SSH_HOST" docpilot-release
