-- After 001..007, as the administrator. The registrar group has no LOGIN.
-- No Go API in async mode can write business tables or hold archive credentials.
GRANT USAGE ON SCHEMA uploads TO upload_front, upload_worker, upload_relay;
GRANT EXECUTE ON FUNCTION uploads.flow_gate() TO upload_front,upload_worker,upload_relay;
GRANT SELECT ON uploads.flow TO upload_front,upload_worker,upload_relay;
GRANT EXECUTE ON FUNCTION uploads.writer_mode(boolean) TO upload_front,upload_worker;
GRANT EXECUTE ON FUNCTION uploads.delegated_editor(uuid,uuid,uuid,text) TO upload_worker;
GRANT EXECUTE ON FUNCTION uploads.resolve_subject(text,boolean), uploads.can_edit(uuid,uuid,uuid,boolean),
 uploads.editable_libraries(uuid,uuid) TO upload_front;

GRANT SELECT ON uploads.sessions,uploads.items,uploads.batches,uploads.dispatches,uploads.delegations
 TO upload_front,upload_worker;
GRANT INSERT(id,tenant,actor,request_key,spec,bytes,batch_revision),
 UPDATE(state,changed,revision,object_key,version_id,sha,failure,fingerprint,transfers,multipart,part_bytes,provider_id,merged_version)
 ON uploads.sessions TO upload_front;
GRANT SELECT, INSERT ON uploads.parts,uploads.controls,uploads.items,uploads.revisions,uploads.batches TO upload_front;
GRANT UPDATE(status,confirmed) ON uploads.batches TO upload_front;
GRANT UPDATE(spec,revision,session_id) ON uploads.items TO upload_front;
GRANT INSERT,UPDATE(revoked_at) ON uploads.delegations TO upload_front;
GRANT INSERT,UPDATE ON uploads.dispatches TO upload_front;
GRANT INSERT ON uploads.outbox TO upload_front;
GRANT SELECT(id,tenant_id,knowledge_base_id,number,latest_version_no,current_version_id) ON public.contracts TO upload_front;
GRANT SELECT(id,tenant_id,knowledge_base_id,contract_id,number,file_format,sha256,size_bytes,state,party_a,party_b,
 amount,currency,signed_on,expires_on) ON public.contract_versions TO upload_front;
GRANT SELECT(id,version_id,status) ON public.contract_tasks TO upload_front;

GRANT UPDATE(state,changed,revision,version_id,sha,receipt,failure,fingerprint,candidate,formal_version,accepted_at)
 ON uploads.sessions TO upload_worker;
GRANT SELECT,INSERT,UPDATE(attempt,formal_version,verified) ON uploads.candidates TO upload_worker;
GRANT UPDATE ON uploads.dispatches TO upload_worker;
GRANT SELECT,INSERT ON uploads.outbox TO upload_worker;
GRANT INSERT ON uploads.delivery_log TO upload_worker,upload_relay;

GRANT SELECT,UPDATE(claim,attempts,lease_until,published_at,available_at,last_error,isolated_at) ON uploads.outbox TO upload_relay;
GRANT SELECT ON uploads.dispatches TO upload_relay;
GRANT SELECT,INSERT,UPDATE ON uploads.relay_turn TO upload_relay;
GRANT SELECT,UPDATE(published_at) ON public.contract_outbox TO upload_relay;
GRANT SELECT(id,status,stage) ON public.contract_tasks TO upload_relay;

-- Revoke the old direct column grants. The switch grants this single
-- NOLOGIN group to only the active registrar, after draining its predecessor.
REVOKE INSERT,UPDATE ON public.contracts,public.contract_versions,public.contract_tasks,
 public.contract_audit,public.contract_outbox FROM upload_app,upload_front,upload_worker;
GRANT SELECT(id,tenant_id,knowledge_base_id,number,latest_version_no,current_version_id),
 INSERT(id,tenant_id,knowledge_base_id,number,title,kind,current_version_no,latest_version_no,created_at),
 UPDATE(latest_version_no) ON public.contracts TO upload_registrar;
GRANT SELECT(id,tenant_id,knowledge_base_id,contract_id,number,file_format,sha256,size_bytes,state,party_a,party_b,
 amount,currency,signed_on,expires_on,object_key),
 INSERT(id,contract_id,tenant_id,knowledge_base_id,number,filename,file_format,object_key,sha256,
 size_bytes,state,party_a,party_b,amount,currency,signed_on,expires_on,field_evidence,created_at)
 ON public.contract_versions TO upload_registrar;
GRANT SELECT(id,version_id,status),INSERT(id,version_id,status,stage,attempts,attempt_limit,available_at)
 ON public.contract_tasks TO upload_registrar;
GRANT INSERT(id,task_id,kind,available_at) ON public.contract_outbox TO upload_registrar;
GRANT INSERT(id,tenant_id,actor_id,contract_id,version_id,action,created_at) ON public.contract_audit TO upload_registrar;
DO $$ BEGIN
 IF (SELECT mode FROM uploads.writer)='go' THEN GRANT upload_registrar TO upload_app;
 ELSIF (SELECT mode FROM uploads.writer)='async' THEN GRANT upload_registrar TO upload_worker;
 END IF;
END $$;
