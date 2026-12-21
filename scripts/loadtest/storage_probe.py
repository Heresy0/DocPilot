"""Runs only on the internal lab network, against fresh random synthetic keys."""

import base64
import hashlib
import json
import time
from pathlib import Path
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError


def secret(name):
    return Path("/run/secrets", name).read_text().strip()


def client(user, password):
    return boto3.client(
        "s3",
        endpoint_url="http://contract-originals:9000",
        aws_access_key_id=user,
        aws_secret_access_key=password,
        region_name="us-east-1",
        config=Config(
            signature_version="s3v4",
            proxies={},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            retries={"total_max_attempts": 1},
        ),
    )


def sha(data):
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


def status(fn):
    try:
        fn()
        return "accepted"
    except ClientError as e:
        return e.response["Error"]["Code"]


admin = client(secret("originals_admin"), secret("originals_password"))
writer = client("upload-writer", secret("writer"))
archive = client("upload-archive", secret("archive"))
key = uuid4().hex
src = {"Bucket": "contract-staging", "Key": "uploads/v1/test/" + key}
dst = {"Bucket": "contract-originals", "Key": "contracts/v1/test/" + key}
data = b"%PDF-1.7\n" + bytes(9 * 1024 * 1024)
digest = sha(data)
result = {"sdk": boto3.__version__, "size": len(data), "sha256": digest}
for obj in (src, dst):
    result[obj["Bucket"]] = admin.get_bucket_versioning(Bucket=obj["Bucket"])["Status"]
result["forbidden_write"] = status(lambda: writer.put_object(**dst, Body=b"x"))
result["archive_write_stage"] = status(lambda: archive.put_object(**src, Body=b"x"))
result["locator"] = src["Key"].split("/")[-1]
sid = writer.put_object(**src, Body=data)["VersionId"]
writer.put_object(**src, Body=b"x" * len(data))
result["archive_latest"] = status(lambda: archive.get_object(**src))
result["archive_pinned"] = (
    sha(archive.get_object(**src, VersionId=sid)["Body"].read()) == digest
)
for label, body in [("wrong", b"x" * len(data)), ("truncated", data[:-1])]:
    result[label] = status(
        lambda body=body: admin.put_object(**dst, Body=body, ChecksumSHA256=digest)
    )
result["bad_checksum"] = status(
    lambda: admin.put_object(**dst, Body=data, ChecksumSHA256=sha(b"wrong"))
)


def measure(mode, fn):
    start = time.perf_counter()
    try:
        res = fn()
        written = time.perf_counter()
        target = dst | {"VersionId": res["VersionId"]}
        head = admin.head_object(**target, ChecksumMode="ENABLED")
        queried = time.perf_counter()
        body = admin.get_object(**target)["Body"].read()
        result[mode] = {
            "write": written - start,
            "head": queried - written,
            "read": time.perf_counter() - queried,
            "version": res["VersionId"],
            "response": res.get("CopyObjectResult", res).get("ChecksumSHA256"),
            "checksum": head.get("ChecksumSHA256"),
            "length": head["ContentLength"],
            "match": sha(body) == digest,
        }
    except ClientError as e:
        result[mode] = e.response["Error"]["Code"]


measure("put", lambda: admin.put_object(**dst, Body=data, ChecksumSHA256=digest))
measure("plain", lambda: admin.put_object(**dst, Body=data))
result["forbidden_delete"] = status(lambda: archive.delete_object(**dst))
result["put_existing"] = status(
    lambda: admin.put_object(**dst, Body=data, IfNoneMatch="*")
)


def copy():
    return admin.copy_object(
        **dst, CopySource=src | {"VersionId": sid}, ChecksumAlgorithm="SHA256"
    )


measure("copy", copy)
result["copy_ifnone_sdk"] = (
    "IfNoneMatch"
    in admin.meta.service_model.operation_model("CopyObject").input_shape.members
)


def conditional(request, **kwargs):
    request.headers["If-None-Match"] = "*"


admin.meta.events.register("before-sign.s3.CopyObject", conditional)
result["copy_existing"] = status(copy)
if result["copy_existing"] == "NotImplemented":
    result["copy_existing_plain"] = status(
        lambda: admin.copy_object(**dst, CopySource=src | {"VersionId": sid})
    )


def multipart():
    args = dst | {
        "UploadId": admin.create_multipart_upload(**dst, ChecksumAlgorithm="SHA256")[
            "UploadId"
        ]
    }
    parts = []
    for n, piece in enumerate([data[: 6 * 1024 * 1024], data[6 * 1024 * 1024 :]], 1):
        p = admin.upload_part(
            **args, Body=piece, PartNumber=n, ChecksumSHA256=sha(piece)
        )
        parts.append({"ETag": p["ETag"], "PartNumber": n, "ChecksumSHA256": sha(piece)})
    return admin.complete_multipart_upload(**args, MultipartUpload={"Parts": parts})


measure("multipart", multipart)
print(json.dumps(result))
