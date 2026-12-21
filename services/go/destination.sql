-- psql -v source=import|document -v target=legacy|paused|shared
-- Serialize with registration/relay handoff in the same lock order.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SELECT mode FROM uploads.writer FOR SHARE;
SELECT document_owner FROM uploads.flow FOR SHARE;
SELECT * FROM uploads.event_sources WHERE singleton FOR UPDATE;
SELECT set_config('uploads.source', :'source',true);
SELECT set_config('uploads.destination', :'target',true);
DO $$
DECLARE source text:=current_setting('uploads.source'); dest text:=current_setting('uploads.destination');
BEGIN
 IF source='import' THEN UPDATE uploads.event_sources SET import_writer=dest WHERE singleton;
 ELSIF source='document' THEN UPDATE uploads.event_sources SET document_writer=dest WHERE singleton;
 ELSE RAISE EXCEPTION 'invalid source'; END IF;
 IF NOT FOUND THEN RAISE EXCEPTION 'missing event switch'; END IF;
END $$;
SELECT * FROM uploads.event_sources;
COMMIT;
SELECT origin,kind,count(*) AS total,count(*) FILTER (WHERE published_at IS NULL) AS unsent,
 count(*) FILTER (WHERE published_at IS NULL AND available_at>now()) AS future,
 count(lease_until) AS leases,count(isolated_at) AS isolated
FROM (
 SELECT 'uploads.outbox' AS origin, kind,published_at,available_at,lease_until,isolated_at FROM uploads.outbox
 UNION ALL SELECT 'contract_outbox','document',published_at,available_at,NULL,NULL FROM public.contract_outbox
 UNION ALL SELECT 'outbox_events',event_type,published_at,available_at,lease_until,isolated_at FROM public.outbox_events
) inventory GROUP BY origin,kind ORDER BY origin,kind;
