-- psql, in the same primary database as contract_tasks. Apply after 007.
-- Grant upload_document_writer only to the Python service accounts needing it.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SELECT 'CREATE ROLE upload_document_writer NOLOGIN'
 WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='upload_document_writer') \gexec
SELECT NOT has_schema_privilege('upload_migrator','public','CREATE') AS temporary_create,
       NOT has_table_privilege('upload_migrator','public.contract_outbox','TRIGGER') AS temporary_trigger \gset
\if :temporary_create
GRANT CREATE ON SCHEMA public TO upload_migrator;
\endif
\if :temporary_trigger
GRANT TRIGGER ON public.contract_outbox TO upload_migrator;
\endif
GRANT SELECT ON public.contract_tasks TO upload_migrator;
GRANT SELECT(id,tenant_id) ON public.contract_versions TO upload_migrator;
GRANT SELECT, INSERT(id,task_id,kind,available_at) ON public.contract_outbox TO upload_migrator;
SET LOCAL ROLE upload_migrator;
\ir migrations/008.sql
RESET ROLE;
\if :temporary_create
REVOKE CREATE ON SCHEMA public FROM upload_migrator;
\endif
\if :temporary_trigger
REVOKE TRIGGER ON public.contract_outbox FROM upload_migrator;
\endif

GRANT USAGE ON SCHEMA uploads TO upload_document_writer;
GRANT SELECT ON uploads.import_events TO upload_worker,upload_relay;
GRANT SELECT ON uploads.event_backlog TO upload_document_writer;
GRANT SELECT ON uploads.document_events TO upload_document_writer,upload_relay;
GRANT SELECT ON public.outbox_events TO upload_relay;
GRANT SELECT(version_id) ON public.contract_tasks TO upload_relay;
GRANT SELECT(id,tenant_id) ON public.contract_versions TO upload_relay;
GRANT UPDATE(claim,attempts,lease_until,published_at,available_at,last_error,isolated_at)
 ON public.outbox_events TO upload_relay;
GRANT EXECUTE ON FUNCTION uploads.enqueue_import(uuid,uuid,bigint) TO upload_front,upload_worker;
GRANT EXECUTE ON FUNCTION uploads.enqueue_initial(uuid,uuid) TO upload_registrar;
GRANT EXECUTE ON FUNCTION uploads.enqueue_document(uuid,uuid,text,timestamptz) TO upload_document_writer;
\ir migrations/009.sql
COMMIT;
