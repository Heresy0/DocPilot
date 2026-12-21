-- Apply with 001..003 in the same database as public.contract_versions.
-- The migration principal owns this schema. Application roles must not own it.
CREATE TABLE IF NOT EXISTS uploads.writer (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    mode text NOT NULL CHECK (mode IN ('legacy','paused','go'))
);
INSERT INTO uploads.writer(mode) VALUES ('legacy') ON CONFLICT DO NOTHING;

-- Returning from a mode check with protect=true holds a shared lock until COMMIT.
-- Changes of writer wait for active registrations and prevent new registrations.
CREATE OR REPLACE FUNCTION uploads.writer_mode(protect boolean)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE active text;
BEGIN
    IF protect THEN
        SELECT mode INTO STRICT active FROM uploads.writer WHERE singleton FOR SHARE;
    ELSE
        SELECT mode INTO STRICT active FROM uploads.writer WHERE singleton;
    END IF;
    RETURN active;
END
$$;
REVOKE ALL ON FUNCTION uploads.writer_mode(boolean) FROM PUBLIC;

ALTER TABLE uploads.sessions
    ADD COLUMN IF NOT EXISTS fingerprint text,
    ADD COLUMN IF NOT EXISTS candidate text,
    ADD COLUMN IF NOT EXISTS formal_version text,
    ADD COLUMN IF NOT EXISTS accepted_at timestamptz,
    ADD COLUMN IF NOT EXISTS batch_revision integer;

-- Retain all attempts, including writes that outlived an aborted SQL transaction.
CREATE TABLE IF NOT EXISTS uploads.candidates (
    session_id uuid NOT NULL REFERENCES uploads.sessions(id),
    attempt bigint NOT NULL,
    object_key text NOT NULL UNIQUE CHECK (object_key ~ '^[0-9a-f]{32}[.](pdf|docx)$'),
    formal_version text,
    created timestamptz NOT NULL DEFAULT now(),
    verified timestamptz,
    PRIMARY KEY(session_id,attempt)
);
CREATE INDEX IF NOT EXISTS session_state_time ON uploads.sessions(state,changed);
CREATE INDEX IF NOT EXISTS actor_batches ON uploads.batches(tenant,actor,created DESC,id);

-- The caller has no SELECT or UPDATE privileges on identity or grant tables.
-- Lock the exact subject binding and tenant before considering a library.
CREATE OR REPLACE FUNCTION uploads.resolve_subject(subject text, protect boolean)
RETURNS TABLE(tenant uuid, actor uuid) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF (SELECT count(*) FROM public.users WHERE external_subject=subject) <> 1 THEN
        RETURN;
    END IF;
    IF protect THEN
        RETURN QUERY
        SELECT u.tenant_id,u.id FROM public.users u JOIN public.tenants t ON u.tenant_id=t.id
        WHERE u.external_subject=subject AND u.status='active' AND t.status='active'
        FOR SHARE OF u,t;
    ELSE
        RETURN QUERY
        SELECT u.tenant_id,u.id FROM public.users u JOIN public.tenants t ON u.tenant_id=t.id
        WHERE u.external_subject=subject AND u.status='active' AND t.status='active';
    END IF;
END
$$;
REVOKE ALL ON FUNCTION uploads.resolve_subject(text,boolean) FROM PUBLIC;

-- A personal edit grant suffices. Otherwise a complete active department path
-- must qualify. Company visibility alone never grants edit rights. FOR SHARE
-- conflicts with permission downgrades, membership removal and disabling a unit.
CREATE OR REPLACE FUNCTION uploads.can_edit(tid uuid, uid uuid, lib uuid, protect boolean)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF protect THEN
        PERFORM 1 FROM public.knowledge_bases k
        WHERE k.id=lib AND k.tenant_id=tid AND k.status='active' FOR SHARE;
        IF NOT FOUND THEN RETURN false; END IF;
        PERFORM 1 FROM public.knowledge_base_user_grants g
        WHERE g.tenant_id=tid AND g.user_id=uid AND g.knowledge_base_id=lib
          AND g.permission IN ('editor','admin') FOR SHARE;
        IF FOUND THEN RETURN true; END IF;
        PERFORM 1 FROM public.knowledge_base_department_grants g
        JOIN public.department_memberships m USING(tenant_id,department_id)
        JOIN public.departments d ON d.tenant_id=g.tenant_id AND d.id=g.department_id
        WHERE g.tenant_id=tid AND m.user_id=uid AND g.knowledge_base_id=lib
          AND g.permission IN ('editor','admin') AND d.status='active'
        ORDER BY g.department_id LIMIT 1 FOR SHARE OF g,m,d;
        RETURN FOUND;
    END IF;
    RETURN EXISTS (
        SELECT 1 FROM public.knowledge_bases k
        WHERE k.id=lib AND k.tenant_id=tid AND k.status='active'
          AND (EXISTS (
                SELECT 1 FROM public.knowledge_base_user_grants g
                WHERE g.tenant_id=tid AND g.user_id=uid AND g.knowledge_base_id=lib
                  AND g.permission IN ('editor','admin')
              ) OR EXISTS (
                SELECT 1 FROM public.knowledge_base_department_grants g
                JOIN public.department_memberships m USING(tenant_id,department_id)
                JOIN public.departments d ON d.tenant_id=g.tenant_id AND d.id=g.department_id
                WHERE g.tenant_id=tid AND m.user_id=uid AND g.knowledge_base_id=lib
                  AND g.permission IN ('editor','admin') AND d.status='active'
              ))
    );
END
$$;
REVOKE ALL ON FUNCTION uploads.can_edit(uuid,uuid,uuid,boolean) FROM PUBLIC;

CREATE OR REPLACE FUNCTION uploads.editable_libraries(tid uuid, uid uuid)
RETURNS SETOF uuid LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT id FROM public.knowledge_bases
    WHERE tenant_id=tid AND status='active' AND uploads.can_edit(tid,uid,id,false)
$$;
REVOKE ALL ON FUNCTION uploads.editable_libraries(uuid,uuid) FROM PUBLIC;
