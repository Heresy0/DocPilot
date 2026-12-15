"""The artifact worker cannot change SQL, grant access, or replace existing bytes."""
import io
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from scripts.operations.artifacts import mirror, snapshot


class ObjectError(Exception):
    def __init__(self, status):
        self.response = {"ResponseMetadata": {"HTTPStatusCode": status}}


class Store:
    bucket = "contract-originals"

    def __init__(self):
        self.client = self
        self.saved = {}
        self.conflict = False
        self.puts = 0

    def head_object(self, *, Key, Bucket):
        if Key not in self.saved:
            raise ObjectError(404)

    def get_object(self, *, Key, Bucket):
        self.head_object(Key=Key, Bucket=Bucket)
        body = self.saved[Key]
        return {"Body": io.BytesIO(body), "ContentLength": len(body)}

    def put_object(self, *, Key, Bucket, Body, IfNoneMatch, **metadata):
        assert Key not in self.saved and Bucket == self.bucket and IfNoneMatch == "*"
        self.puts += 1
        self.saved[Key] = Body
        if self.conflict:
            raise ObjectError(412)


def example():
    version = SimpleNamespace(
        id=uuid4(), contract_id=uuid4(), tenant_id=uuid4(), knowledge_base_id=uuid4(), number=3,
        file_format="pdf", sha256="1" * 64, field_evidence={}, party_a="甲", party_b="乙",
        amount=None, currency=None, signed_on=None, expires_on=None)
    chunk = SimpleNamespace(
        id=uuid4(), version_id=version.id, tenant_id=version.tenant_id,
        knowledge_base_id=version.knowledge_base_id, source_kind="pdf", source_anchor="p2",
        text="付款期限为七日。逾期按日计付违约金。", page=2, ocr_confidence=None, ordinal=0)
    data = {"clauses": [{"topic": topic, "id": topic + "-1", "source": {"chunk_id": str(chunk.id)}}
                        for topic in ("breach", "payment")]}
    return version, chunk, data


def test_mirror_version_replay_correction_and_damage():
    version, chunk, data = example()
    payload = snapshot(version, [chunk], data, {})
    result = json.loads(payload)
    assert result["shared_sources"][str(chunk.id)] == {"payment": ["payment-1"], "breach": ["breach-1"]}
    assert result["fragments"][0]["text"] == chunk.text
    store = Store()
    with pytest.raises(ObjectError):
        mirror(store, version, payload, check=True)
    assert store.puts == 0
    assert mirror(store, version, payload, check=False)
    assert not mirror(store, version, payload, check=False)
    first = next(iter(store.saved))
    assert first.startswith(f"contracts/v1/{version.tenant_id.hex}/parsed/{version.id.hex}/")
    corrected = snapshot(version, [chunk], data, {"payment-1": {"action": "reject"}})
    store.conflict = True
    assert not mirror(store, version, corrected, check=False)
    assert len(store.saved) == store.puts == 2
    store.saved[first] = b"0" * len(payload)
    for check in (True, False):
        with pytest.raises(ValueError):
            mirror(store, version, payload, check=check)
    assert store.puts == 2


def test_cross_scope_or_unknown_sources_fail_closed():
    version, chunk, data = example()
    data["clauses"][0]["source"]["chunk_id"] = str(uuid4())
    with pytest.raises(ValueError, match="Unresolved"):
        snapshot(version, [chunk], data, {})
    for field in ("tenant_id", "version_id", "knowledge_base_id"):
        bad = SimpleNamespace(**(vars(chunk) | {field: uuid4()}))
        with pytest.raises(ValueError, match="scope"):
            snapshot(version, [bad], None, {})
    with pytest.raises(ValueError, match="No source"):
        snapshot(version, [], None, {})
