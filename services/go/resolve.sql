-- Operator-only recovery in a paused window, after draining Go. Use psql
-- -v upload=<session UUID>. No business rows, object references or results
-- are removed. Use only for local attempts, never an old inter-service key.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SELECT set_config('uploads.recover', :'upload', true);
DO $$
DECLARE entry uploads.sessions%ROWTYPE;
BEGIN
 SELECT * INTO STRICT entry FROM uploads.sessions WHERE id=current_setting('uploads.recover')::uuid FOR UPDATE;
 IF uploads.writer_mode(true)<>'paused' THEN RAISE EXCEPTION 'pause writes and drain first'; END IF;
 IF entry.state='accepted' AND entry.receipt IS NOT NULL THEN
   RAISE NOTICE 'already accepted, use the stored result';
   RETURN;
 END IF;
 IF EXISTS(SELECT 1 FROM uploads.dispatches d WHERE d.session_id=entry.id)
 THEN RAISE EXCEPTION 'asynchronous dispatch requires primary reconciliation and worker recovery'; END IF;
 IF entry.state NOT IN ('submitting','unknown') OR entry.fingerprint IS NULL OR entry.receipt IS NOT NULL
    OR entry.accepted_at IS NOT NULL OR entry.cleaned OR entry.changed>now()-interval '2 minutes'
    OR entry.sha IS NULL OR entry.version_id IS NULL OR entry.object_key IS NULL
    OR EXISTS(SELECT 1 FROM uploads.candidates c JOIN public.contract_versions v USING(object_key) WHERE c.session_id=entry.id)
    OR EXISTS(SELECT 1 FROM public.upload_receipts WHERE upload_id=entry.id)
 THEN RAISE EXCEPTION 'not eligible for local recovery, reconcile first'; END IF;
 UPDATE uploads.sessions SET state=CASE WHEN expires<=now() THEN 'expired' ELSE 'staged' END,
   revision=revision+1,changed=now() WHERE id=entry.id AND revision=entry.revision;
END
$$;
COMMIT;
