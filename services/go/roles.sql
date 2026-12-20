-- Example least-privilege runtime grants. Provision login roles independently.
-- Apply as the database administrator, after migrations. No ownership grants.
GRANT USAGE ON SCHEMA uploads TO upload_app, upload_cleanup, upload_audit;
GRANT EXECUTE ON FUNCTION uploads.resolve_subject(text,boolean),
    uploads.can_edit(uuid,uuid,uuid,boolean), uploads.editable_libraries(uuid,uuid),
    uploads.writer_mode(boolean) TO upload_app;
GRANT SELECT, INSERT ON uploads.sessions, uploads.candidates, uploads.batches,
    uploads.items, uploads.revisions TO upload_app;
GRANT UPDATE(state,changed,revision,object_key,version_id,sha,receipt,failure,
    fingerprint,candidate,formal_version,accepted_at,transfers) ON uploads.sessions TO upload_app;
REVOKE UPDATE(batch_revision) ON uploads.sessions FROM upload_app;
GRANT UPDATE(attempt,formal_version,verified) ON uploads.candidates TO upload_app;
GRANT SELECT,INSERT ON uploads.parts, uploads.controls TO upload_app;
GRANT UPDATE(multipart,part_bytes,provider_id,merged_version) ON uploads.sessions TO upload_app;
GRANT UPDATE(status,confirmed) ON uploads.batches TO upload_app;
GRANT UPDATE(spec,revision,session_id) ON uploads.items TO upload_app;

GRANT SELECT(id,tenant_id,knowledge_base_id,number,latest_version_no,current_version_id),
      INSERT(id,tenant_id,knowledge_base_id,number,title,kind,current_version_no,latest_version_no,created_at),
      UPDATE(latest_version_no) ON public.contracts TO upload_app;
GRANT SELECT(id,tenant_id,knowledge_base_id,contract_id,number,file_format,sha256,size_bytes,state,party_a,party_b,
             amount,currency,signed_on,expires_on,object_key),
      INSERT(id,contract_id,tenant_id,knowledge_base_id,number,filename,file_format,object_key,sha256,
             size_bytes,state,party_a,party_b,amount,currency,signed_on,expires_on,field_evidence,created_at)
      ON public.contract_versions TO upload_app;
GRANT SELECT(id,version_id,status), INSERT(id,version_id,status,stage,attempts,attempt_limit,available_at)
      ON public.contract_tasks TO upload_app;
GRANT INSERT(id,task_id,kind,available_at) ON public.contract_outbox TO upload_app;
GRANT INSERT(id,tenant_id,actor_id,contract_id,version_id,action,created_at) ON public.contract_audit TO upload_app;

GRANT SELECT(id,tenant,state,changed,revision,cleaned,expires,object_key),
      UPDATE(state,revision,cleaned) ON uploads.sessions TO upload_cleanup;
GRANT SELECT(id,tenant,candidate,receipt,formal_version,state,changed,sha,bytes) ON uploads.sessions TO upload_audit;
GRANT SELECT ON uploads.candidates TO upload_audit;
GRANT SELECT(id,tenant_id,object_key,file_format,size_bytes,sha256) ON public.contract_versions TO upload_audit;
GRANT SELECT(id,version_id) ON public.contract_tasks TO upload_audit;
