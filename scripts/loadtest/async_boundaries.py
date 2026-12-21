"""Inject individual registration failures after each business write in the lab.

The sequence is non-transactional evidence that the intended trigger fired
twice (one failure in each lane), even though both transactions rolled back.
"""

from uuid import UUID

from async_drill import Op, expect, gate, once
from async_transactions import IMPORT, SHARED
from lab import PROJECT, sql
from measure import counts
from probe import save, token


def rollback_pair(client, table, subject, action="INSERT"):
    ops = [Op(client, kind) for kind in ("single", "batch")]
    libs = ",".join(f"'{UUID(op.lib)}'" for op in ops)
    ids = ",".join(f"'{op.sid}'" for op in ops)
    condition = {
        "library": f"NEW.knowledge_base_id IN ({libs})",
        "task": f"NEW.version_id IN (SELECT id FROM public.contract_versions WHERE knowledge_base_id IN ({libs}))",
        "event": f"NEW.{'subject_id' if SHARED else 'task_id'} IN (SELECT t.id FROM public.contract_tasks t JOIN public.contract_versions v ON t.version_id=v.id WHERE v.knowledge_base_id IN ({libs}))",
        "receipt": f"NEW.id IN ({ids}) AND NEW.state='accepted'",
    }[subject]
    drop = f"DROP TRIGGER IF EXISTS lab_boundary ON {table}"
    evidence = []
    gate(single_consume=False, batch_consume=False)
    try:
        for op in ops:
            op.action()
        expect(f"""SELECT count(*)=2 FROM uploads.dispatches d JOIN {IMPORT} o ON o.event_id=d.event_id
               WHERE d.session_id IN ({ids}) AND o.published_at IS NOT NULL""")
        sql(f"""BEGIN;
            CREATE SEQUENCE IF NOT EXISTS uploads.lab_boundary_hits;
            ALTER SEQUENCE uploads.lab_boundary_hits RESTART WITH 1;
            CREATE OR REPLACE FUNCTION uploads.lab_after_write() RETURNS trigger
            LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
            BEGIN
              IF session_user='upload_worker' AND ({condition}) THEN
                PERFORM nextval('uploads.lab_boundary_hits');
                RAISE SQLSTATE '58000';
              END IF;
              RETURN NEW;
            END $$;
            {drop};
            CREATE TRIGGER lab_boundary AFTER {action} ON {table}
            FOR EACH ROW EXECUTE FUNCTION uploads.lab_after_write();
            COMMIT""")
        gate(
            single_publish=False,
            batch_publish=False,
            single_consume=True,
            batch_consume=True,
        )
        for op in ops:
            state = op.until("retry")
            assert (
                state["attempts"] == 1
                and not state["receipt"]
                and not state["formal_version"]
            ), state
            proof = sql(
                f"SELECT formal_version FROM uploads.candidates WHERE session_id='{op.sid}' AND verified IS NOT NULL"
            )
            assert proof and state["candidate"]
            c = counts(op.lib)
            assert c["contracts"] == c["created"] == int(op.kind == "single")
            assert (
                c["versions"]
                == c["events"]
                == c["tasks"]
                == c["audits"]
                == c["receipts"]
                == 0
            )
            assert (
                sql(f"""SELECT NOT EXISTS (SELECT 1 FROM contracts WHERE knowledge_base_id='{op.lib}' AND
                          (latest_version_no<>0 OR current_version_id IS NOT NULL OR current_version_no<>0))""")
                == "t"
            )
            evidence.append({"failed": state, "before": c, "proof": proof})
        assert (
            sql("SELECT last_value=2 AND is_called FROM uploads.lab_boundary_hits")
            == "t"
        )
    finally:
        sql(drop)
        gate(
            single_publish=True,
            batch_publish=True,
            single_consume=True,
            batch_consume=True,
        )
    for op, row in zip(ops, evidence, strict=True):
        row["recovered"] = op.done()
        row["after"] = once(op)
        assert row["failed"]["candidate"] == row["recovered"]["candidate"]
        assert row["proof"] == row["recovered"]["formal_version"]
    save("boundary-" + table.split(".")[1], evidence)


if __name__ == "__main__":
    assert PROJECT == "dp-async-f6b8572"
    s = token("writer")
    for args in [
        ("public.contract_versions", "library"),
        ("public.contract_tasks", "task"),
        ("public.outbox_events" if SHARED else "public.contract_outbox", "event"),
        ("public.contract_audit", "task"),
        ("uploads.sessions", "receipt", "UPDATE"),
    ]:
        rollback_pair(s, *args)
        print(args[0], "both transactions rolled back and retried", flush=True)
