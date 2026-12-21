"""Close Chrome while both consumers are paused. Sign in with a clean profile."""

import json
import os
import subprocess
import time
from uuid import UUID

from async_drill import expect, gate
from lab import ROOT, fresh_library, query, sql
from probe import save


def main():
    lib = fresh_library()
    number = "CLOSE-" + str(time.time_ns())

    def browser(action):
        result = subprocess.run(
            ["node", "frontend/tests/queued-lab.mjs", action, lib, number],
            cwd=ROOT,
            env={
                **os.environ,
                "CHROME_BIN": os.environ.get(
                    "CHROME_BIN",
                    "C:/Program Files/Google/Chrome/Application/chrome.exe",
                ),
            },
            stdout=subprocess.PIPE,
            encoding="utf8",
            timeout=130,
            check=True,
        )
        return json.loads(result.stdout)

    gate(single_consume=False, batch_consume=False)
    try:
        sent = browser("send")
        ids = ",".join("'" + str(UUID(v)) + "'" for v in sent.values())
        blocked = query(f"""SELECT d.kind,d.state,s.receipt IS NOT NULL AS receipt FROM uploads.dispatches d
             JOIN uploads.sessions s ON s.id=d.session_id WHERE d.session_id IN ({ids})""")
        assert {r["kind"] for r in blocked} == {"single", "batch"}
        assert all(r["state"] == "queued" and not r["receipt"] for r in blocked)
        assert (
            sql(
                f"SELECT count(*) FROM contract_versions WHERE knowledge_base_id='{lib}'"
            )
            == "0"
        )
    finally:
        gate(single_consume=True, batch_consume=True)
    expect(
        f"SELECT count(*)=2 FROM contract_versions WHERE knowledge_base_id='{lib}' AND state='ready'"
    )
    result = browser("read")
    save("browser-close", {"uploads": sent, "blocked": blocked, "after": result})
    print(
        "closed while queued, both receipts and ready status recovered in a fresh browser"
    )


if __name__ == "__main__":
    main()
