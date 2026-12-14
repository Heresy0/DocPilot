from uuid import UUID

from prometheus_client import Counter
from pydantic import ValidationError
from redis import Redis
from redis.exceptions import RedisError

from ..schemas import KnowledgeDocumentListResponse

DOCUMENT_LIST_TTL_SECONDS = 60

DOCUMENT_LIST_CACHE_READS = Counter(
    "enterprise_document_list_cache_reads_total",
    "文档列表缓存读取结果。",
    ("result",)
)

class DocumentListCache:
    def __init__(self, client: Redis, *, namespace: str) -> None:
        self._client = client
        self._namespace = namespace

    def key(
        self,
        *,
        tenant_id: UUID,
        knowledge_base_id: UUID,
        revision: UUID,
    ) -> str:
        return (
            f"{self._namespace}:document-list:v1:"
            f"{tenant_id}:{knowledge_base_id}:{revision}"
        )

    def get(self,key: str) -> KnowledgeDocumentListResponse | None:
        try:
            payload = self._client.get(key)
        except RedisError:
            DOCUMENT_LIST_CACHE_READS.labels(result="redis_error").inc()
            raise

        if payload is None:
            DOCUMENT_LIST_CACHE_READS.labels(result="miss").inc()
            return None

        try:
            response = KnowledgeDocumentListResponse.model_validate_json(payload)
        except ValidationError:
            DOCUMENT_LIST_CACHE_READS.labels(result="invalid").inc()
            return None

        DOCUMENT_LIST_CACHE_READS.labels(result="hit").inc()
        return response

    def set(self, key: str, response: KnowledgeDocumentListResponse) -> None:
        self._client.set(
            key,
            response.model_dump_json(),
            ex=DOCUMENT_LIST_TTL_SECONDS,
        )