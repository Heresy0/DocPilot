#!/bin/sh
# Root-owned forced command. Never evaluate SSH_ORIGINAL_COMMAND or accept arguments.
set -eu
[ "$#" -eq 0 ]
if [ ! -f /etc/docpilot/enabled ] || [ -L /etc/docpilot/enabled ]; then
    echo 'DocPilot release disabled' >&2
    exit 78
fi
cd /opt/docpilot
exec /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root /usr/bin/python3 -EsB deploy/cloud/ops.py receive
