"""Count isolated database deltas and sample the existing containers from the host."""

import json
import subprocess
import time
from threading import Event, Thread
from uuid import UUID

from lab import PROJECT, query

DOCKER = ["docker", "--context", "desktop-linux"]
CONTAINERS = [
    "uploads",
    "api",
    "document-worker",
    "upload-relay",
    "upload-worker",
    "contract-originals",
    "contract-milvus",
    "contract-model-fixture",
    "postgres",
    "rabbitmq",
    "frontend",
    "redis",
    "contract-cache",
]


def counts(lib):
    return query(f"""WITH docs AS (SELECT * FROM contract_versions WHERE knowledge_base_id='{UUID(lib)}'),
    tasks AS (SELECT t.* FROM contract_tasks t JOIN docs d ON t.version_id=d.id)
    SELECT (SELECT count(*) FROM contracts WHERE knowledge_base_id='{UUID(lib)}') AS contracts,
    (SELECT count(*) FROM docs) AS versions,(SELECT count(*) FROM tasks) AS tasks,
    (SELECT count(*) FROM uploads.document_events o JOIN tasks t ON t.id=o.task_id) AS events,
    (SELECT count(DISTINCT task_id) FROM uploads.document_events o JOIN tasks t ON t.id=o.task_id) AS initial,
    (SELECT count(*) FROM docs WHERE state='ready') AS ready,
    (SELECT count(*) FROM uploads.sessions WHERE spec->'target'->>'library_id'='{UUID(lib)}' AND state='accepted') AS receipts,
    (SELECT count(*) FROM uploads.sessions WHERE spec->'target'->>'library_id'='{UUID(lib)}' AND state='accepted' AND (receipt->>'reused')::boolean) AS reused,
    (SELECT count(*) FROM upload_receipts r JOIN docs d ON d.id=r.version_id) AS old_receipts,
    (SELECT count(*) FROM contract_audit a JOIN docs d ON d.id=a.version_id WHERE action='contract.version_uploaded') AS audits,
    (SELECT count(*) FROM contracts c JOIN contract_audit a ON a.contract_id=c.id WHERE c.knowledge_base_id='{UUID(lib)}' AND action='contract.created') AS created
    """)[0]


def snapshot(folder, label):
    from batch import read, write

    lib = read(folder, "request")["payload"]["library_id"]
    result = counts(lib)
    write(folder, "count-" + label, result)
    if label == "initial":
        assert result == {
            "contracts": 37,
            "versions": 37,
            "tasks": 37,
            "events": 37,
            "initial": 37,
            "ready": 37,
            "receipts": 37,
            "reused": 0,
            "old_receipts": 0,
            "audits": 37,
            "created": 37,
        }, result
    else:
        start = read(folder, "count-initial")
        delta = {k: v - start[k] for k, v in result.items()}
        expected = {
            "contracts": 60,
            "created": 60,
            "versions": 90,
            "tasks": 90,
            "events": 90,
            "initial": 90,
            "ready": 85,
            "receipts": 95,
            "reused": 5,
            "old_receipts": 0,
            "audits": 90,
        }
        if label != "before":
            expected.update(ready=90, events=95)
        assert delta == expected, delta
        print("delta", label, delta, flush=True)


def sample():
    db = query("""SELECT
      (SELECT count(*) FROM pg_stat_activity WHERE usename IN ('upload_front','upload_worker','upload_relay')) AS connections,
      (SELECT count(*) FROM pg_stat_activity WHERE wait_event_type='Lock') AS blocked,
      (SELECT max(extract(epoch FROM clock_timestamp()-query_start)) FROM pg_stat_activity WHERE wait_event_type='Lock') AS lock_age,
      (SELECT count(*) FROM uploads.document_events WHERE published_at IS NULL AND isolated_at IS NULL) AS backlog,
      (SELECT max(extract(epoch FROM clock_timestamp()-available_at)) FROM uploads.document_events WHERE published_at IS NULL AND isolated_at IS NULL) AS outbox_age,
      (SELECT count(*) FROM contract_tasks WHERE status='queued') AS queued,
      (SELECT count(*) FROM uploads.sessions WHERE state IN ('unknown','submitting')) AS unsettled,
      xact_commit,xact_rollback,deadlocks FROM pg_stat_database WHERE datname=current_database()""")[
        0
    ]
    stats = subprocess.run(
        [
            *DOCKER,
            "stats",
            "--no-stream",
            "--format",
            "{{json .}}",
            *[f"{PROJECT}-{s}-1" for s in CONTAINERS],
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    return {
        "time": time.time(),
        "db": db,
        "stats": [json.loads(line) for line in stats.stdout.splitlines()],
    }


class Monitor:
    def __init__(self, folder, label="transfer"):
        self.label = label
        self.stop = Event()
        self.folder = folder
        self.thread = Thread(target=self.collect, daemon=True)

    def collect(self):
        with (self.folder / (self.label + "-system.jsonl")).open("a") as f:
            while not self.stop.is_set():
                try:
                    row = sample()
                except (subprocess.SubprocessError, ValueError) as exc:
                    row = {"time": time.time(), "error": type(exc).__name__}
                print(json.dumps(row), file=f, flush=True)
                self.stop.wait(2)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join()
