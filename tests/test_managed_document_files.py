from pathlib import Path
from uuid import uuid4

import pytest

from backend.app.documents.managed_document_files import (
    ManagedDocumentFileService,
    ManagedDocumentPathError,
)
from backend.app.security.retrieval_scope import RetrievalScope


def test_rejects_file_outside_managed_storage(
    tmp_path: Path,
) -> None:
    service = ManagedDocumentFileService(
        storage_dir=tmp_path / "documents"
    )
    scope = RetrievalScope(
        tenant_id=uuid4(),
        knowledge_base_id=uuid4(),
    )
    outside_file = tmp_path / "outside.txt"
    outside_file.write_bytes(b"protected")

    with pytest.raises(
        ManagedDocumentPathError,
        match="不在受管存储目录中",
    ):
        service.resolve_staged_uri(
            outside_file.resolve().as_uri(),
            scope=scope,
        )

    assert outside_file.read_bytes() == b"protected"


def test_rejects_staged_file_from_another_knowledge_base(
    tmp_path: Path,
) -> None:
    storage_dir = tmp_path / "documents"
    tenant_id = uuid4()
    allowed_scope = RetrievalScope(
        tenant_id=tenant_id,
        knowledge_base_id=uuid4(),
    )
    other_scope = RetrievalScope(
        tenant_id=tenant_id,
        knowledge_base_id=uuid4(),
    )
    other_staged_file = (
        storage_dir
        / str(other_scope.tenant_id)
        / str(other_scope.knowledge_base_id)
        / ".staging"
        / "candidate.txt"
    )
    other_staged_file.parent.mkdir(parents=True)
    other_staged_file.write_bytes(b"other-kb")
    service = ManagedDocumentFileService(
        storage_dir=storage_dir
    )

    with pytest.raises(
        ManagedDocumentPathError,
        match="当前知识库",
    ):
        service.resolve_staged_uri(
            other_staged_file.resolve().as_uri(),
            scope=allowed_scope,
        )

    assert other_staged_file.read_bytes() == b"other-kb"


def test_maps_logical_uri_into_mounted_scope(tmp_path: Path) -> None:
    logical_root = tmp_path / "api files"
    mounted_root = tmp_path / "worker files"
    scope = RetrievalScope(tenant_id=uuid4(), knowledge_base_id=uuid4())
    relative = Path(str(scope.tenant_id), str(scope.knowledge_base_id))
    service = ManagedDocumentFileService(
        storage_dir=mounted_root, source_storage_dir=logical_root
    )
    target = relative / "原件.txt"
    staged = relative / ".staging" / "candidate.txt"

    assert service.resolve_target_uri(
        (logical_root / target).as_uri(), scope=scope
    ) == mounted_root / target
    assert service.resolve_staged_uri(
        (logical_root / staged).as_uri(), scope=scope
    ) == mounted_root / staged
    assert not logical_root.exists()

    with pytest.raises(ManagedDocumentPathError, match="不在受管存储目录中"):
        service.resolve_target_uri((mounted_root / target).as_uri(), scope=scope)
    with pytest.raises(ManagedDocumentPathError, match="不在受管存储目录中"):
        route = (logical_root / relative).as_uri()
        service.resolve_staged_uri(
            f"{route}/%2e%2e/{relative.name}/.staging/candidate.txt", scope=scope
        )
    with pytest.raises(ManagedDocumentPathError, match="当前知识库"):
        service.resolve_target_uri(
            (logical_root / str(scope.tenant_id) / str(uuid4()) / "other.txt").as_uri(),
            scope=scope,
        )


def test_mounted_scope_rejects_a_link_to_another_scope(tmp_path: Path) -> None:
    mounted_root = tmp_path / "worker files"
    logical_root = tmp_path / "api files"
    scope = RetrievalScope(tenant_id=uuid4(), knowledge_base_id=uuid4())
    relative = Path(str(scope.tenant_id), str(scope.knowledge_base_id))
    unrelated = mounted_root / str(scope.tenant_id) / str(uuid4())
    unrelated.mkdir(parents=True)
    (unrelated / "protected.txt").write_bytes(b"protected")
    try:
        (mounted_root / relative).symlink_to(unrelated, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("创建目录符号链接需要系统支持和当前用户权限")
    service = ManagedDocumentFileService(
        storage_dir=mounted_root, source_storage_dir=logical_root
    )

    with pytest.raises(ManagedDocumentPathError, match="文件链接"):
        service.resolve_target_uri(
            (logical_root / relative / "protected.txt").as_uri(), scope=scope
        )
    assert (unrelated / "protected.txt").read_bytes() == b"protected"
