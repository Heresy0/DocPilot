#!/bin/sh
# Only runs on an empty PGDATA. Avoid giving the two applications cluster admin rights.
set -eu
psql -v ON_ERROR_STOP=1 --username postgres --dbname postgres <<'SQL'
\getenv app_password APP_PASSWORD
\getenv identity_password IDENTITY_PASSWORD
CREATE ROLE contracts LOGIN PASSWORD :'app_password';
CREATE ROLE identity LOGIN PASSWORD :'identity_password';
CREATE DATABASE contracts OWNER contracts;
CREATE DATABASE identity OWNER identity;
REVOKE ALL ON DATABASE contracts FROM PUBLIC;
REVOKE ALL ON DATABASE identity FROM PUBLIC;
SQL
