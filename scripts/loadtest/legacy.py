"""Read-only reconciliation of the original synthetic two-database experiment."""

import collections
import json
import subprocess
import time
from pathlib import Path

OLD = "dp-upload-9ad212b-postgres-1"
OUTPUT = Path(__file__).resolve().parents[2] / "tmp/upload-lab"


def query(db, statement):
    result = subprocess.run(
        [
            "docker",
            "--context",
            "desktop-linux",
            "exec",
            "-i",
            OLD,
            "psql",
            "-XqAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "contracts",
            "-d",
            db,
        ],
        input=f"BEGIN READ ONLY; SELECT row_to_json(r) FROM ({statement}) r; ROLLBACK;",
        text=True,
        encoding="utf-8",
        stdout=subprocess.PIPE,
        check=True,
    )
    return [json.loads(x) for x in result.stdout.splitlines()]


def check():
    old = query(
        "upload_lab",
        "SELECT id,actor,tenant,state,spec,sha,receipt FROM uploads.sessions",
    )
    archive = query(
        "contracts",
        """
        SELECT r.upload_id, r.tenant_id,r.actor_id,r.fingerprint,r.task_id,r.version_id,r.reused,
        c.knowledge_base_id,c.number AS contract_number,v.number,c.id AS contract_id,
        v.size_bytes,v.sha256,v.state,t.status AS task,c.current_version_id=v.id AS current
        FROM public.upload_receipts r JOIN public.contract_versions v
          ON r.version_id=v.id AND r.tenant_id=v.tenant_id
        JOIN public.contracts c ON v.contract_id=c.id AND v.tenant_id=c.tenant_id AND c.knowledge_base_id=v.knowledge_base_id
        JOIN public.contract_tasks t ON r.task_id=t.id AND t.version_id=v.id""",
    )
    rows = {r["upload_id"]: r for r in archive}
    assert (
        len(rows)
        == len(archive)
        == query("contracts", "SELECT count(*) AS n FROM upload_receipts")[0]["n"]
    )
    mapped = []
    for s in old:
        r = rows.pop(s["id"], None)
        if r is None and s["state"] not in ("unknown", "submitting", "accepted"):
            continue
        assert r is not None, "unresolved operation, do not replay"
        target = s["spec"]["target"]
        assert (
            s["tenant"],
            s["actor"],
            target["library_id"],
            s["sha"],
            s["spec"]["size"],
        ) == (
            r["tenant_id"],
            r["actor_id"],
            r["knowledge_base_id"],
            r["sha256"],
            r["size_bytes"],
        )
        if "create" in target:
            assert target["create"]["number"] == r["contract_number"]
        else:
            assert target["contract_id"] == r["contract_id"]
        result = {
            k: r[k]
            for k in ("contract_id", "version_id", "task_id", "number", "reused")
        }
        if s["receipt"]:
            assert all(s["receipt"][k] == v for k, v in result.items())
        mapped.append(
            {
                "id": s["id"],
                "previous": s["state"],
                "legacy_fingerprint": r["fingerprint"],
                "receipt": result,
            }
        )
    assert not rows, "unmatched historical receipts"
    path = OUTPUT / f"legacy-check-{time.time_ns()}.json"
    path.write_text(json.dumps(mapped, indent=2), encoding="utf8")
    print(path.name, collections.Counter(r["previous"] for r in mapped))


if __name__ == "__main__":
    check()
