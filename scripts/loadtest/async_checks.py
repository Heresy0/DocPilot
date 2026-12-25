"""Run isolated probes serially. Refuse an active operator pause or a non-lab DB."""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from async_drill import gate
from lab import LAB, PROJECT, ROOT, fresh_library, run, sql

PROBES = (
    "gateway",
    "probe",
    "single",
    "core",
    "permissions",
    "history",
    "async_history_fence",
    "dispatch_check",
    "async_lost",
    "async_identity",
    "async_auth",
    "async_transactions",
    "async_boundaries",
    "async_storage",
    "minio",
    "async_recovery",
    "async_isolation",
    "relay_faults",
    "broker_test",
    "amqp",
    "async_browser",
    "chrome",
)


def idle(shared):
    assert PROJECT == "dp-async-f6b8572"
    assert (
        sql("""SELECT current_database()='contracts' AND mode='async' AND document_owner='go'
           AND single_admit AND single_publish AND single_consume
           AND batch_admit AND batch_publish AND batch_consume
           AND NOT EXISTS (SELECT 1 FROM uploads.dispatches WHERE state NOT IN ('dead','stopped','accepted'))
           AND NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname LIKE 'lab_%')
           FROM uploads.writer,uploads.flow""")
        == "t"
    )
    if shared:
        assert (
            sql(
                "SELECT import_writer='shared' AND document_writer='shared' FROM uploads.event_sources"
            )
            == "t"
        )
    else:
        assert (
            sql(
                "SELECT import_writer='legacy' AND document_writer='legacy' FROM uploads.event_sources"
            )
            == "t"
        )


def check(probe, shared):
    name = LAB / f"{probe}-{'5b' if shared else '5a'}-{time.time_ns()}.log"
    print(name.name, flush=True)
    with name.open("x", encoding="utf8") as out:

        def cmd(*args):
            subprocess.run(
                args,
                cwd=ROOT,
                check=True,
                stdout=out,
                stderr=subprocess.STDOUT,
                env={
                    **os.environ,
                    "PYTHONUTF8": "1",
                    "CHROME_BIN": os.environ.get(
                        "CHROME_BIN",
                        "C:/Program Files/Google/Chrome/Application/chrome.exe",
                    ),
                },
            )

        def py(*args):
            cmd(sys.executable, str(Path(__file__).with_name(probe + ".py")), *args)

        flags = ["--shared"] if shared else []
        if probe == "dispatch_check":
            gate(single_publish=False, batch_publish=False)
            try:
                py(*flags)
            finally:
                gate(single_publish=True, batch_publish=True)
            py("--finished", *flags)
        elif probe == "chrome":
            os.environ["LAB_UPLOAD_LIBRARY_ID"] = fresh_library()
            cmd(
                "node",
                "frontend/tests/upload-lab.mjs",
                "--resume",
                "--refresh",
                "--lost",
            )
            cmd(
                "node",
                "frontend/tests/upload-lab.mjs",
                "--batch",
                "--controls",
                "--lost",
                "--repair",
            )
        elif probe == "minio":
            binary = LAB / "storage-test"
            assert binary.is_file()
            diagnostics = run(
                [
                    "run",
                    "--rm",
                    "--no-deps",
                    "-T",
                    "-v",
                    binary.as_posix() + ":/storage-test:ro",
                    "-e",
                    "DOC_PILOT_MINIO_LAB=1",
                    "--entrypoint",
                    "/storage-test",
                    "storage-probe",
                    "-test.run",
                    "^(TestIsolatedMinIO|TestNativePartsLab)$",
                    "-test.v",
                ],
                capture=True,
            )
            print(diagnostics, file=out)
            assert diagnostics.count("--- PASS:") == 2
            checks = json.loads(
                run(["run", "--rm", "--no-deps", "-T", "storage-probe"], capture=True)
            )
            print(json.dumps(checks), file=out)
            assert checks["archive_pinned"] and checks["put"]["match"]
            assert (
                checks["contract-originals"] == checks["contract-staging"] == "Enabled"
            )
            for key in (
                "forbidden_write",
                "archive_write_stage",
                "forbidden_delete",
            ):
                assert checks[key] == "AccessDenied", key
            # This MinIO version has allowed unversioned GET even for
            # GetObjectVersion. Enforce the stronger rule in the Go reader.
            assert checks["archive_latest"] in ("AccessDenied", "accepted")
            report = next(
                json.loads(line)
                for line in diagnostics.splitlines()
                if line.startswith("{")
            )
            assert report["unversioned_rejected"] and report["source_fixed"]
            assert report["lost_then_412_full_read"] and report["existing_put"] == 412
            for k in ("changed", "truncated", "wrong"):
                assert report[k] == "XAmzContentChecksumMismatch"
            assert report["header"]["Match"] and not report["multipart"]["Match"]
            assert checks["put_existing"] == "PreconditionFailed"
            if checks["archive_latest"] == "accepted":
                print(
                    "operator warning: MinIO allows unpinned GET, Go rejects missing/null version",
                    file=out,
                )
        elif probe == "amqp":
            binary = LAB / "amqp-test"
            assert binary.is_file()
            print(
                run(
                    [
                        "run",
                        "--rm",
                        "--no-deps",
                        "-T",
                        "-v",
                        binary.as_posix() + ":/amqp-test:ro",
                        "-e",
                        "DOCPILOT_ISOLATED_AMQP=1",
                        "--entrypoint",
                        "/amqp-test",
                        "upload-relay",
                        "-test.run",
                        "^TestLabBroker$",
                        "-test.v",
                    ],
                    capture=True,
                ),
                file=out,
            )
        elif probe == "probe":
            py("stage1")
        elif probe in (
            "async_transactions",
            "async_boundaries",
            "async_storage",
            "relay_faults",
        ):
            py(*flags)
        else:
            py()
    print(probe, "passed", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--list", action="store_true", help="List probes without connecting to the lab"
    )
    parser.add_argument("--shared", action="store_true")
    parser.add_argument("probes", nargs="*")
    args = parser.parse_args()
    if args.list:
        print(*PROBES, sep="\n")
        return
    unknown = set(args.probes).difference(PROBES)
    if unknown:
        parser.error("Unknown probes: " + ", ".join(sorted(unknown)))
    for probe in args.probes or PROBES:
        idle(args.shared)
        check(probe, args.shared)
    idle(args.shared)


if __name__ == "__main__":
    main()
