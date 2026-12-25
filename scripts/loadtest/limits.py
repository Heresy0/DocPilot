"""Verify the receive limits with synthetic data and the loopback gateway."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import requests
from lab import query, sql
from probe import WEB, call, create, document, key, save, spec, token


def run():
    s = token("writer")
    lib = call(s, "contract-libraries")[0]["id"]
    cid = create(s, lib)
    baseline = sql("SELECT count(*) FROM uploads.sessions WHERE state='accepted'")
    receipts = sql("SELECT count(*) FROM upload_receipts")
    data = document("mismatch")
    target = spec(lib, cid, data)
    target["sha256"] = "0" * 64
    row = call(s, "uploads", "POST", json=target, headers=key())
    path = "uploads/" + row["id"]
    call(s, path + "/content", "PUT", data=data, status=(422,))
    denied = call(s, path)
    assert denied["state"] == "rejected" and not denied.get("receipt")
    call(s, path + "/content", "PUT", data=data, status=(409,))
    call(
        s,
        "contracts/" + cid + "/versions",
        "POST",
        files={"file": ("a.pdf", data)},
        status=(409,),
    )

    def get(_):
        with requests.Session() as client:
            client.trust_env = False
            r = client.get(WEB + "/api/" + path, timeout=10)
            if r.status_code == 429:
                assert r.headers["Retry-After"] == "2"
            return r.status_code

    with ThreadPoolExecutor(12) as pool:
        results = Counter(pool.map(get, range(130)))
    assert set(results) == {401, 429}, results
    db = query("""SELECT current_database() db,(select count(*) from contract_versions) versions,
     (select count(*) from contract_tasks) tasks,(select count(*) from uploads.document_events) outbox,
     (select count(*) from upload_receipts) legacy_receipts,
     (select count(*) from uploads.sessions where state='accepted') accepted""")
    assert db[0]["accepted"] == int(baseline) and db[0]["legacy_receipts"] == int(
        receipts
    )
    save("limits", {"blocked": results, "db": db})
    print(results, db)


if __name__ == "__main__":
    run()
