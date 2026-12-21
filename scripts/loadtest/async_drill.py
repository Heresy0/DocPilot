"""Synthetic single/batch operation helpers. All SQL, broker and service
controls are pinned to the new private project, never the default stack.
"""

import json
import subprocess
import time
from uuid import UUID, uuid4

from async_client import accepted, bulk
from batch import confirm, make, manifest
from lab import PROJECT, fresh_library, query, run, sql
from probe import call, create, document, key, spec, wait
from single import stage, verify


def control(service, action):
    assert PROJECT == "dp-async-f6b8572"
    assert service in {
        "upload-relay",
        "upload-worker",
        "uploads-sync",
        "outbox-relay",
        "rabbitmq",
        "document-worker",
        "contract-model-fixture",
        "contract-originals",
        "api",
    }
    assert action in {"stop", "start", "kill"}
    command = ["docker", "--context", "desktop-linux", action]
    if action == "stop":
        if service == "document-worker":
            command.extend(["--signal", "SIGINT", "-t", "28"])
        else:
            command.extend(["-t", "12"])
    subprocess.run([*command, f"{PROJECT}-{service}-1"], check=True, timeout=50)


def expect(q, seconds=35):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if sql(q) == "t":
            return
        time.sleep(0.2)
    raise TimeoutError(q)


def gate(**switches):
    parts = []
    for k, v in switches.items():
        assert k in {
            f"{k}_{action}"
            for k in ("single", "batch")
            for action in ("admit", "consume", "publish")
        }
        assert isinstance(v, bool)
        parts.append(f"{k}={v}")
    sql("UPDATE uploads.flow SET " + ",".join(parts))


def mq(instructions):
    # Only JSON envelopes and depths leave the process. No connection string
    # or credentials appear on the command line or in the results.
    return json.loads(
        run(
            ["exec", "-T", "document-worker", "python", "-c", BROKER],
            stdin=json.dumps(instructions),
            capture=True,
        )
    )


BROKER = """
import json,os,sys,pika
from backend.app.workers.broker import _connect
payload=json.load(sys.stdin)
with _connect(pika,os.environ["CONTRACT_AMQP_URL"]) as c:
    ch=c.channel()
    ch.confirm_delivery()
    result=[]
    for cmd in payload:
        q=cmd["queue"]
        assert q.removesuffix(".dead") in ("contract.import.single","contract.import.batch","contract.documents","contract.index")
        if "body" in cmd:
            ch.basic_publish(exchange="",routing_key=q,mandatory=True,body=json.dumps(cmd["body"]),
             properties=pika.BasicProperties(message_id=cmd["id"],content_type="application/json",delivery_mode=2))
        status=ch.queue_declare(queue=q,passive=True).method
        result.append(dict(queue=q,ready=status.message_count,consumers=status.consumer_count))
    print(json.dumps(result))
"""


def depths():
    items = mq(
        [
            {"queue": q + extra}
            for q in (
                "contract.import.single",
                "contract.import.batch",
                "contract.documents",
            )
            for extra in ("", ".dead")
        ]
    )
    return {row["queue"]: row for row in items}


class Op:
    def __init__(self, s, kind, *, lib=None, cid=None, content=None):
        assert kind in ("single", "batch")
        self.s = s
        self.kind = kind
        self.lib = lib or fresh_library()
        self.data = content or document(uuid4().hex)
        self.cid = cid
        if kind == "single":
            self.cid = cid or create(s, self.lib)
            self.path = self.up = stage(
                s,
                spec(self.lib, self.cid, self.data, no=int(cid is not None)),
                self.data,
            )
            self.batch = None
        else:
            self.path, self.batch = confirm(
                s,
                manifest(self.lib, [make(1, uuid4().hex, self.data, cid or "")]),
                key(),
            )
            self.up = "uploads/" + self.batch["items"][0]["upload_id"]
            call(s, self.up + "/content", "PUT", data=self.data)
        self.sid = str(UUID(self.up[8:]))
        self.authorize()

    def authorize(self):
        if self.batch:
            _, self.payload = bulk(self.s, self.batch)
            self.grant = self.payload["items"][0]["delegation_id"]
        else:
            from async_client import grant

            self.grant = grant(self.s, self.up, call(self.s, self.up)["sha256"])
            self.payload = {"delegation_id": self.grant}
        return self.grant

    def action(self, action="dispatch", status=None):
        data = self.payload.copy()
        if action == "replay":
            data["confirm"] = True
        if action in ("pause", "resume", "cancel"):
            data = None
        return call(
            self.s,
            self.path + "/" + action,
            "POST",
            status or ((202,) if action in ("dispatch", "replay") else (200,)),
            json=data,
        )

    def db(self):
        return query(f"""SELECT d.kind,d.state,d.session_id,d.generation,d.event_id,d.attempts,d.execution,d.reason,d.claimed_at,d.finished_at,d.next_at,d.lease_until,
            u.state AS session,u.receipt IS NOT NULL AS receipt,u.cleaned,u.revision,u.candidate,u.formal_version
            FROM uploads.dispatches d JOIN uploads.sessions u ON u.id=d.session_id WHERE d.session_id='{self.sid}'""")[
            0
        ]

    def envelope(self):
        state = self.db()
        body = {
            "schema_version": 1,
            "session_id": self.sid,
            "event_id": state["event_id"],
            "dispatch_generation": state["generation"],
        }
        if self.batch:
            body.update(
                batch_id=self.batch["id"],
                item_revision=self.batch["items"][0]["revision"],
            )
        return {
            "body": body,
            "id": state["event_id"],
            "queue": "contract.import." + self.kind,
        }

    def until(self, state, seconds=35):
        assert state in (
            "queued",
            "retry",
            "running",
            "accepted",
            "dead",
            "stopped",
            "paused",
        )
        expect(
            f"SELECT state='{state}' FROM uploads.dispatches WHERE session_id='{self.sid}'",
            seconds,
        )
        return self.db()

    def done(self):
        r = accepted(self.s, self.up)
        assert wait(self.s, r["contract_id"], r["version_id"])["state"] == "ready"
        verify(self.s, r, self.data)
        result = self.db()
        assert result["state"] == "accepted" and result["receipt"]
        return result

    def expire(self):
        # Fault injection on just this synthetic grant. A VM wall clock step
        # can leave created_at in the future. Shift the whole test validity
        # interval if necessary, preserving the production duration constraint.
        assert (
            sql(f"""WITH cutoff AS MATERIALIZED (
           SELECT clock_timestamp()-interval '2 seconds' AS ts)
           UPDATE uploads.delegations SET expires_at=ts,
              created_at=least(created_at,ts-interval '1 second')
           FROM cutoff WHERE id='{UUID(self.grant)}'
           RETURNING expires_at>created_at AND expires_at<clock_timestamp()""")
            == "t"
        )

    def delay(self, enable, location="verified", seconds=6):
        assert 0 < seconds < 10 and location in ("verified", "commit", "claimed")
        table = "uploads.candidates" if location != "commit" else "uploads.sessions"
        sql(f"DROP TRIGGER IF EXISTS lab_slow ON {table}")
        if enable:
            clause = {
                "commit": f"UPDATE OF state ON {table} FOR EACH ROW WHEN (NEW.id='{self.sid}' AND NEW.state='accepted')",
                "verified": f"UPDATE OF verified ON {table} FOR EACH ROW WHEN (NEW.session_id='{self.sid}' AND NEW.verified IS NOT NULL)",
                "claimed": f"INSERT ON {table} FOR EACH ROW WHEN (NEW.session_id='{self.sid}')",
            }[location]
            sql(f"""CREATE OR REPLACE FUNCTION uploads.lab_slow() RETURNS trigger LANGUAGE plpgsql AS $$
               BEGIN PERFORM pg_sleep({seconds}); RETURN NEW; END $$;
               CREATE TRIGGER lab_slow BEFORE {clause} EXECUTE FUNCTION uploads.lab_slow()""")

    def sleeping(self):
        expect(
            "SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE usename='upload_worker' AND wait_event='PgSleep')",
            15,
        )


def once(op):
    docs = (
        "uploads.document_events"
        if sql("SELECT to_regclass('public.outbox_events') IS NOT NULL") == "t"
        else "public.contract_outbox"
    )
    counts = query(f"""SELECT d.state,u.receipt->>'version_id' AS version,
    (SELECT count(*) FROM contract_versions v WHERE v.contract_id=(u.receipt->>'contract_id')::uuid) AS versions,
    (SELECT count(*) FROM contract_tasks t WHERE t.version_id=(u.receipt->>'version_id')::uuid) AS tasks,
    (SELECT count(*) FROM {docs} o WHERE o.task_id=(u.receipt->>'task_id')::uuid) AS document_events,
    (SELECT count(*) FROM contract_audit a WHERE a.action='contract.version_uploaded' AND a.version_id=(u.receipt->>'version_id')::uuid) AS audits
    FROM uploads.sessions u JOIN uploads.dispatches d ON d.session_id=u.id WHERE u.id='{op.sid}'""")[
        0
    ]
    assert (
        counts["state"] == "accepted"
        and counts["versions"]
        == counts["tasks"]
        == counts["audits"]
        == counts["document_events"]
        == 1
    ), counts
    return counts
