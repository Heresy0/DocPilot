"""Private, short-lived cached intermediates. Authorization stays in PostgreSQL."""
import json
import os
import secrets
from base64 import b64decode, b64encode
from hashlib import sha256
from pathlib import Path
from time import monotonic

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from prometheus_client import Counter
from redis.exceptions import RedisError

from ..governance.redis_client import create_redis_client

TTL = {"embedding": 600, "query": 60, "metadata": 300}
_MAX_ITEM_BYTES = 256 * 1024


class ContractCache:
    def __init__(self, client, registry, key):
        self.client = client
        self.retry_after = 0.0
        self.aead = AESGCM(key) if client is not None else None
        self.prefix = sha256(key).hexdigest()[:12]
        self.events = Counter("contract_cache_requests", "Cache requests by intermediate and outcome",
                              ("kind", "outcome"), registry=registry)

    @classmethod
    def configured(cls, registry, *, enabled):
        url = os.getenv("CONTRACT_CACHE_REDIS_URL", "").strip() if enabled else ""
        path = os.getenv("CONTRACT_CACHE_KEY_FILE", "").strip() if url else ""
        key = bytes.fromhex(Path(path).read_text("ascii").strip()) if path else secrets.token_bytes(32)
        if len(key) != 32:
            raise ValueError("合同缓存密钥必须为 32 字节十六进制。")
        client = create_redis_client(url, connect_timeout_seconds=0.25, socket_timeout_seconds=0.35) if url else None
        return cls(client, registry, key)

    def close(self):
        if self.client is not None:
            self.client.close()

    def _key(self, kind, parts):
        params = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))
        return f"contracts:v3:{self.prefix}:{kind}:" + sha256(params.encode()).hexdigest()

    def get(self, kind, parts):
        if self.client is None or self.aead is None or monotonic() < self.retry_after:
            return None
        key = self._key(kind, parts)
        try:
            encoded = self.client.get(key)
            if encoded is None:
                self.events.labels(kind, "miss").inc()
                return None
            if len(encoded) > _MAX_ITEM_BYTES * 2:
                raise ValueError("Oversized cache value")
            blob = b64decode(encoded, validate=True)
            data = json.loads(self.aead.decrypt(blob[:12], blob[12:], key.encode()))
        except (InvalidTag, ValueError, TypeError, RedisError, OSError) as exc:
            if isinstance(exc, (RedisError, OSError)):
                self.retry_after = monotonic() + 5
            self.events.labels(kind, "error").inc()
            return None
        self.events.labels(kind, "hit").inc()
        return data

    def put(self, kind, parts, value):
        if self.client is None or self.aead is None or monotonic() < self.retry_after:
            return
        key = self._key(kind, parts)
        try:
            raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
            if len(raw) > _MAX_ITEM_BYTES:
                self.events.labels(kind, "oversized").inc()
                return
            nonce = secrets.token_bytes(12)
            data = nonce + self.aead.encrypt(nonce, raw, key.encode())
            self.client.set(key, b64encode(data).decode("ascii"), ex=TTL[kind])
        except (TypeError, ValueError, RedisError, OSError) as exc:
            if isinstance(exc, (RedisError, OSError)):
                self.retry_after = monotonic() + 5
            self.events.labels(kind, "write_error").inc()


def cache_identity(identity, scope):
    return (identity.tenant_id, identity.user_id, sorted(scope))


def version_key(prefix, version):
    # Published evidence is immutable. Reviews and editable SQL fields are fetched fresh.
    return (prefix, version.knowledge_base_id, version.contract_id, version.id, version.sha256,
            version.reviewed_at, version.vector_index_fingerprint, version.vector_indexed_at)
