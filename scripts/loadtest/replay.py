import json

from probe import LAB, call, token

s = token("writer")
rows = json.loads(max(LAB.glob("stage2-*.json")).read_text())
for item in rows:
    for action in ("GET", "POST"):
        response = call(
            s, item["path"] + ("/submit" if action == "POST" else ""), action
        )
        assert response["receipt"]["task_id"] == item["receipt"]["task_id"]
        assert response["receipt"]["state"] == "ready"
    if item["receipt"]["number"] < 3:
        result = call(
            s,
            "contracts/full-text",
            "POST",
            json={
                "question": "付款",
                "contract_ids": [item["receipt"]["contract_id"]],
                "version_id": item["receipt"]["version_id"],
            },
        )
        assert result["count"] > 0
        assert result["rows"][0]["version_id"] == item["receipt"]["version_id"]
print("restored 3 receipts, 2 historical citations")
