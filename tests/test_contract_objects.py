from io import BytesIO
from uuid import UUID

import pytest

from backend.app.contracts.models import ContractVersion
from backend.app.contracts.objects import ObjectUnavailable, Originals, reconcile
from test_contract_api import auth, create_record, file_url, make_pdf, upload, workspace


class FakeS3:
    def __init__(self):
        self.items = {}
        self.failed = False
        self.closed = False

    def close(self):
        self.closed = True

    def put_object(self, *, Bucket, Key, Body, IfNoneMatch, ContentLength, Metadata):
        assert IfNoneMatch == "*" and Bucket == "test-contracts"
        assert "sha256" in Metadata
        if self.failed:
            raise ConnectionError("offline")
        if Key in self.items:
            error = RuntimeError("exists")
            error.response = {"ResponseMetadata": {"HTTPStatusCode": 412}}
            raise error
        data = Body.read()
        assert len(data) == ContentLength
        self.items[Key] = data

    def get_object(self, *, Bucket, Key):
        return {"Body": BytesIO(self.items[Key])}


def test_objects_allow_recovery_but_never_overwrite_damaged_originals(workspace):
    client = workspace.client
    fake = FakeS3()
    objects = client.app.state.originals = Originals(fake, "test-contracts")
    record = create_record(workspace, "ORIG-12")
    contents = make_pdf("Test document")
    version = upload(workspace, record, contents)
    assert upload(workspace, record, contents)["id"] == version["id"]
    with workspace.sessions() as session:
        saved = session.get(ContractVersion, UUID(version["id"]))
    path = workspace.storage / saved.object_key
    key, = fake.items
    assert key == f"contracts/v1/{workspace.tenant.hex}/{saved.object_key}"
    url = file_url(record, version)
    path.unlink()
    assert client.get(url, headers=auth("outsider")).status_code == 404 and not path.exists()
    assert client.get(url, headers=auth("viewer")).status_code == 404 and not path.exists()
    assert client.get(url, headers=auth()).content == contents
    assert path.read_bytes() == contents
    assert reconcile(workspace.sessions, workspace.storage, objects, "backfill")["verified"] == 1
    path.write_bytes(b"altered")
    assert client.get(url, headers=auth()).status_code == 503 and path.read_bytes() == b"altered"
    assert reconcile(workspace.sessions, workspace.storage, objects, "restore")["errors"] == 1
    path.unlink()
    fake.items[key] = b"unexpected"
    assert client.get(url, headers=auth()).status_code == 503 and not path.exists()
    assert not list(workspace.storage.glob("*.part"))
    fake.items[key] = contents
    assert reconcile(workspace.sessions, workspace.storage, objects, "restore")["verified"] == 1
    fake.items[key] = b"mismatch"
    with pytest.raises(ObjectUnavailable):
        objects.store(saved, workspace.storage)
    assert fake.items[key] == b"mismatch"
    saved.object_key = "../invalid.pdf"
    with pytest.raises(FileNotFoundError):
        objects.resolve(saved, workspace.storage)


def test_objects_failed_write_cannot_create_new_version(workspace):
    fake = FakeS3()
    fake.failed = True
    workspace.client.app.state.originals = Originals(fake, "test-contracts")
    record = create_record(workspace, "ORIG-13")
    url = f"/api/contracts/{record}/versions"
    response = workspace.client.post(url, headers=auth(), files={"file": ("example.pdf", make_pdf("example"))})
    assert response.status_code == 503
    with workspace.sessions() as session:
        assert session.query(ContractVersion).count() == 0


@pytest.mark.parametrize("url", ["http://contract-minio:9000", "http://example.org", "https://x:y@example.org",
                                 "http://localhost/bucket", "http://127.0.0.1:9000/?token=1"])
def test_objects_require_a_dedicated_endpoint_and_private_credentials(monkeypatch, url):
    monkeypatch.setenv("CONTRACT_OBJECT_ENDPOINT", url)
    with pytest.raises(ValueError):
        Originals.from_environment()
