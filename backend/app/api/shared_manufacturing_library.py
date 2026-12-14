"""Use the publisher's current release behind the existing workspace APIs."""

from collections.abc import Callable, Collection
from uuid import UUID

from fastapi import HTTPException, Request

from ..documents.shared_manufacturing_library import (
    SharedLibraryChanged,
    SharedLibraryUnavailable,
)


def refresh_shared_library(
    request: Request, tenant_id: UUID, knowledge_base_ids: Collection[UUID],
) -> Callable[[], None] | None:
    library = getattr(request.app.state, "shared_manufacturing_library", None)
    if library is None or not library.knowledge_base_ids.intersection(knowledge_base_ids):
        return None

    def unavailable():
        return HTTPException(503, "制造共享资料暂不可用，请稍后重试。")

    try:
        # Project the release separately from the transaction that saves the answer or step mapping.
        with request.app.state.database_session_factory() as local_session:
            release = library.refresh(local_session, tenant_id)
    except SharedLibraryUnavailable:
        raise unavailable() from None

    def require_current() -> None:
        try:
            library.require_current(tenant_id, release)
        except SharedLibraryChanged:
            raise HTTPException(409, "制造共享资料已变化，请重新查询。") from None
        except SharedLibraryUnavailable:
            raise unavailable() from None

    return require_current
