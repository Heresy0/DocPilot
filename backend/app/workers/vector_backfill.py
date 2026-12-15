"""Build a configured vector index from the stored chunks of published versions."""

from dataclasses import dataclass

from sqlalchemy import func, or_, select

from ..db.contracts import ContractVersion, select_version_chunks, utcnow


@dataclass(frozen=True)
class BackfillResult:
    selected: int
    indexed: int = 0
    skipped: int = 0


def _repair_candidates(session_factory, vectors, scope, *, apply, limit):
    stamped = [*scope, ContractVersion.vector_index_fingerprint == vectors.fingerprint,
               ContractVersion.vector_indexed_at.is_not(None)]
    with session_factory() as session:
        version_ids = session.scalars(select(ContractVersion.id).where(*stamped)
                                      .order_by(ContractVersion.created_at, ContractVersion.id)).all()

    repair = []
    for version_id in version_ids:
        with session_factory.begin() as session:
            query = select(ContractVersion).where(*stamped, ContractVersion.id == version_id)
            if apply:
                query = query.with_for_update(skip_locked=True)
            version = session.scalar(query)
            if version is None:
                continue
            chunk_count = session.scalar(select_version_chunks(version).order_by(None)
                                         .with_only_columns(func.count(), maintain_column_froms=True))
            if vectors.index_is_complete(version, chunk_count):
                continue
            if apply:
                # Remove stale readiness before writing the missing generation.
                version.vector_index_fingerprint = None
                version.vector_indexed_at = None
            repair.append(version_id)
        if len(repair) == limit:
            break
    return repair


def backfill_vectors(session_factory, vectors, *, apply=False, limit=20, version_ids=(), verify_existing=False):
    scope = [ContractVersion.state == "ready"]
    if version_ids:
        scope.append(ContractVersion.id.in_(version_ids))
    pending = [*scope, or_(
        ContractVersion.vector_index_fingerprint.is_(None),
        ContractVersion.vector_index_fingerprint != vectors.fingerprint,
        ContractVersion.vector_indexed_at.is_(None),
    )]

    with session_factory() as session:
        candidates = session.scalars(select(ContractVersion.id).where(*pending)
                                     .order_by(ContractVersion.created_at, ContractVersion.id).limit(limit)).all()
    if verify_existing and len(candidates) < limit:
        candidates.extend(_repair_candidates(session_factory, vectors, scope, apply=apply,
                                             limit=limit - len(candidates)))
    if not apply:
        return BackfillResult(selected=len(candidates))

    indexed = skipped = 0
    for version_id in candidates:
        # Each publication uses its own transaction. Another backfill can process
        # different rows while the vector service confirms this version.
        with session_factory.begin() as session:
            version = session.scalar(select(ContractVersion).where(*pending, ContractVersion.id == version_id)
                                     .with_for_update(skip_locked=True))
            if version is None:
                skipped += 1
                continue
            chunks = session.scalars(select_version_chunks(version)).all()
            fingerprint = vectors.index(version, chunks)
            if fingerprint != vectors.fingerprint:
                raise RuntimeError("合同向量索引配置不一致")
            version.vector_index_fingerprint = fingerprint
            version.vector_indexed_at = utcnow()
        indexed += 1
    return BackfillResult(selected=len(candidates), indexed=indexed, skipped=skipped)
