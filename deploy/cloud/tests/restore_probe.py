"""Restore an authenticated cold copy into a disposable offline PostgreSQL and empty directories."""
import hashlib
import json
import re
import secrets
import shutil
import tarfile
import tempfile
import time
from pathlib import Path


def restore_probe(stack, snapshot):
    from backup import UPLOAD_ROLES, UPLOAD_INVENTORY, DATABASES, INVENTORY, VOLUMES, restic, restore_copy
    from stack import require, run

    require(re.fullmatch("[a-f0-9]{64}", snapshot), "Supply the exact snapshot ID")
    image = stack.config()["services"]["postgres"]["image"]
    require("@sha256:" in image, "Expected pinned PostgreSQL image")
    start = time.monotonic()
    # The production copy is never mounted in a container. Only SQL streams cross stdin.
    with tempfile.TemporaryDirectory(dir=stack.state, prefix="proof-") as directory:
        root = Path(directory)
        copies = root / "copy"
        usage = shutil.disk_usage(root)
        stats = json.loads(restic(stack, "stats", snapshot, "--mode", "restore-size", "--json"))
        require(usage.free > 3 * int(stats["total_size"]) + max(usage.total * 15 // 100, 2**30),
                "Not enough free space for a temporary restore")
        meta = restore_copy(stack, snapshot, copies)
        require(meta["release"] == stack.release, "Snapshot belongs to another release")
        print("Restic verified snapshot manifest and file digests", flush=True)
        for name in VOLUMES:
            destination = root / name
            destination.mkdir(mode=0o700)
            with tarfile.open(copies / (name + ".tar")) as archive:
                for item in archive:
                    # Never recreate special files, links, owners or archived permissions.
                    path = Path(item.name)
                    require(not path.is_absolute() and ".." not in path.parts, "Unsafe archive path")
                    target = destination / path
                    if item.isdir():
                        target.mkdir(mode=0o700, parents=True, exist_ok=True)
                        continue
                    require(item.isfile(), "Unexpected archive member")
                    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    digest = hashlib.sha256()
                    with archive.extractfile(item) as source, target.open("xb") as output:
                        while block := source.read(1024 * 1024):
                            digest.update(block)
                            output.write(block)
                    with target.open("rb") as restored:
                        require(hashlib.file_digest(restored, "sha256").digest() == digest.digest()
                                and target.stat().st_size == item.size, "Restored volume content mismatch")
        print(f"{len(VOLUMES)} archives restored and checked in separate directories", flush=True)
        label = "docpilot.restore=" + secrets.token_hex(16)
        cid = run("docker", "run", "--rm", "-d", "--pull=never", "--label", label,
                  "--network=none", "--memory=512m", "--cpus=1", "--pids-limit=128",
                  "--tmpfs", "/var/lib/postgresql/data:rw,size=320m", "--entrypoint", "/bin/sh",
                  image, "-ec", 'export POSTGRES_PASSWORD="$(head -c 32 /dev/urandom | base64)"\n'
                  'exec docker-entrypoint.sh postgres -c listen_addresses= -c shared_buffers=32MB')
        require(re.fullmatch("[a-f0-9]{64}", cid), "Invalid recovery container ID")
        try:
            require(run("docker", "ps", "-aq", "--no-trunc", "--filter", "label=" + label) == cid,
                    "Wrong recovery container")
            def execute(*args, data=None):
                return run("docker", "exec", "-i", cid, *args, data=data, timeout=240)

            def query(db, statement):
                return execute("psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-U", "postgres",
                               "-d", db, "-c", statement)

            for _ in range(90):
                if execute("sh", "-c", "grep -qx postgres /proc/1/comm && pg_isready -q -U postgres "
                           "&& echo ready || true") == "ready":
                    break
                time.sleep(1)
            else:
                raise RuntimeError("Isolated PostgreSQL did not start")
            for db in DATABASES:
                require(db in ("contracts", "identity"), "Unexpected database")
                query("postgres", f"CREATE ROLE {db} LOGIN")
                query("postgres", f"CREATE DATABASE {db} OWNER {db}")
                if db == "contracts" and "uploads" in meta:
                    has_cleaner, worker, app, writer = meta["uploads"].split("|")[-4:]
                    require(has_cleaner in ("0", "1") and (worker, app) in (("t","f"), ("f","f"), ("f","t"))
                            and writer == "t", "Unexpected principals")
                    for role in UPLOAD_ROLES + (("upload_sweeper",) if has_cleaner == "1" else ()):
                        query(db, f"CREATE ROLE {role} NOLOGIN")
                    query(db, "GRANT upload_document_writer TO document_service")
                    for granted, role in ((worker,"upload_worker"),(app,"upload_app")):
                        if granted == "t":
                            query(db, "GRANT upload_registrar TO " + role)
                options = [] if "uploads" in meta else ["--no-owner","--no-acl"]
                execute("pg_restore", *options, "--exit-on-error", "-U", "postgres" if not options else db,
                        "-d", db, data=(copies / (db + ".dump")).read_bytes())
                if db == "contracts" and "uploads" in meta:
                    require(query(db, UPLOAD_INVENTORY) == meta["uploads"], "Upload or Outbox drift")
                    require(query(db, "SET ROLE upload_relay; SELECT count(*) >= 0 FROM public.outbox_events") == "t",
                            "Relay ACL lost")
                    if has_cleaner == "1":
                        require(query(db, "SET ROLE upload_sweeper; SELECT count(*)>=0 AND NOT "
                                "has_table_privilege('public.contract_versions','DELETE') FROM uploads.cleanup_candidates")
                                == "t", "Cleaner ACL drift")
                    require((root / "contract-object-data/contract-staging").is_dir(), "Missing staging bucket")
                    print("Cold staging directory, Go roles, reservations and Outbox verified", flush=True)
                require(query(db, INVENTORY[db]) == meta["inventory"][db], "Inventory mismatch")
                print(db, "restored and inventory verified", flush=True)
        finally:
            if run("docker", "ps", "-aq", "--no-trunc", "--filter", "label=" + label) == cid:
                run("docker", "stop", "-t", "15", cid)
            # Docker --rm can complete just after the stop response returns.
            for _ in range(40):
                if not run("docker", "ps", "-aq", "--filter", "label=" + label):
                    break
                time.sleep(0.25)
            else:
                raise RuntimeError("Restore cleanup failed")
    require(not root.exists(), "Plaintext copy remains")
    print(f"Isolated restore and cleanup completed in {time.monotonic()-start:.1f}s", flush=True)
