"""Cold copies of coupled volumes and logical database dumps in one encrypted snapshot."""
import hashlib
import json
import os
import re
import shutil
import tarfile
import tempfile
import time
from pathlib import Path

from stack import HEX, require, run

VOLUMES = ("originals", "contract-object-data", "broker", "vector-data", "vector-objects", "vector-etcd")
DATABASES = ("contracts", "identity")
INVENTORY = {
    "contracts": """SELECT (SELECT version_num FROM contract_schema_version),
                   (SELECT count(*) FROM users), (SELECT count(*) FROM contracts),
                   (SELECT count(*) FROM contract_versions), (SELECT count(*) FROM contract_tasks),
                   (SELECT count(*) FROM contract_chunks), (SELECT count(*) FROM contract_access_audit)""",
    "identity": "SELECT (SELECT count(*) FROM realm), (SELECT count(*) FROM user_entity)",
}


# Fixed role list. No pg_authid, role password hashes or PostgreSQL globals in snapshots.
UPLOAD_ROLES = ("upload_migrator", "upload_app", "upload_audit", "upload_cleanup", "upload_registrar",
                "upload_worker", "upload_front", "upload_relay", "upload_document_writer", "document_service")
UPLOAD_INVENTORY = """SELECT mode,document_owner,import_writer,document_writer,
 (SELECT count(*) FROM uploads.sessions),(SELECT count(receipt) FROM uploads.sessions),
 (SELECT coalesce(sum(bytes*greatest(transfers,1)),0) FROM uploads.sessions WHERE NOT cleaned),
 (SELECT count(*) FROM uploads.parts),(SELECT count(*) FROM uploads.batches),
 (SELECT count(*) FROM uploads.dispatches),(SELECT count(*) FROM uploads.outbox),
 (SELECT count(*) FROM public.outbox_events),(SELECT count(*) FROM uploads.event_backlog),
 (SELECT count(*) FROM pg_roles WHERE rolname='upload_sweeper'),
 pg_has_role('upload_worker','upload_registrar','MEMBER'),
 pg_has_role('upload_app','upload_registrar','MEMBER'),
 pg_has_role('document_service','upload_document_writer','MEMBER')
 FROM uploads.writer CROSS JOIN uploads.flow CROSS JOIN uploads.event_sources"""


def sql(s, query, db="contracts"):
    return s.compose("exec", "-T", "postgres", "psql", "-XAtq", "-v", "ON_ERROR_STOP=1",
                     "-U", "postgres", "-d", db, "-c", query, timeout=30)


def atomic(path, value, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(value.encode())
        f.flush()
        os.fsync(f.fileno())
    os.chmod(f.name, mode)
    os.replace(f.name, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def restic_env(s):
    # Separate credentials from Compose. Only these variables reach the backup client.
    env = {k: s.env[k] for k in ("PATH", "HOME") if k in s.env}
    allowed = {"RESTIC_REPOSITORY", "RESTIC_PASSWORD_FILE", "AWS_ACCESS_KEY_ID",
               "AWS_SECRET_ACCESS_KEY", "AWS_DEFAULT_REGION"}
    config = s.private / "restic.env"
    require(config.is_file() and config.stat().st_mode & 0o077 == 0, "Protect restic.env with mode 0600")
    for line in config.read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        require(key in allowed and sep and value, "Invalid restic.env")
        env[key] = value
    require(env.get("RESTIC_REPOSITORY") and env.get("RESTIC_PASSWORD_FILE"), "Incomplete backup settings")
    env["GOMAXPROCS"] = "2"
    env["GOMEMLIMIT"] = "256MiB"
    return env


def restic(s, *args, cwd=None):
    return run("restic", *args, cwd=cwd, env=restic_env(s), timeout=3600)


def check_space(root, repository, size, *, staged=False):
    """Budget staging and a full new snapshot without assuming compression or deduplication."""
    budget = (size * 5 + 3) // 4
    staging = 0 if staged else budget
    margin = 512 * 1024**2
    local = Path(repository.removeprefix("local:"))
    if local.is_absolute():
        require(local.is_dir(), "Missing local backup repository")
        disk = shutil.disk_usage(local)
        if local.stat().st_dev == root.stat().st_dev:
            budget += staging
            staging = 0
        require(disk.free > budget + max(margin, disk.total * 15 // 100),
                "Insufficient space for local backup and disk reserve")
    else:
        require(re.match("[a-z0-9]+:", repository) and not repository.startswith("local:"),
                "Use an absolute path for the local backup repository")
    if not staged:
        require(shutil.disk_usage(root).free > staging + margin, "Insufficient backup staging space")


def archive_args(s, name, image):
    require(name in VOLUMES, "Unexpected volume")
    volume = s.project + "_" + name
    details = json.loads(run("docker", "volume", "inspect", volume))[0]
    labels = details.get("Labels") or {}
    require(details["Name"] == volume and labels.get("com.docker.compose.project") == s.project
            and labels.get("com.docker.compose.volume") == name and details["Driver"] == "local"
            and not details.get("Options"), "Unexpected data volume")
    require(not run("docker", "ps", "-q", "--filter", f"volume={volume}"), "Cannot copy a live volume")
    return ["docker", "run", "--rm", "--pull=never", "--network=none", "--read-only", "--memory=96m",
            "--mount", f"type=volume,source={volume},target=/source,readonly",
            "--entrypoint", "/bin/sh", image, "-ec"]


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def snapshot(s):
    image = s.config()["services"]["postgres"]["image"]
    with tempfile.TemporaryDirectory(prefix="cold-", dir=s.state) as staging:
        root = Path(staging)
        copies = {name: archive_args(s, name, image) for name in VOLUMES}
        total = sum(int(run(*args, "du -sk /source").split()[0])*1024 for args in copies.values())
        total += sum(int(sql(s, "SELECT pg_database_size(current_database())", db)) for db in DATABASES)
        repository = restic_env(s)["RESTIC_REPOSITORY"]
        check_space(root, repository, total)
        for db in DATABASES:
            with (root / (db + ".dump")).open("xb") as f:
                s.compose("exec", "-T", "postgres", "pg_dump", "-U", "postgres", "--format=custom",
                          db, output=f, timeout=1800)
        for name, args in copies.items():
            with (root / (name + ".tar")).open("xb") as f:
                run(*args, "tar -cf - -C /source .", output=f, timeout=1800)
        meta = {"release": s.release, "uploads": sql(s, UPLOAD_INVENTORY), "inventory": {db: sql(s, INVENTORY[db], db) for db in DATABASES},
                "sha256": {p.name: checksum(p) for p in root.iterdir()}}
        (root / "manifest.json").write_text(json.dumps(meta, sort_keys=True))
        check_space(root, repository, sum(p.stat().st_size for p in root.iterdir()), staged=True)
        output = restic(s, "backup", "--json", "--host", s.project, "--tag", s.project, ".", cwd=root)
        short_id = json.loads(output.splitlines()[-1]).get("snapshot_id", "")
        require(re.fullmatch(HEX + "{8,64}", short_id), "No backup ID")
        snapshots = json.loads(restic(s, "snapshots", "--json", short_id))
        require(len(snapshots) == 1 and snapshots[0]["hostname"] == s.project, "Unexpected backup")
        sid = snapshots[0]["id"]
        require(re.fullmatch(HEX + "{64}", sid) and
                json.loads(restic(s, "dump", sid, "/manifest.json")) == meta, "Backup manifest did not round trip")
    atomic(s.state / "backup.json", json.dumps({"id": sid, "time": int(time.time())}))
    return sid


def restore_copy(s, sid, destination):
    """No restore into a running stack. Verification streams archives without extracting them."""
    require(re.fullmatch(HEX + "{64}", sid), "Supply full snapshot ID")
    snapshots = json.loads(restic(s, "snapshots", "--json", sid))
    require(len(snapshots) == 1 and snapshots[0]["hostname"] == s.project and
            snapshots[0]["id"] == sid and s.project in snapshots[0]["tags"], "Wrong recovery source")
    destination.mkdir(mode=0o700, exist_ok=False)
    restic(s, "restore", sid, "--target", str(destination), "--verify")
    meta = json.loads((destination / "manifest.json").read_text())
    expected = {db + ".dump" for db in DATABASES} | {name + ".tar" for name in VOLUMES}
    require(set(meta["sha256"]) == expected, "Incomplete recovery set")
    for name in expected:
        path = destination / name
        require(path.is_file() and not path.is_symlink() and checksum(path) == meta["sha256"][name],
                "Recovery checksum mismatch")
        if name.endswith(".tar"):
            with tarfile.open(path, "r|") as tar:
                for member in tar:
                    require(not member.name.startswith("/") and ".." not in Path(member.name).parts
                            and (member.isfile() or member.isdir()), "Unsafe volume archive")
        else:
            with path.open("rb") as file:
                require(file.read(5) == b"PGDMP", "Invalid database dump")
    return meta
