"""Controlled route failures with one due event per source."""

from async_drill import Op, control, depths, gate, once
from lab import LAB, run, sql
from probe import save, token


def main():
    s = token("writer")
    assert sql("SELECT document_owner FROM uploads.flow") == "go"
    sql("UPDATE uploads.flow SET document_owner='paused'")
    sample = Op(s, "single")
    sample.action()
    sample.until("accepted")
    control("upload-relay", "stop")
    try:
        gate(single_consume=False, batch_consume=False)
        sql("UPDATE uploads.flow SET document_owner='go'")
        cases = [Op(s, "single"), Op(s, "batch")]
        for op in cases:
            op.action()
        before = depths()
        path = (LAB / "relay-test").resolve()
        assert path.is_file()
        run(
            [
                "run",
                "--no-deps",
                "--rm",
                "-T",
                "-v",
                path.as_posix() + ":/relay-test:ro",
                "-e",
                "DOCPILOT_ISOLATED_RELAY=1",
                "--entrypoint",
                "/relay-test",
                "upload-relay",
                "-test.run",
                "^TestLabOutbox$",
                "-test.timeout",
                "130s",
                "-test.v",
            ]
        )
        after = depths()
        for kind in ("single", "batch"):
            q = "contract.import." + kind
            assert after[q]["ready"] - before[q]["ready"] == 3
    finally:
        gate(single_consume=True, batch_consume=True)
        control("upload-relay", "start")
    result = [op.done() for op in [*cases, sample]]
    for op in [*cases, sample]:
        once(op)
    save("relay-faults", {"before": before, "after": after, "completed": result})
    print(
        "3 routes confirmed after retry with original IDs, old claims fenced, one effect each"
    )


if __name__ == "__main__":
    main()
