"""帮助文档检索的外呼客户端（embedding / rerank，SiliconFlow OpenAI 兼容接口）。

设计 `docs/architecture/2026-12-22-help-center-doc-rag-design.md` §3.4/§5.2。

约束：
- key 只在本模块读取，**禁止打印、禁止写日志/异常文本**；缺失抛
  `KbNotConfiguredError`，由调用侧降级为 `EMBEDDING_NOT_CONFIGURED`。
- embedding **fail-closed**：条数或维度不符立即抛错，不返回部分结果。
- rerank 失败（超时/5xx/429/坏响应）抛 `KbRerankUnavailableError`，调用侧回退向量分。
- 仅传输层失败与 429/5xx 重试（`KB_MAX_RETRIES`）；其余 4xx 不重试。
- 连续 3 次 429/403 熔断，整批快速失败（避免被上游风控拖死）。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from stock_platform.config import Settings

#: 连续 429/403 达到该次数后熔断（设计 §5.2）。
_BREAKER_THRESHOLD = 3
#: 传输层重试退避基数（秒）；第 n 次重试等待 `_BACKOFF_BASE * 2**n`。
_BACKOFF_BASE = 0.5
#: rerank 单篇文档送入模型前的字符上限（设计 §3.4：每篇截断 2000 字符）。
_RERANK_DOC_MAX_CHARS = 2000


class KbError(Exception):
    """帮助文档检索基础异常。"""


class KbNotConfiguredError(KbError):
    """未配置 `SILICONFLOW_API_KEY`。"""


class KbEmbeddingError(KbError):
    """embedding 调用失败（fail-closed）。"""


class KbCircuitOpenError(KbEmbeddingError):
    """连续 429/403 触发熔断。"""


class KbRerankUnavailableError(KbError):
    """rerank 不可用（可降级为纯向量分）。"""


@dataclass(frozen=True, slots=True)
class RerankHit:
    """重排结果：`score_bp` 是标度整数（0~10000），平台层不出 float 分数。"""

    index: int
    score_bp: int


class _RateLimiter:
    """最小令牌桶：保证请求起始间隔 ≥ `1 / rate_per_second`。"""

    def __init__(self, rate_per_second: float) -> None:
        self._interval = 1.0 / rate_per_second
        self._lock = asyncio.Lock()
        self._next_at = 0.0

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            if self._next_at > now:
                await asyncio.sleep(self._next_at - now)
                now = time.monotonic()
            self._next_at = now + self._interval


class SiliconFlowClient:
    """SiliconFlow embedding / rerank 客户端（可注入 `httpx.AsyncClient` 便于测试）。"""

    def __init__(self, settings: Settings, *, http: httpx.AsyncClient | None = None) -> None:
        self._settings = settings
        self._http = http or httpx.AsyncClient(timeout=settings.kb_http_timeout_s)
        self._limiter = _RateLimiter(settings.kb_rate_limit_per_second)
        self._throttle_failures = 0

    async def aclose(self) -> None:
        await self._http.aclose()

    # ── 对外 ────────────────────────────────────────────
    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """批量向量化；返回顺序与入参一致，维度/条数不符即失败。"""
        if not texts:
            return []
        self._require_key()
        batch_size = self._settings.kb_embed_batch
        vectors: list[list[float]] = []
        for start in range(0, len(texts), batch_size):
            batch = list(texts[start : start + batch_size])
            body = await self._post(
                "embeddings",
                {
                    "model": self._settings.kb_embedding_model,
                    "input": batch,
                    "encoding_format": "float",
                },
                error_cls=KbEmbeddingError,
            )
            vectors.extend(
                _parse_embeddings(body, expected=len(batch), dim=self._settings.kb_embedding_dim)
            )
        return vectors

    async def rerank(self, query: str, documents: Sequence[str], *, top_n: int) -> list[RerankHit]:
        """重排并按分数降序返回前 `top_n` 条；失败抛可降级异常。"""
        if not documents:
            return []
        self._require_key()
        body = await self._post(
            "rerank",
            {
                "model": self._settings.kb_rerank_model,
                "query": query,
                "documents": [doc[:_RERANK_DOC_MAX_CHARS] for doc in documents],
                "top_n": top_n,
            },
            error_cls=KbRerankUnavailableError,
        )
        results = body.get("results")
        if not isinstance(results, list):
            raise KbRerankUnavailableError("rerank 响应缺少 results 列表")
        hits: list[RerankHit] = []
        for item in results:
            if not isinstance(item, dict):
                raise KbRerankUnavailableError("rerank 结果项格式非法")
            index = item.get("index")
            if not isinstance(index, int) or not 0 <= index < len(documents):
                raise KbRerankUnavailableError("rerank 返回越界 index")
            hits.append(RerankHit(index=index, score_bp=_score_to_bp(item.get("relevance_score"))))
        hits.sort(key=lambda hit: (-hit.score_bp, hit.index))
        return hits[:top_n]

    # ── 内部 ────────────────────────────────────────────
    def _require_key(self) -> None:
        if not self._settings.siliconflow_api_key:
            raise KbNotConfiguredError("SILICONFLOW_API_KEY 未配置，帮助文档检索暂不可用")

    async def _post(
        self, path: str, payload: dict[str, Any], *, error_cls: type[KbError]
    ) -> dict[str, Any]:
        url = f"{self._settings.siliconflow_base_url.rstrip('/')}/{path}"
        headers = {"Authorization": f"Bearer {self._settings.siliconflow_api_key}"}
        attempts = self._settings.kb_max_retries + 1
        for attempt in range(attempts):
            if self._throttle_failures >= _BREAKER_THRESHOLD:
                raise KbCircuitOpenError("连续 429/403 触发熔断，本次索引/检索放弃")
            await self._limiter.acquire()
            try:
                response = await self._http.post(url, json=payload, headers=headers)
            except httpx.HTTPError as exc:
                if attempt + 1 < attempts:
                    await asyncio.sleep(_BACKOFF_BASE * (2**attempt))
                    continue
                raise error_cls("请求传输失败（已重试）") from exc
            status = response.status_code
            if status in (403, 429):
                self._throttle_failures += 1
                if self._throttle_failures >= _BREAKER_THRESHOLD:
                    raise KbCircuitOpenError("连续 429/403 触发熔断，本次索引/检索放弃")
                if attempt + 1 < attempts:
                    await asyncio.sleep(_BACKOFF_BASE * (2**attempt))
                    continue
                raise error_cls(f"上游限流/拒绝（HTTP {status}）")
            if status >= 500:
                if attempt + 1 < attempts:
                    await asyncio.sleep(_BACKOFF_BASE * (2**attempt))
                    continue
                raise error_cls(f"上游服务错误（HTTP {status}）")
            if status >= 400:
                raise error_cls(f"上游拒绝请求（HTTP {status}）")
            self._throttle_failures = 0
            try:
                body = response.json()
            except ValueError as exc:
                raise error_cls("上游响应不是合法 JSON") from exc
            if not isinstance(body, dict):
                raise error_cls("上游响应格式非法")
            return body
        raise error_cls("请求失败（重试耗尽）")


def _parse_embeddings(body: dict[str, Any], *, expected: int, dim: int) -> list[list[float]]:
    data = body.get("data")
    if not isinstance(data, list) or len(data) != expected:
        actual = len(data) if isinstance(data, list) else "非列表"
        raise KbEmbeddingError(f"embedding 条数不符：期望 {expected}，实际 {actual}")
    vectors: list[list[float]] = []
    for item in data:
        embedding = item.get("embedding") if isinstance(item, dict) else None
        if not isinstance(embedding, list) or len(embedding) != dim:
            raise KbEmbeddingError(f"embedding 维度不符：期望 {dim}")
        try:
            vectors.append([float(value) for value in embedding])
        except (TypeError, ValueError) as exc:
            raise KbEmbeddingError("embedding 含非数值分量") from exc
    return vectors


def _score_to_bp(raw: object) -> int:
    if not isinstance(raw, (int, float)) or isinstance(raw, bool):
        raise KbRerankUnavailableError("rerank 分数不是数值")
    bp = round(float(raw) * 10_000)
    return max(0, min(10_000, bp))
