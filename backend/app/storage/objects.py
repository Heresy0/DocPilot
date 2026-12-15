"""An isolated, lazily configured S3 mirror for contract originals only."""
import hashlib
import os
import re
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy import select

from ..db.contracts import ContractVersion
from .local import OBJECT_KEY, original_file


class ObjectUnavailable(RuntimeError):
    """A remote error or an integrity check that did not pass."""


def _read_verified(reader, version, sink=None):
    if not 0 < version.size_bytes <= 50 * 1024 * 1024:
        raise ObjectUnavailable("原件大小异常。")
    digest = hashlib.sha256()
    size = 0
    while block := reader.read(128 * 1024):
        size += len(block)
        if size > version.size_bytes:
            raise ObjectUnavailable("原件长度异常。")
        digest.update(block)
        if sink:
            sink.write(block)
    if digest.hexdigest() != version.sha256 or size != version.size_bytes:
        raise ObjectUnavailable("原件校验失败。")


def _validate(version):
    if (version.file_format not in {"pdf", "docx"} or not OBJECT_KEY.fullmatch(version.object_key)
            or not version.object_key.endswith("." + version.file_format)):
        raise FileNotFoundError("原件标识无效。")


class Originals:
    """No delete operation. Object paths never contain provider-supplied filenames."""

    def __init__(self, client, bucket):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket):
            raise ValueError("必须独立设置合同原件存储桶。")
        self.client = client
        self.bucket = bucket

    @classmethod
    def from_environment(cls):
        endpoint = os.getenv("CONTRACT_OBJECT_ENDPOINT", "").strip()
        if not endpoint:
            return None
        url = urlsplit(endpoint)
        if (url.scheme not in {"https", "http"} or url.path not in {"", "/"} or url.query or url.fragment
                or url.username or url.password or not url.hostname
                or (url.scheme == "http" and url.hostname not in {"contract-originals", "127.0.0.1", "localhost"})
                or url.hostname in {"contract-minio", "minio"}):
            raise ValueError("原件存储须使用专用端点，外部连接需要 HTTPS。")
        import boto3
        from botocore.config import Config
        config = Config(signature_version="s3v4", s3={"addressing_style": "path"}, proxies={},
                        connect_timeout=3, read_timeout=20, retries={"total_max_attempts": 2},
                        request_checksum_calculation="when_required", response_checksum_validation="when_required")
        credentials = {}
        for name, option in (("ACCESS", "aws_access_key_id"), ("SECRET", "aws_secret_access_key")):
            path = Path(os.environ[f"CONTRACT_OBJECT_{name}_FILE"])
            value = path.read_text("utf-8").strip()
            if not value:
                raise ValueError("缺少合同原件存储凭据。")
            credentials[option] = value
        client = boto3.client("s3", endpoint_url=endpoint, region_name="us-east-1", **credentials, config=config)
        return cls(client, os.environ["CONTRACT_OBJECT_BUCKET"])

    def _target(self, version):
        _validate(version)
        return {"Bucket": self.bucket, "Key": f"contracts/v1/{version.tenant_id.hex}/{version.object_key}"}

    def check(self):
        self.client.head_bucket(Bucket=self.bucket)

    def download(self, version, sink=None):
        target = self._target(version)
        try:
            stream = self.client.get_object(**target)["Body"]
            with closing(stream) as reader:
                _read_verified(reader, version, sink)
        except Exception as exc:
            raise ObjectUnavailable("原件存储读取或校验失败。") from exc

    def store(self, version, root):
        target = self._target(version)
        path = original_file(root, version.object_key, file_format=version.file_format)
        try:
            with path.open("rb") as source:
                _read_verified(source, version)
                source.seek(0)
                try:
                    self.client.put_object(**target, Body=source, IfNoneMatch="*", ContentLength=version.size_bytes,
                                           Metadata={"sha256": version.sha256})
                except Exception as exc:
                    status = getattr(exc, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode")
                    if status != 412:
                        raise
            # An idempotent replay also requires a full byte-level match.
            self.download(version)
        except Exception as exc:
            raise ObjectUnavailable("合同原件未通过双份写入校验。") from exc

    def resolve(self, version, root):
        _validate(version)
        target = root / version.object_key
        root.mkdir(parents=True, exist_ok=True)
        if not target.exists() and not target.is_symlink():
            scratch = root / (uuid4().hex + "." + version.file_format + ".part")
            try:
                with scratch.open("xb") as stream:
                    self.download(version, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    if os.name == "nt":
                        os.rename(scratch, target)  # On Windows an existing destination is never replaced.
                    else:
                        os.link(scratch, target)
                except FileExistsError:
                    pass  # Concurrent restore completed. Check the actual file below.
            finally:
                scratch.unlink(missing_ok=True)
        return verified_local(version, root)


def verified_local(version, root):
    path = original_file(root, version.object_key, file_format=version.file_format)
    with path.open("rb") as stream:
        _read_verified(stream, version)
    return path


def reconcile(session_factory, root, objects, mode):
    """Report counts only. Backfill and restore never change SQL rows or replace existing bytes."""
    if not objects or mode not in {"check", "backfill", "restore"}:
        raise ValueError("原件存储未启用或操作无效。")
    counts = {"scanned": 0, "verified": 0, "errors": 0}
    with session_factory() as session:
        versions = session.scalars(select(ContractVersion).order_by(ContractVersion.id).execution_options(yield_per=40))
        for version in versions:
            counts["scanned"] += 1
            try:
                if mode == "backfill":
                    objects.store(version, root)
                else:
                    if mode == "restore":
                        objects.resolve(version, root)
                    else:
                        verified_local(version, root)
                    objects.download(version)
            except (ObjectUnavailable, OSError):
                counts["errors"] += 1
            else:
                counts["verified"] += 1
    return counts
