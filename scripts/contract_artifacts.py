"""Mirror parsed versions into the private contract bucket. Run as a trusted operator only."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
import time

from sqlalchemy import select, text

from backend.app.contracts.config import database_url
from backend.app.contracts.models import ContractExtraction, ContractVersion, select_version_chunks
from backend.app.contracts.objects import Originals
from backend.app.contracts.terms import read_reviews
from backend.app.db.session import create_database_engine, create_session_factory


def snapshot(version, chunks, extraction, reviews):
    """Preserve the exact source and human decisions separately from machine candidates."""
    fragments = []
    for chunk in chunks:
        if (chunk.tenant_id, chunk.knowledge_base_id, chunk.version_id) != (
                version.tenant_id, version.knowledge_base_id, version.id):
            raise ValueError("Unexpected fragment scope")
        fragments.append({key: getattr(chunk, key) for key in (
            "id", "ordinal", "page", "source_kind", "source_anchor", "ocr_confidence", "text")})
    if not fragments:
        raise ValueError("No source fragments")
    anchors = {str(row["id"]) for row in fragments}
    groups = {}
    for clause in (extraction or {}).get("clauses", []):
        chunk = clause["source"]["chunk_id"]
        if chunk not in anchors:
            raise ValueError("Unresolved clause source")
        groups.setdefault(chunk, {}).setdefault(clause["topic"], []).append(clause["id"])
    data = {
        "schema": "contract-parsed-v1",
        "version": {key: getattr(version, key) for key in (
            "id", "contract_id", "number", "tenant_id", "knowledge_base_id", "sha256", "file_format")},
        "fields": {key: getattr(version, key) for key in (
            "party_a", "party_b", "amount", "currency", "signed_on", "expires_on", "field_evidence")},
        "fragments": fragments,
        "extraction": extraction,
        "clause_decisions": reviews,
        # A shared fragment is evidence of co-location only, never automatic legal causation.
        "shared_sources": {k: v for k, v in groups.items() if len(v) > 1},
    }
    return json.dumps(data, ensure_ascii=False, sort_keys=True, default=str, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def mirror(store, version, payload, *, check):
    content_hash = sha256(payload).hexdigest()
    target = {"Bucket": store.bucket, "Key": (
        f"contracts/v1/{version.tenant_id.hex}/parsed/{version.id.hex}/{content_hash}.json")}
    client = store.client
    created = False
    if not check:
        try:
            client.head_object(**target)
        except Exception as exc:
            if getattr(exc, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode") != 404:
                raise
            try:
                client.put_object(**target, Body=payload, ContentLength=len(payload), IfNoneMatch="*",
                                  ContentType="application/json", Metadata={"sha256": content_hash})
                created = True
            except Exception as conflict:
                if getattr(conflict, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode") != 412:
                    raise
    response = client.get_object(**target)
    with closing(response["Body"]) as reader:
        if response.get("ContentLength") != len(payload) or reader.read(len(payload) + 1) != payload:
            raise ValueError("Parsed object mismatch")
    return created


def reconcile(factory, store, *, check):
    counts = {"verified": 0, "created": 0, "errors": 0}
    cursor = None
    while True:
        stmt = select(ContractVersion.id).where(ContractVersion.state == "ready")
        if cursor is not None:
            stmt = stmt.where(ContractVersion.id > cursor)
        with factory() as session:
            ids = list(session.scalars(stmt.order_by(ContractVersion.id).limit(128)))
        if not ids:
            return counts
        for version_id in ids:
            try:
                with factory.begin() as session:
                    if session.get_bind().dialect.name == "postgresql":
                        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                    version = session.get(ContractVersion, version_id)
                    if version is None or version.state != "ready":
                        continue
                    extraction = session.get(ContractExtraction, version_id)
                    payload = snapshot(version, session.scalars(select_version_chunks(version)),
                                       extraction.data if extraction else None,
                                       read_reviews(session, [version_id]).get(version_id, {}))
                counts["created"] += int(mirror(store, version, payload, check=check))
                counts["verified"] += 1
            except Exception:
                # Avoid recording source content, URLs, credentials or object identifiers.
                counts["errors"] += 1
        cursor = ids[-1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["check", "backfill", "watch"], default="check")
    args = parser.parse_args()
    store = Originals.from_environment()
    if store is None:
        parser.error("A dedicated contract object store is required")
    factory = create_session_factory(create_database_engine(database_url()))
    while True:
        try:
            result = reconcile(factory, store, check=args.mode == "check")
        except Exception:
            result = {"errors": 1, "scan_failed": True}
        print(json.dumps(result, sort_keys=True), flush=True)
        if args.mode != "watch":
            return int(result["errors"] > 0)
        time.sleep(300)


if __name__ == "__main__":
    raise SystemExit(main())
