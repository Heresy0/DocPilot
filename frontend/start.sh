#!/bin/sh
set -eu
# Only the public origin belongs in the CSP. Never interpolate a realm path or
# unvalidated input into Caddy's config.
issuer=${CONTRACT_OIDC_ISSUER:?Missing public OIDC issuer}
case "$issuer" in
    http://*|https://*) ;;
    *) echo "Invalid issuer scheme" >&2; exit 1 ;;
esac
scheme=${issuer%%://*}
authority=${issuer#*://}
origin="$scheme://${authority%%/*}"
case "$origin" in
    *'
'* ) echo "Invalid issuer" >&2; exit 1 ;;
esac
if ! printf '%s\n' "$origin" | grep -Eq '^https?://([a-zA-Z0-9._-]+|\[[0-9a-fA-F:]+\])(:[0-9]{1,5})?$'; then
    echo "Invalid issuer origin" >&2
    exit 1
fi
export OIDC_ORIGIN="$origin"
exec caddy run --config /etc/docpilot/Caddyfile --adapter caddyfile
