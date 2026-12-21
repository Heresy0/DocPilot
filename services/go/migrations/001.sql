CREATE SCHEMA IF NOT EXISTS uploads;
CREATE TABLE IF NOT EXISTS uploads.sessions(
 id uuid PRIMARY KEY, tenant uuid NOT NULL, actor uuid NOT NULL, request_key text NOT NULL,
 spec jsonb NOT NULL, bytes bigint NOT NULL CHECK(bytes>0), state text NOT NULL DEFAULT 'waiting',
 expires timestamptz NOT NULL DEFAULT now()+interval '24 hours',
 changed timestamptz NOT NULL DEFAULT now(), revision bigint NOT NULL DEFAULT 0,
 object_key text, version_id text, sha text, cleaned boolean NOT NULL DEFAULT false,
 UNIQUE(tenant,actor,request_key)
);
CREATE INDEX IF NOT EXISTS pending_cleanup ON uploads.sessions(expires) WHERE NOT cleaned;
