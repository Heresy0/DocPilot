#!/usr/bin/env bash
# Run on the operator's client. Keep key selection and the pinned server identity in OpenSSH.
set -euo pipefail
if [[ $# != 1 || ! $1 =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]]; then
    echo "Usage: bash deploy/cloud/tunnel.sh SSH_ALIAS" >&2
    exit 2
fi
opts=(-o BatchMode=yes -o ExitOnForwardFailure=yes -o StrictHostKeyChecking=yes
      -o UpdateHostKeys=no -o ForwardAgent=no -o ForwardX11=no -o PermitLocalCommand=no
      -o ControlMaster=no -o ControlPath=none -o GatewayPorts=no
      -o ConnectTimeout=12 -o ServerAliveInterval=20 -o ServerAliveCountMax=3)
config=$(ssh -G "${opts[@]}" -- "$1" 2>/dev/null)
if grep -Eq '^(localforward|remoteforward|dynamicforward) |^clearallforwardings yes' <<<"$config"; then
    echo "Use an SSH alias without custom port forwards." >&2
    exit 2
fi
exec ssh -NT "${opts[@]}" -L 127.0.0.1:18112:127.0.0.1:18112 -- "$1"
