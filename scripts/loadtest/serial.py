"""Paired serial baselines after a warm-up. One fresh empty archive per upload."""

import os
import re
import time
from hashlib import sha256
from statistics import median

from batch import write
from cutover import mode
from lab import LAB, run, wait_uploads
from probe import call, create, document, spec, token, wait
from single import stage, submit, verify

NATIVE = "minio-20241218-go-v7.4.1"


def sample(i, large):
    data = document(f"paired-{i}")
    # Keep PDF offsets stable and place padding before startxref.
    if large:
        assert b"startxref" in data
        data = data.replace(
            b"startxref", b"%" + b"x" * (9 * 1024 * 1024) + b"\nstartxref"
        )
    return data


def reload_api(native=False, streams=2, commits=1):
    os.environ.update(
        LAB_NATIVE_SHA256=NATIVE if native else "off",
        LAB_STREAMS=str(streams),
        LAB_COMMITS=str(commits),
    )
    run(["up", "-d", "--no-build", "--no-deps", "--force-recreate", "uploads"])
    wait_uploads()


def upload(s, lib, data, legacy):
    cid = create(s, lib)
    start = time.perf_counter()
    staged = 0
    if legacy:
        v = call(
            s,
            "contracts/" + cid + "/versions",
            "POST",
            files={"file": ("sample.pdf", data)},
        )
        r = {"version_id": v["id"], "task_id": v["task"]["id"], "contract_id": cid}
    else:
        path = stage(s, spec(lib, cid, data), data)
        staged = time.perf_counter() - start
        r = submit(s, path)
    accept = time.perf_counter() - start
    assert wait(s, cid, r["version_id"])["state"] == "ready"
    ready = time.perf_counter() - start
    verify(s, r, data)
    return {
        "sha256": sha256(data).hexdigest(),
        "bytes": len(data),
        "stage": staged,
        "accept": accept,
        "ready": ready,
        "record": r,
    }


def stages():
    text = run(["logs", "--no-color", "--no-log-prefix", "uploads"], capture=True)
    return [
        dict(re.findall(r"(\w+)=([^ ]+)", line))
        for line in text.splitlines()
        if any(
            label in line
            for label in (
                "INFO archive_io",
                "INFO registration",
                "INFO archive_verification",
            )
        )
    ]


def compare():
    s = token("writer")
    lib = call(s, "contract-libraries")[0]["id"]
    folder = LAB / f"serial-{time.time_ns()}"
    folder.mkdir()
    print(folder.name, flush=True)
    samples = [sample(i, i > 3) for i in range(7)]
    for i, data in enumerate(samples):
        (folder / f"paired-{i}.pdf").write_bytes(data)
    for group in ("legacy", "full", "native"):
        if group == "legacy":
            mode("legacy")
        else:
            reload_api(group == "native")
            mode("go")
        runs = []
        for data in samples:
            runs.append(upload(s, lib, data, group == "legacy"))
            write(folder, group, runs)
        if group != "legacy":
            values = stages()
            write(folder, "io-" + group, values)
            which = "formal_sha256" if group == "native" else "formal_full_read"
            assert len([v for v in values if v.get("stage") == which]) == len(samples)
        for kind, part in [("text", runs[1:4]), ("large", runs[4:])]:
            print(
                group,
                kind,
                len(part),
                *[
                    round(median(r[k] for r in part), 4)
                    for k in ("stage", "accept", "ready")
                ],
                flush=True,
            )
    reload_api()


if __name__ == "__main__":
    compare()
