from dataclasses import dataclass
from time import monotonic

import requests
from pydantic import BaseModel, SecretStr

from ..observability.model_usage import ModelCall
from .request_budget import evidence_deadline, remaining_timeout


class RerankError(RuntimeError):
    """重排序服务调用失败。"""


@dataclass(frozen=True)
class RerankResult:
    index: int
    relevance_score: float


class BaseReranker(BaseModel):
    def rerank(
        self,
        *,
        query: str,
        documents: list[str],
        top_n: int,
    ) -> list[RerankResult]:
        raise NotImplementedError


class QwenReranker(BaseReranker):
    endpoint: str
    api_key: SecretStr
    model: str = "qwen3-rerank"
    timeout_seconds: float = 10.0

    def rerank(self, *, query: str, documents: list[str], top_n: int) -> list[RerankResult]:
        if not documents:
            return []
        try:
            deadline = monotonic() + remaining_timeout(2 * self.timeout_seconds)
        except TimeoutError as exc:
            raise RerankError("重排序调用时间预算已耗尽") from exc
        def attempt() -> list[RerankResult]:
            # 每次实际调用都单独检查权限、预算并记录用量。
            with ModelCall("rerank", self.model) as call:
                return self._rerank(query=query, documents=documents, top_n=top_n, call=call)

        with evidence_deadline(deadline):
            try:
                return attempt()
            except RerankError as exc:
                if monotonic() >= deadline or not isinstance(
                    exc.__cause__, (requests.Timeout, requests.ConnectionError)
                ):
                    raise
            return attempt()

    def _rerank(
            self,
            *,
            query: str,
            documents: list[str],
            top_n: int,
            call: ModelCall,
    ) -> list[RerankResult]:
        if not documents:
            return []

        payload = {
            "model": self.model,
            "query": query,
            "documents": documents,
            "top_n": min(top_n,len(documents)),
            "instruct":(
                "Given a user question, retrieve passages "
                "that contain the evidence needed to answer it."
            ),
        }

        try:
            headers = {"Authorization": "Bearer " + self.api_key.get_secret_value(),
                       "Content-Type": "application/json"}
            timeout = remaining_timeout(self.timeout_seconds)
            if self.endpoint.endswith(".cn-beijing.maas.aliyuncs.com/compatible-api/v1/reranks"):
                with requests.Session() as session:
                    session.trust_env = False
                    response = session.post(self.endpoint, headers=headers, json=payload,
                                            timeout=timeout, allow_redirects=False)
                    if 300 <= response.status_code < 400:
                        raise RerankError("Unexpected redirect from reranking service")
            else:
                response = requests.post(self.endpoint, headers=headers, json=payload, timeout=timeout)
            response.raise_for_status()
            data = response.json()
            if isinstance(data, dict):
                call.observe(data.get("usage"), data.get("request_id"))
        except (requests.RequestException, TimeoutError) as exc:
            raise RerankError(
                f"重排序接口调用失败：{exc}"
            )from exc
        except ValueError as exc:
            raise RerankError(
                "重排序接口返回了无效 JSON"
            ) from exc

        raw_results = data.get("results") if isinstance(data, dict) else None

        if not isinstance(raw_results,list):
            raise RerankError(
                "重排序结果缺少results"
            )

        results: list[RerankResult] = []
        seen_indices: set[int] = set()

        for item in raw_results:
            if not isinstance(item, dict):
                raise RerankError(
                    "重排序结果格式错误"
                )

            index = item.get("index")
            score = item.get("relevance_score")

            if(
                type(index) is not int
                or index < 0
                or index >= len(documents)
            ):
                raise RerankError(
                    f"重排序结果下标无效：{index}"
                )

            if index in seen_indices:
                raise RerankError(
                    f"重排序结果下标重复：{index}"
                )

            if not isinstance(score,(int, float)):
                raise RerankError(
                    "重排序结果缺少相关性分数"
                )

            seen_indices.add(index)

            results.append(
                RerankResult(
                    index=index,
                    relevance_score=float(score),
                )
            )

        if not results:
            raise RerankError(
                "重排序接口没有返回任何结果"
            )

        return results
