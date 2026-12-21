"""Lab-only timers around the existing document worker's unmodified calls."""

import json
import os
import time
from functools import wraps
from unittest.mock import patch

from backend.app.contracts.__main__ import main
from backend.app.retrieval.audited_embeddings import AuditedEmbeddings
from backend.app.retrieval.milvus_store import MilvusVectorStore


def timed(stage, original):
    @wraps(original)
    def measure(self, values, *args, **kwargs):
        start = time.perf_counter()
        success = False
        try:
            result = original(self, values, *args, **kwargs)
            success = True
            return result
        finally:
            spent = time.perf_counter() - start
            counts = {
                "stage": stage,
                "seconds": spent,
                "success": success,
                "items": len(values),
            }
            if stage == "embedding":
                counts["bytes"] = sum(len(text.encode()) for text in values)
            print("LAB_TIME", json.dumps(counts), flush=True)

    return measure


if __name__ == "__main__":
    if (
        os.environ.get("CONTRACT_EMBEDDING_BASE_URL")
        != "http://contract-model-fixture:8080/v1"
    ):
        raise SystemExit("local model fixture required")
    with (
        patch.object(
            AuditedEmbeddings,
            "embed_documents",
            timed("embedding", AuditedEmbeddings.embed_documents),
        ),
        patch.object(
            MilvusVectorStore, "upsert", timed("milvus", MilvusVectorStore.upsert)
        ),
    ):
        main()
