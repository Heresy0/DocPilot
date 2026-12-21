#!/bin/sh
set -eu
secret() { cat "/run/secrets/$1"; }
mc alias set vault http://contract-originals:9000 "$(secret originals_admin)" "$(secret originals_password)" >/dev/null
mc mb --ignore-existing vault/contract-staging >/dev/null
mc version enable vault/contract-staging >/dev/null
mc anonymous set none vault/contract-staging >/dev/null
for role in writer cleaner archive auditor; do
    name="upload-$role"
    mc admin user add vault "$name" "$(secret "$role")" >/dev/null
    mc admin policy create vault "stage-$role" "/policies/staging-$role.json" >/dev/null
    case "$(mc admin user info vault "$name")" in *"stage-$role"*) continue ;; esac
    mc admin policy attach vault "stage-$role" --user "$name" >/dev/null
done
mc version info vault/contract-staging
