-- Same primary. Existing non-login owner only. This is additive for v0.2.0.
SET LOCAL ROLE upload_migrator;
CREATE OR REPLACE VIEW uploads.cleanup_candidates WITH (security_barrier=true) AS
 SELECT s.id,s.tenant,s.state,s.revision,s.changed,s.expires,s.object_key,
        s.bytes::bigint*greatest(s.transfers,1) AS reserved_bytes
 FROM uploads.sessions s
 WHERE NOT s.cleaned
 AND (
   (s.state='accepted' AND s.receipt IS NOT NULL AND s.accepted_at IS NOT NULL
    AND EXISTS (SELECT FROM public.contract_tasks t
                WHERE t.id=(s.receipt->>'task_id')::uuid AND t.version_id=(s.receipt->>'version_id')::uuid
                AND t.status='succeeded')
    AND (s.multipart IS NULL OR s.changed < now()-interval '5 minutes'))
   OR (s.receipt IS NULL AND s.accepted_at IS NULL AND (
     (s.state IN ('cancelled','expired','rejected') AND s.changed < now()-interval '5 minutes')
     OR (s.state IN ('waiting','staged','parts','merging') AND s.expires<=now()
         AND s.changed < now()-interval '5 minutes')
     OR (s.state='receiving' AND s.changed < now()-interval '10 minutes')
   ))
 )
 AND NOT EXISTS (SELECT FROM uploads.dispatches d WHERE d.session_id=s.id
                 AND (d.lease_until IS NOT NULL OR d.state<>CASE WHEN s.state='accepted' THEN 'accepted' ELSE 'stopped' END))
 AND NOT EXISTS (SELECT FROM uploads.outbox o WHERE o.session_id=s.id
                 AND (o.published_at IS NULL OR o.isolated_at IS NOT NULL OR o.lease_until IS NOT NULL OR o.dead))
 AND NOT EXISTS (SELECT FROM public.outbox_events o
                 WHERE (o.subject_id=s.id OR o.subject_id=(s.receipt->>'task_id')::uuid)
                 AND (o.published_at IS NULL OR o.isolated_at IS NOT NULL OR o.lease_until IS NOT NULL OR o.dead));
RESET ROLE;
GRANT SELECT ON uploads.cleanup_candidates TO upload_cleanup;
-- Lock/recheck after enumeration, including activity without a revision bump.
-- Expiration commits before IO. A crash leaves an uncleaned, retryable terminal row.
GRANT CREATE ON SCHEMA uploads TO upload_cleanup;
SET LOCAL ROLE upload_cleanup;
CREATE OR REPLACE FUNCTION uploads.cleanup_step(sid uuid,rev bigint,stamp timestamptz,expected text,finish boolean)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE current_state text; result bigint;
BEGIN
 SELECT state INTO current_state FROM uploads.sessions WHERE id=sid AND revision=rev
  AND changed=stamp AND object_key IS NOT DISTINCT FROM expected AND NOT cleaned FOR UPDATE SKIP LOCKED;
 IF NOT FOUND OR NOT EXISTS(SELECT FROM uploads.cleanup_candidates WHERE id=sid) THEN RETURN NULL; END IF;
 IF current_state IN ('waiting','staged','parts','merging','receiving') THEN
  IF finish THEN RETURN NULL; END IF;
  UPDATE uploads.sessions SET state='expired',revision=revision+1 WHERE id=sid RETURNING revision INTO result;
  RETURN result;
 END IF;
 IF finish THEN
  UPDATE uploads.sessions SET cleaned=true WHERE id=sid AND NOT cleaned RETURNING revision INTO result;
  RETURN result;
 END IF;
 RETURN rev;
END $$;
REVOKE ALL ON FUNCTION uploads.cleanup_step(uuid,bigint,timestamptz,text,boolean) FROM PUBLIC;
RESET ROLE;
REVOKE CREATE ON SCHEMA uploads FROM upload_cleanup;
