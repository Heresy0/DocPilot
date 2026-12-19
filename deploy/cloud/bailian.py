"""Host-only, local credential management. No network calls to any model."""
import getpass
import os
import re
import sys
import tempfile
import warnings

from backup import atomic
from release import drained, gate, healthy, reopen, retry, up
from stack import BAILIAN_GROUP, Failure, read_key, require, valid_key, workspace_id

CONSUMERS = ("document-worker", "api")


def write_key(private, value):
    """A bind-mounted file is replaced atomically. Running readers must be recreated."""
    dest = private / "bailian.key"
    require(not dest.is_symlink(), "Unexpected key symlink")
    valid_key(value)
    with tempfile.NamedTemporaryFile(dir=private, prefix=".bailian.", delete=False) as stream:
        tmp = stream.name
        try:
            stream.write((value + "\n").encode("ascii"))
            stream.flush()
            if os.geteuid() == 0:
                os.fchown(stream.fileno(), 0, BAILIAN_GROUP)
            os.fchmod(stream.fileno(), 0o440)
            os.fsync(stream.fileno())
            os.replace(tmp, dest)
            fd = os.open(private, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


def prompt():
    require(sys.stdin.isatty(), "Use an interactive SSH terminal")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return valid_key(getpass.getpass("Production Bailian key (hidden): "))


def configure(private, state, workspace, *, migrate=False):
    """First use only. Remove exactly the three legacy entries, preserving all other settings."""
    require(not any(p.exists() or p.is_symlink() for p in
                    (private / "enabled", state / "active.json", state / "transaction.json")),
            "Only available before release approval")
    path = private / "cloud.env"
    require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1
            and path.stat().st_mode & 0o777 == 0o600 and path.stat().st_uid == os.geteuid(),
            "Protect cloud.env first")
    original = path.read_text("utf-8")
    keep, previous = [], {}
    for line in original.splitlines():
        name, sep, value = line.partition("=")
        if name in ("BAILIAN_WORKSPACE_ID", "CONTRACT_EMBEDDING_API_KEY",
                    "CONTRACT_EMBEDDING_BASE_URL", "CONTRACT_EMBEDDING_MODEL"):
            require(sep and name not in previous, "Ambiguous model configuration")
            previous[name] = value
        else:
            require(not re.match(r"\s*(export\s+)?(BAILIAN_WORKSPACE_ID|CONTRACT_(QWEN|RERANK|SUMMARY|EMBEDDING)_)", line),
                    "Unexpected model settings, check cloud.env")
            keep.append(line)
    existing = previous.get("BAILIAN_WORKSPACE_ID", "")
    workspace = workspace_id(workspace or existing)
    require(not existing or workspace == existing, "Workspace mismatch")
    old = previous.get("CONTRACT_EMBEDDING_API_KEY", "")
    require(migrate == bool(old), "Use migrate-bailian-key only for an existing legacy key")
    dest = private / "bailian.key"
    if dest.exists() or dest.is_symlink():
        # Resume only after an interrupted migration, never overwrite an existing key.
        require(migrate and read_key(private) == old, "Model key is already installed")
    else:
        write_key(private, valid_key(old) if migrate else prompt())
    read_key(private)
    require(path.read_text("utf-8") == original, "Host configuration changed during provisioning")
    atomic(path, "\n".join([*keep, "BAILIAN_WORKSPACE_ID=" + workspace, ""]))


def rotate(private, state, current=None):
    """No paid probes. Only rotate during a confirmed maintenance window."""
    require(not (state / "transaction.json").exists(), "Resolve the pending operation first")
    if current is None:
        require(not (private / "enabled").exists() and not (state / "active.json").exists(),
                "No rotation during bootstrap")
    else:
        require(not (state / "gate/maintenance").exists(), "Maintenance in progress")
        healthy(current)
    old = read_key(private)
    new = prompt()
    require(new != old, "The new key must differ")
    if current is None:
        write_key(private, new)
        return

    gate(current, "rotate-model-key")
    try:
        current.compose("stop", "-t", "90", "api")
        retry(lambda: drained(current), 240)
    except Exception:
        # A drain timeout must not interrupt an in-flight worker.
        up(current, "api")
        healthy(current)
        reopen(current)
        raise Failure("Rotation cancelled before replacing credentials.") from None
    try:
        current.compose("stop", "-t", "120", "document-worker", timeout=180)
        drained(current)
        write_key(private, new)
        up(current, *CONSUMERS, replace=True)
        healthy(current)
    except Exception:
        # Keep the maintenance gate and transaction if restoration itself fails.
        write_key(private, old)
        up(current, *CONSUMERS, replace=True)
        healthy(current)
        reopen(current)
        raise Failure("Rotation failed. Previous credential restored.") from None
    reopen(current)
