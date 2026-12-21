-- 5A. All tables live beside contract_versions. Only a paused operator
-- transition enables the new writer. No legacy upload is delegated implicitly.
ALTER TABLE uploads.writer DROP CONSTRAINT IF EXISTS writer_mode_check;
ALTER TABLE uploads.writer ADD CONSTRAINT writer_mode_check CHECK(mode IN ('legacy','paused','go','async'));

CREATE TABLE IF NOT EXISTS uploads.flow (
 singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
 document_owner text NOT NULL DEFAULT 'python' CHECK(document_owner IN ('python','paused','go')),
 single_admit boolean NOT NULL DEFAULT true, batch_admit boolean NOT NULL DEFAULT true,
 single_publish boolean NOT NULL DEFAULT true, batch_publish boolean NOT NULL DEFAULT true,
 single_consume boolean NOT NULL DEFAULT true, batch_consume boolean NOT NULL DEFAULT true,
 document_backlog_limit integer NOT NULL DEFAULT 12 CHECK(document_backlog_limit BETWEEN 1 AND 5000),
 batch_inflight integer NOT NULL DEFAULT 4 CHECK(batch_inflight BETWEEN 1 AND 100),
 batch_per_manifest integer NOT NULL DEFAULT 2 CHECK(batch_per_manifest BETWEEN 1 AND 100)
);
INSERT INTO uploads.flow(singleton) VALUES(true) ON CONFLICT DO NOTHING;
-- Separate operator controls from service roles. Holding a shared lock
-- across a claim serializes pause or hand-off with the actual SQL transaction.
CREATE OR REPLACE FUNCTION uploads.flow_gate() RETURNS uploads.flow
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
 SELECT f FROM uploads.flow f WHERE singleton FOR SHARE
$$;
REVOKE ALL ON FUNCTION uploads.flow_gate() FROM PUBLIC;

CREATE TABLE IF NOT EXISTS uploads.delegations (
 id uuid PRIMARY KEY, session_id uuid NOT NULL REFERENCES uploads.sessions(id),
 binding text NOT NULL CHECK(binding ~ '^[0-9a-f]{64}$'),
 subject_hash text NOT NULL CHECK(subject_hash ~ '^[0-9a-f]{64}$'),
 tenant uuid NOT NULL, actor uuid NOT NULL, library uuid NOT NULL,
 target jsonb NOT NULL, action text NOT NULL CHECK(action IN ('create','append')),
 stage_version text NOT NULL CHECK(stage_version NOT IN ('','null')),
 sha text NOT NULL CHECK(sha ~ '^[0-9a-f]{64}$'),
 batch uuid REFERENCES uploads.batches(id), manifest text, item_revision integer,
 created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL, revoked_at timestamptz,
 CHECK(expires_at>created_at AND expires_at<=created_at+interval '24 hours'),
 CHECK((batch IS NULL AND manifest IS NULL AND item_revision IS NULL) OR
       (batch IS NOT NULL AND manifest IS NOT NULL AND item_revision IS NOT NULL AND item_revision>0)),
 UNIQUE(session_id,id)
);
CREATE UNIQUE INDEX IF NOT EXISTS live_delegation ON uploads.delegations(session_id) WHERE revoked_at IS NULL;

-- One operation per immutable session. A delivery generation is independent
-- of the execution lease and of the CSV item's revision.
CREATE TABLE IF NOT EXISTS uploads.dispatches (
 session_id uuid PRIMARY KEY REFERENCES uploads.sessions(id), delegation_id uuid NOT NULL,
 tenant uuid NOT NULL, batch uuid REFERENCES uploads.batches(id), item_revision integer,
 kind text NOT NULL CHECK(kind IN ('single','batch')), binding text NOT NULL,
 state text NOT NULL CHECK(state IN ('blocked','queued','running','retry','paused','stopped','dead','accepted','unknown')),
 generation bigint NOT NULL DEFAULT 0 CHECK(generation>=0), execution bigint NOT NULL DEFAULT 0,
 attempts integer NOT NULL DEFAULT 0, event_id uuid UNIQUE,
 lease_until timestamptz, next_at timestamptz NOT NULL DEFAULT now(),
 queued_at timestamptz, claimed_at timestamptz, finished_at timestamptz,
 changed_at timestamptz NOT NULL DEFAULT now(), reason text NOT NULL DEFAULT '',
 FOREIGN KEY(session_id,delegation_id) REFERENCES uploads.delegations(session_id,id),
 CHECK((kind='single' AND batch IS NULL AND item_revision IS NULL) OR
       (kind='batch' AND batch IS NOT NULL AND item_revision IS NOT NULL AND item_revision>0))
);
CREATE INDEX IF NOT EXISTS recover_dispatch ON uploads.dispatches(state,next_at,lease_until)
 WHERE state NOT IN ('accepted','stopped','dead');
CREATE TABLE IF NOT EXISTS uploads.outbox (
 event_id uuid PRIMARY KEY, session_id uuid NOT NULL REFERENCES uploads.dispatches(session_id),
 kind text NOT NULL CHECK(kind IN ('single','batch')), tenant uuid NOT NULL, generation bigint NOT NULL CHECK(generation>0),
 batch uuid, item_revision integer, dead boolean NOT NULL DEFAULT false, schema_version integer NOT NULL DEFAULT 1,
 created_at timestamptz NOT NULL DEFAULT now(), available_at timestamptz NOT NULL,
 published_at timestamptz, attempts integer NOT NULL DEFAULT 0, lease_until timestamptz,
 claim bigint NOT NULL DEFAULT 0, last_error text NOT NULL DEFAULT '', isolated_at timestamptz,
 UNIQUE(session_id,generation),
 CHECK((kind='single' AND batch IS NULL AND item_revision IS NULL) OR
       (kind='batch' AND batch IS NOT NULL AND item_revision IS NOT NULL AND item_revision>0))
);
CREATE INDEX IF NOT EXISTS due_import ON uploads.outbox(kind,available_at,event_id) WHERE published_at IS NULL AND isolated_at IS NULL;
CREATE TABLE IF NOT EXISTS uploads.delivery_log (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, event_id uuid,
 source text NOT NULL, reason text NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
-- The worker verifies that the still unique, live Keycloak binding really
-- belongs to the authorizing actor. Never mint a request subject for a job.
CREATE OR REPLACE FUNCTION uploads.delegated_editor(p_tenant uuid,p_actor uuid,p_library uuid,binding_hash text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE sub text;
BEGIN
 SELECT u.external_subject INTO sub FROM public.users u WHERE u.tenant_id=p_tenant AND u.id=p_actor;
 IF sub IS NULL OR binding_hash IS DISTINCT FROM encode(sha256(convert_to(sub,'UTF8')),'hex') THEN RETURN false; END IF;
 IF NOT EXISTS (SELECT 1 FROM uploads.resolve_subject(sub,true) a WHERE a.tenant=p_tenant AND a.actor=p_actor)
 THEN RETURN false; END IF;
 RETURN uploads.can_edit(p_tenant,p_actor,p_library,true);
END
$$;
REVOKE ALL ON FUNCTION uploads.delegated_editor(uuid,uuid,uuid,text) FROM PUBLIC;
-- Fair rotation across replicas, updated only when a batch event is claimed.
CREATE TABLE IF NOT EXISTS uploads.relay_turn (
 tenant uuid PRIMARY KEY, touched timestamptz NOT NULL DEFAULT now()
);
