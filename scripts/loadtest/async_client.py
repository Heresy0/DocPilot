"""Synthetic clients. Only lab.py's isolated endpoints are used."""

import time
from uuid import UUID

from probe import call


def grant(s, path, sha):
    return call(s, path + "/delegation", "POST", json={"confirm": True, "sha256": sha})[
        "delegation_id"
    ]


def dispatch(s, path, authorization, action="dispatch"):
    payload = {"delegation_id": authorization}
    if action == "replay":
        payload["confirm"] = True
    out = call(s, path + "/" + action, "POST", json=payload, status=(202,))
    assert (
        out["upload_id"] == path.split("/")[1] and out["status_url"] == "/api/" + path
    )
    return out


def accepted(s, path, seconds=90):
    end = time.monotonic() + seconds
    delay = 0.05
    while time.monotonic() < end:
        state = call(s, path)
        if state["registration"] == "accepted":
            assert state["state"] == "accepted"
            return state["receipt"]
        assert not state.get("receipt") and state["document"] == "none"
        assert state["state"] in (
            "queued",
            "submitting",
            "retry",
            "unknown",
            "blocked",
            "paused",
        ), (path, state["state"], state.get("failure"))
        time.sleep(delay)
        delay = min(1, delay * 1.6)
    raise TimeoutError(path)


def register(s, path):
    state = call(s, path)
    if state["state"] == "staged":
        dispatch(s, path, grant(s, path, state["sha256"]))
    return accepted(s, path)


def delegation_request(s, batch, rows):
    operations = [
        {
            "upload_id": r["upload_id"],
            "revision": r["revision"],
            "sha256": r["spec"].get("sha256")
            or call(s, "uploads/" + r["upload_id"])["sha256"],
        }
        for r in rows
    ]
    return {"confirm": True, "digest": batch["digest"], "items": operations}


def bulk(s, batch, selected=None):
    path = "imports/" + str(UUID(batch["id"]))
    rows = selected if selected is not None else batch["items"]
    grants = call(
        s, path + "/delegations", "POST", json=delegation_request(s, batch, rows)
    )
    keys = {x["upload_id"]: x["delegation_id"] for x in grants["items"]}
    return path, {
        "digest": batch["digest"],
        "items": [
            {
                "upload_id": r["upload_id"],
                "revision": r["revision"],
                "delegation_id": keys[r["upload_id"]],
            }
            for r in rows
        ],
    }


def enqueue(s, path, payload):
    result = call(s, path + "/dispatch", "POST", json=payload, status=(202,))
    assert len(result["items"]) == len(payload["items"])
    return result


def batch_submit(s, batch, selected=None):
    return enqueue(s, *bulk(s, batch, selected))


def rejected(s, path, code):
    for _ in range(150):
        state = call(s, path)
        if state["state"] == "rejected":
            assert state["failure"] == code and not state.get("receipt"), state
            return
        time.sleep(0.1)
    raise AssertionError((path, state["state"]))
