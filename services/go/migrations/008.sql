-- 5B. Apply as the non-login migration owner using shared.sql.
-- Each stream switches independently. New binaries must read both sources
-- while writers still use the old tables, and throughout any rollback.
CREATE TABLE IF NOT EXISTS uploads.event_sources (
 singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
 import_writer text NOT NULL DEFAULT 'legacy' CHECK (import_writer IN ('legacy','paused','shared')),
 document_writer text NOT NULL DEFAULT 'legacy' CHECK (document_writer IN ('legacy','paused','shared'))
);
INSERT INTO uploads.event_sources(singleton) VALUES (true) ON CONFLICT DO NOTHING;

-- The payload is typed. There is deliberately no unconstrained JSON, routing
-- key, credential or file reference. Import metadata belongs to the immutable
-- generation, whereas document routing follows the task's current stage.
CREATE TABLE IF NOT EXISTS public.outbox_events (
 event_id uuid PRIMARY KEY CHECK(event_id <> '00000000-0000-0000-0000-000000000000'),
 event_type text NOT NULL CHECK(event_type ~ '^[a-z][a-z0-9_]{0,31}$'),
 schema_version integer NOT NULL DEFAULT 1 CHECK(schema_version>0),
 tenant uuid NOT NULL,
 subject_type text NOT NULL CHECK(subject_type IN ('upload','task')),
 subject_id uuid NOT NULL CHECK(subject_id <> '00000000-0000-0000-0000-000000000000'),
 generation bigint, batch uuid, item_revision integer, dead boolean, document_kind text,
 created_at timestamptz NOT NULL DEFAULT now(), available_at timestamptz NOT NULL,
 attempts integer NOT NULL DEFAULT 0 CHECK(attempts>=0),
 claim bigint NOT NULL DEFAULT 0 CHECK(claim>=0), lease_until timestamptz,
 published_at timestamptz, isolated_at timestamptz,
 last_error text NOT NULL DEFAULT '' CHECK(last_error IN ('','invalid_event','returned','nack','unconfirmed')),
 CHECK(published_at IS NULL OR (lease_until IS NULL AND isolated_at IS NULL)),
 CHECK(isolated_at IS NULL OR lease_until IS NULL),
 CHECK(CASE
   WHEN event_type IN ('single','batch') THEN
    subject_type='upload' AND document_kind IS NULL AND dead IS NOT NULL AND generation IS NOT NULL AND generation>0
    AND ((event_type='single' AND batch IS NULL AND item_revision IS NULL) OR
         (event_type='batch' AND batch IS NOT NULL AND item_revision IS NOT NULL AND item_revision>0))
   WHEN event_type='document' THEN
    subject_type='task' AND document_kind IS NOT NULL AND document_kind IN ('index','failed')
    AND generation IS NULL AND batch IS NULL AND item_revision IS NULL AND dead IS NULL
   ELSE generation IS NULL AND batch IS NULL AND item_revision IS NULL AND dead IS NULL AND document_kind IS NULL
 END)
);
CREATE UNIQUE INDEX IF NOT EXISTS outbox_dispatch_generation ON public.outbox_events(subject_id,generation)
 WHERE event_type IN ('single','batch');
CREATE INDEX IF NOT EXISTS outbox_due ON public.outbox_events(event_type,available_at,event_id)
 WHERE published_at IS NULL AND isolated_at IS NULL;
-- When the document backlog is full the relay only needs to find dead
-- letters. Keep that probe independent of the ordinary batch backlog.
CREATE INDEX IF NOT EXISTS outbox_dead_due ON public.outbox_events(event_type,available_at)
 WHERE dead AND published_at IS NULL AND isolated_at IS NULL;
CREATE INDEX IF NOT EXISTS import_dead_due ON uploads.outbox(kind,available_at)
 WHERE dead AND published_at IS NULL AND isolated_at IS NULL;
CREATE INDEX IF NOT EXISTS outbox_task_pending ON public.outbox_events(subject_id)
 WHERE event_type='document' AND published_at IS NULL;
CREATE INDEX IF NOT EXISTS outbox_unsupported ON public.outbox_events(event_id)
 WHERE published_at IS NULL AND isolated_at IS NULL AND (schema_version<>1 OR event_type NOT IN ('single','batch','document'));

-- Both views preserve historical IDs and deadlines. SKIP LOCKED/lease CAS
-- occurs against physical tables, never against a UNION view.
CREATE OR REPLACE VIEW uploads.import_events AS
 SELECT event_id,session_id,kind,tenant,generation,batch,item_revision,dead,schema_version,
        created_at,available_at,published_at,attempts,claim,lease_until,isolated_at,last_error,false AS shared
 FROM uploads.outbox
 UNION ALL
 SELECT event_id,subject_id,event_type,tenant,generation,batch,item_revision,dead,schema_version,
        created_at,available_at,published_at,attempts,claim,lease_until,isolated_at,last_error,true
 FROM public.outbox_events WHERE event_type IN ('single','batch');

CREATE OR REPLACE VIEW uploads.document_events AS
 SELECT id,task_id,kind::text,available_at,published_at,false AS shared,1 AS schema_version,
        NULL::timestamptz AS isolated_at,NULL::timestamptz AS lease_until
 FROM public.contract_outbox
 UNION ALL
 SELECT event_id,subject_id,document_kind,available_at,published_at,true,schema_version,isolated_at,lease_until
 FROM public.outbox_events WHERE event_type='document';

-- Expose aggregate counts to the metrics reader, never import payloads.
CREATE OR REPLACE VIEW uploads.event_backlog AS
 WITH pending AS (
  SELECT 'uploads.outbox' AS origin,kind,available_at,lease_until,isolated_at
    FROM uploads.outbox WHERE published_at IS NULL
  UNION ALL
  SELECT 'contract_outbox','document',available_at,NULL,NULL FROM public.contract_outbox WHERE published_at IS NULL
  UNION ALL
  SELECT 'outbox_events',CASE WHEN event_type IN ('single','batch','document') THEN event_type ELSE 'unsupported' END,
         available_at,lease_until,isolated_at FROM public.outbox_events WHERE published_at IS NULL
 )
 SELECT origin,kind,CASE WHEN isolated_at IS NOT NULL THEN 'isolated'
    WHEN available_at>now() THEN 'delayed'
    WHEN lease_until>now() THEN 'leased'
    WHEN lease_until IS NOT NULL THEN 'expired'
    ELSE 'due' END AS state,count(*) AS total,
    greatest(0,extract(epoch FROM now()-min(available_at)))::double precision AS oldest_seconds
 FROM pending GROUP BY 1,2,3;

-- Typed write entry points. Lock the selector inside the business
-- transaction so a switch waits even for a writer between statements.
CREATE OR REPLACE FUNCTION uploads.enqueue_import(p_event uuid,p_session uuid,p_generation bigint)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE destination text; d uploads.dispatches%ROWTYPE;
BEGIN
 SELECT import_writer INTO STRICT destination FROM uploads.event_sources WHERE singleton FOR SHARE;
 SELECT * INTO STRICT d FROM uploads.dispatches
 WHERE session_id=p_session AND event_id=p_event AND generation=p_generation
 AND state IN ('queued','retry','dead') AND xmin=pg_current_xact_id()::xid FOR SHARE;
 IF destination='shared' THEN
   INSERT INTO public.outbox_events(event_id,event_type,tenant,subject_type,subject_id,
           generation,batch,item_revision,dead,available_at)
   VALUES(d.event_id,d.kind,d.tenant,'upload',d.session_id,d.generation,d.batch,d.item_revision,d.state='dead',d.next_at);
 ELSIF destination='legacy' THEN
   INSERT INTO uploads.outbox(event_id,session_id,kind,tenant,generation,batch,item_revision,available_at,dead)
   VALUES(d.event_id,d.session_id,d.kind,d.tenant,d.generation,d.batch,d.item_revision,d.next_at,d.state='dead');
 ELSE RAISE EXCEPTION 'import writes paused' USING ERRCODE='55000';
 END IF;
END $$;

CREATE OR REPLACE FUNCTION uploads.enqueue_document(p_event uuid,p_task uuid,p_kind text,p_due timestamptz)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE destination text; owner_id uuid;
BEGIN
 SELECT document_writer INTO STRICT destination FROM uploads.event_sources WHERE singleton FOR SHARE;
 SELECT v.tenant_id INTO STRICT owner_id FROM public.contract_tasks t
 JOIN public.contract_versions v ON v.id=t.version_id WHERE t.id=p_task
 AND ((p_kind='index' AND t.status='queued') OR (p_kind='failed' AND t.status='failed'));
 IF destination='shared' THEN
   INSERT INTO public.outbox_events(event_id,event_type,tenant,subject_type,subject_id,document_kind,available_at)
   VALUES(p_event,'document',owner_id,'task',p_task,p_kind,p_due);
 ELSIF destination='legacy' THEN
   INSERT INTO public.contract_outbox(id,task_id,kind,available_at) VALUES(p_event,p_task,p_kind,p_due);
 ELSE RAISE EXCEPTION 'document writes paused' USING ERRCODE='55000';
 END IF;
END $$;

-- The Go registrar can only request the initial parse event for a task
-- created in the calling transaction. It cannot requeue arbitrary tasks.
CREATE OR REPLACE FUNCTION uploads.enqueue_initial(p_event uuid,p_task uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF NOT EXISTS (SELECT 1 FROM public.contract_tasks t WHERE t.id=p_task AND t.stage='parse'
     AND t.status='queued' AND t.xmin=pg_current_xact_id()::xid)
    -- A fresh task cannot have a committed event. Checking only pending
    -- events makes this guard use the partial indexes, not the whole history.
    OR EXISTS (SELECT 1 FROM uploads.document_events o WHERE o.task_id=p_task AND o.published_at IS NULL)
 THEN RAISE EXCEPTION 'initial event requires a new task' USING ERRCODE='42501';
 END IF;
 PERFORM uploads.enqueue_document(p_event,p_task,'index',now());
END $$;
REVOKE ALL ON FUNCTION uploads.enqueue_import(uuid,uuid,bigint),uploads.enqueue_document(uuid,uuid,text,timestamptz),
 uploads.enqueue_initial(uuid,uuid) FROM PUBLIC;

-- Protect stale binaries during a rolling upgrade. A transaction targeting
-- the wrong table is rejected, never redirected and never dual-written.
CREATE OR REPLACE FUNCTION uploads.check_event_destination()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE selectors uploads.event_sources%ROWTYPE; dest text; eid uuid; sid uuid; gen bigint;
BEGIN
 SELECT * INTO STRICT selectors FROM uploads.event_sources WHERE singleton FOR SHARE;
 IF TG_TABLE_NAME='contract_outbox' THEN
   dest:=selectors.document_writer; eid:=NEW.id;
 ELSIF TG_TABLE_NAME='outbox' THEN
   dest:=selectors.import_writer; eid:=NEW.event_id; sid:=NEW.session_id; gen:=NEW.generation;
 ELSE
   dest:=CASE WHEN NEW.event_type='document' THEN selectors.document_writer ELSE selectors.import_writer END;
   eid:=NEW.event_id;
   IF NEW.event_type IN ('single','batch') THEN sid:=NEW.subject_id; gen:=NEW.generation; END IF;
 END IF;
 IF dest IS DISTINCT FROM (CASE WHEN TG_TABLE_NAME='outbox_events' THEN 'shared' ELSE 'legacy' END)
 THEN RAISE EXCEPTION 'event destination fenced' USING ERRCODE='55000'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended(eid::text,40218));
 IF (TG_TABLE_NAME<>'outbox' AND EXISTS (SELECT 1 FROM uploads.outbox WHERE event_id=eid))
  OR (TG_TABLE_NAME<>'contract_outbox' AND EXISTS (SELECT 1 FROM public.contract_outbox WHERE id=eid))
  OR (TG_TABLE_NAME<>'outbox_events' AND EXISTS (SELECT 1 FROM public.outbox_events WHERE event_id=eid))
  OR (sid IS NOT NULL AND TG_TABLE_NAME='outbox_events' AND EXISTS (
       SELECT 1 FROM uploads.outbox WHERE session_id=sid AND generation=gen))
  OR (sid IS NOT NULL AND TG_TABLE_NAME='outbox' AND EXISTS (
       SELECT 1 FROM public.outbox_events WHERE subject_id=sid AND generation=gen AND event_type IN ('single','batch')))
 THEN RAISE EXCEPTION 'event already recorded' USING ERRCODE='23505'; END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION uploads.check_event_destination() FROM PUBLIC;
CREATE OR REPLACE TRIGGER event_destination BEFORE INSERT ON public.contract_outbox
 FOR EACH ROW EXECUTE FUNCTION uploads.check_event_destination();
CREATE OR REPLACE TRIGGER event_destination BEFORE INSERT ON uploads.outbox
 FOR EACH ROW EXECUTE FUNCTION uploads.check_event_destination();
CREATE OR REPLACE TRIGGER event_destination BEFORE INSERT ON public.outbox_events
 FOR EACH ROW EXECUTE FUNCTION uploads.check_event_destination();

-- The operator changes one selector per transaction. The explicit paused
-- step is a checkpoint for counting pending, delayed and unresolved events.
CREATE OR REPLACE FUNCTION uploads.check_source_switch()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF NEW.import_writer<>OLD.import_writer AND NEW.document_writer<>OLD.document_writer
 THEN RAISE EXCEPTION 'change one source at a time'; END IF;
 IF (NEW.import_writer<>OLD.import_writer AND 'paused' NOT IN (NEW.import_writer,OLD.import_writer))
 OR (NEW.document_writer<>OLD.document_writer AND 'paused' NOT IN (NEW.document_writer,OLD.document_writer))
 THEN RAISE EXCEPTION 'pause this source first'; END IF;
 IF NEW.document_writer='shared' AND OLD.document_writer<>'shared'
 AND (SELECT document_owner FROM uploads.flow WHERE singleton FOR SHARE) IS DISTINCT FROM 'go'
 THEN RAISE EXCEPTION 'Go must own document delivery first'; END IF;
 IF (NEW.import_writer='shared' OR NEW.document_writer='shared')
 AND (SELECT mode FROM uploads.writer WHERE singleton FOR SHARE) IS DISTINCT FROM 'async'
 THEN RAISE EXCEPTION 'async registration required'; END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION uploads.check_source_switch() FROM PUBLIC;
CREATE OR REPLACE TRIGGER require_pause BEFORE UPDATE ON uploads.event_sources
 FOR EACH ROW EXECUTE FUNCTION uploads.check_source_switch();

CREATE OR REPLACE FUNCTION uploads.check_python_relay()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF NEW.document_owner='python' AND
 ((SELECT document_writer FROM uploads.event_sources WHERE singleton FOR SHARE) IS DISTINCT FROM 'legacy'
  OR EXISTS (SELECT 1 FROM public.outbox_events WHERE event_type='document'
             AND (published_at IS NULL OR lease_until IS NOT NULL)))
 THEN RAISE EXCEPTION 'drain shared document events first'; END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION uploads.check_python_relay() FROM PUBLIC;
CREATE OR REPLACE TRIGGER legacy_relay_fence BEFORE UPDATE OF document_owner ON uploads.flow
 FOR EACH ROW EXECUTE FUNCTION uploads.check_python_relay();

CREATE OR REPLACE FUNCTION uploads.check_sync_writer()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF NEW.mode IN ('go','legacy') AND NOT EXISTS(
 SELECT 1 FROM uploads.event_sources WHERE singleton AND import_writer='legacy' AND document_writer='legacy' FOR SHARE)
 THEN RAISE EXCEPTION 'restore both legacy event destinations first'; END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION uploads.check_sync_writer() FROM PUBLIC;
CREATE OR REPLACE TRIGGER sync_event_fence BEFORE UPDATE OF mode ON uploads.writer
 FOR EACH ROW EXECUTE FUNCTION uploads.check_sync_writer();
