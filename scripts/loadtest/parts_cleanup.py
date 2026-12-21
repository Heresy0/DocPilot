"""Check one expired handle across the lab-only preview and cleanup."""

import argparse
import json
from uuid import UUID

from lab import LAB, run, sql
from parts_recovery import inspect
from probe import call, save, token
from single import submit


def sample(name, prefix):
    path = (LAB / name).resolve()
    assert path.parent == LAB.resolve() and path.name.startswith(prefix + "-")
    return json.loads(path.read_text("utf8"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("expired")
    parser.add_argument("accepted")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    uid = UUID(sample(args.expired, "resume-expired")["id"])
    p = f"uploads/{uid}"
    accepted = sample(args.accepted, "resume-large")["path"]
    s = token("writer")
    receipt = call(s, accepted)["receipt"]
    assert call(s, p)["transfer"] == "expired"
    assert inspect(p) == [0, 1]
    stats = {}
    for mode in ("preview", "apply") if args.apply else ("preview",):
        args2 = ["run", "--no-deps", "-T", "cleanup"]
        if mode == "apply":
            args2.append("--apply")
        run(args2)
        stats[mode] = inspect(p)
        assert stats[mode] == [0, int(mode == "preview")]
        assert sql(f"SELECT cleaned FROM uploads.sessions WHERE id='{uid}'") == (
            "t" if mode == "apply" else "f"
        )
        after = submit(s, accepted)
        assert (
            after["task_id"] == receipt["task_id"]
            and after["version_id"] == receipt["version_id"]
        )
    save("parts-cleanup", {"expired": str(uid), "counts": stats, "replay": after})


if __name__ == "__main__":
    main()
