"""Exercise recovery-drill SQL against both sources without starting another stack."""

import sys

from async_checks import idle
from lab import ROOT, sql
from probe import save


class Capture:
    """Use the drill's real queries with the lab's transaction-bound psql."""

    def __init__(self):
        self.actions = []

    def sql(self, statement):
        if statement.startswith("SELECT"):
            return sql(statement)
        self.actions.append(statement)


# All rows and both selector changes are rolled back before a relay can
# observe them. Neither primary upload records nor a real file are needed.
FIXTURES = """
BEGIN;
SET LOCAL lock_timeout = '2s';
DO $$
DECLARE
  kb uuid; owner_id uuid; rec uuid; ver uuid; task uuid; eid uuid;
  name text;
BEGIN
 IF EXISTS (SELECT FROM contracts WHERE number IN ('DRILL-001','LAB-CONTROL'))
    OR EXISTS (SELECT FROM uploads.document_events WHERE published_at IS NULL)
    OR NOT EXISTS (SELECT FROM uploads.event_sources WHERE document_writer='shared' AND import_writer='shared' FOR UPDATE)
 THEN RAISE EXCEPTION 'test requires quiescent lab'; END IF;
 SELECT tenant_id,knowledge_base_id INTO STRICT owner_id,kb FROM contracts LIMIT 1;
 FOREACH name IN ARRAY ARRAY['DRILL-001','LAB-CONTROL'] LOOP
   rec:=gen_random_uuid(); ver:=gen_random_uuid(); task:=gen_random_uuid();
   INSERT INTO contracts(id,tenant_id,knowledge_base_id,number,title,kind,current_version_no,latest_version_no,created_at)
     VALUES(rec,owner_id,kb,name,name,'procurement',0,1,now());
   INSERT INTO contract_versions(id,contract_id,tenant_id,knowledge_base_id,number,filename,file_format,
      object_key,sha256,size_bytes,state,field_evidence,created_at)
     VALUES(ver,rec,owner_id,kb,1,'test.pdf','pdf',ver::text,repeat('a',64),1,'pending','{}',now());
   INSERT INTO contract_tasks(id,version_id,status,stage,attempts,attempt_limit,available_at)
     VALUES(task,ver,'queued','parse',0,3,now());
   UPDATE uploads.event_sources SET document_writer='paused';
   UPDATE uploads.event_sources SET document_writer='legacy';
   PERFORM uploads.enqueue_document(gen_random_uuid(),task,'index',now()+interval '2 hours');
   UPDATE uploads.event_sources SET document_writer='paused';
   UPDATE uploads.event_sources SET document_writer='shared';
   PERFORM uploads.enqueue_document(gen_random_uuid(),task,'index',now()+interval '2 hours');
   IF name='DRILL-001' THEN
      eid:=gen_random_uuid();
      PERFORM uploads.enqueue_document(eid,task,'index',now()+interval '2 hours');
      UPDATE public.outbox_events SET lease_until=now()+interval '15 seconds' WHERE event_id=eid;
      eid:=gen_random_uuid();
      PERFORM uploads.enqueue_document(eid,task,'index',now()+interval '2 hours');
      UPDATE public.outbox_events SET isolated_at=now() WHERE event_id=eid;
   END IF;
 END LOOP;
END $$;
"""


def check():
    idle(True)
    sys.path.insert(0, str(ROOT))
    from scripts.operations.recovery_drill import Drill

    harness = Capture()
    Drill.release(harness)
    pending = Drill.pending_documents(harness)
    assert len(harness.actions) == 1
    observed = sql(
        FIXTURES
        + pending
        + ";"
        + harness.actions[0]
        + """;
        SELECT c.number, o.shared, count(*) FILTER (WHERE o.available_at=now()),
          count(*) FILTER (WHERE o.available_at>now()),
          count(*) FILTER (WHERE o.available_at=now() AND (o.lease_until IS NOT NULL OR o.isolated_at IS NOT NULL))
        FROM uploads.document_events o JOIN contract_tasks t ON o.task_id=t.id
        JOIN contract_versions v ON t.version_id=v.id JOIN contracts c ON c.id=v.contract_id
        WHERE o.published_at IS NULL GROUP BY 1,2 ORDER BY 1,2;
        ROLLBACK;
        """
        + pending
    ).splitlines()
    assert observed == [
        "6",
        "DRILL-001|f|1|0|0",
        "DRILL-001|t|1|2|0",
        "LAB-CONTROL|f|0|1|0",
        "LAB-CONTROL|t|0|1|0",
        "0",
    ], observed
    idle(True)
    save("shared-drill", observed)
    print(
        "Both sources counted. Only two drill events released. All test rows rolled back."
    )


if __name__ == "__main__":
    check()
