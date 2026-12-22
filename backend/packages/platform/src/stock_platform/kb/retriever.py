"""在线召回：pgvector 余弦 Top-K → rerank → 标度整数打分。

设计 `docs/architecture/2026-12-22-help-center-doc-rag-design.md` §3.4/§3.5。

- 只读公共数据（`platform.kb_*` 无 `user_id`/RLS），不按用户过滤。
- 任何不可用都返回 `status=degraded` + `missing[]`，不抛给对话层；无命中返回 `empty`。
- 分数一律 `int`（`*_bp`，0~10000），响应体不出现 float。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncSession

from stock_platform.config import Settings
from stock_platform.kb.siliconflow import KbError, SiliconFlowClient

MISSING_EMBEDDING_NOT_CONFIGURED = "EMBEDDING_NOT_CONFIGURED"
MISSING_VECTOR_EXTENSION = "VECTOR_EXTENSION_MISSING"
MISSING_INDEX_EMPTY = "INDEX_EMPTY"
MISSING_INDEX_STALE = "INDEX_STALE"
MISSING_RERANK_UNAVAILABLE = "RERANK_UNAVAILABLE"
#: 设计 §3.5 表外的实现补充：embedding 服务故障（非未配置），同样只降级不阻断。
MISSING_EMBEDDING_UNAVAILABLE = "EMBEDDING_UNAVAILABLE"

_QUERY_MAX_CHARS = 200
_RECALL_SQL = text(
    """
    SELECT c.id AS chunk_id, d.doc_path, d.doc_title, c.heading_path, c.chunk_index,
           c.content, 1 - (c.embedding <=> CAST(:qvec AS vector)) AS cosine_sim
    FROM platform.kb_chunk c
    JOIN platform.kb_document d ON d.id = c.document_id
    WHERE d.status = 'indexed' AND c.embedding IS NOT NULL
    ORDER BY c.embedding <=> CAST(:qvec AS vector)
    LIMIT :limit
    """
)
_CHUNK_TOTAL_SQL = text(
    """
    SELECT count(*) FROM platform.kb_chunk c
    JOIN platform.kb_document d ON d.id = c.document_id
    WHERE d.status = 'indexed' AND c.embedding IS NOT NULL
    """
)


@dataclass(frozen=True, slots=True)
class KbHit:
    chunk_id: uuid.UUID
    doc_path: str
    doc_title: str
    heading_path: str
    chunk_index: int
    content: str
    similarity_bp: int
    score_bp: int


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    status: str
    hits: tuple[KbHit, ...]
    missing: tuple[str, ...]
    data_as_of: datetime | None
    rerank_used: bool


def _bp(value: float) -> int:
    return max(0, min(10_000, round(float(value) * 10_000)))


def _prepare_query(query: str) -> str:
    cleaned = " ".join(query.split()).strip(" \t\r\n，。！？、；：,.!?;:")
    return cleaned[:_QUERY_MAX_CHARS]


def _vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(str(value) for value in vector) + "]"


class KbRetriever:
    """一次检索的完整链路；`client` 可注入桩（测试不联网）。"""

    def __init__(
        self,
        session: AsyncSession,
        settings: Settings,
        *,
        client: SiliconFlowClient | None = None,
    ) -> None:
        self._session = session
        self._settings = settings
        self._client = client

    async def search(self, query: str, *, top_n: int) -> RetrievalResult:
        """检索入口；内部临时创建的 HTTP 客户端会在这里关闭，避免连接泄漏。"""
        owned = self._client is None
        if owned:
            self._client = SiliconFlowClient(self._settings)
        try:
            return await self._search(query, top_n=top_n)
        finally:
            if owned and self._client is not None:
                await self._client.aclose()
                self._client = None

    async def _search(self, query: str, *, top_n: int) -> RetrievalResult:
        if not await self._has_vector_extension():
            return RetrievalResult("degraded", (), (MISSING_VECTOR_EXTENSION,), None, False)
        data_as_of = await self._data_as_of()
        missing: list[str] = []
        if await self._latest_run_failed():
            missing.append(MISSING_INDEX_STALE)
        if not self._settings.siliconflow_api_key:
            return RetrievalResult(
                "degraded", (), (MISSING_EMBEDDING_NOT_CONFIGURED, *missing), data_as_of, False
            )

        prepared = _prepare_query(query)
        if not prepared:
            return RetrievalResult("empty", (), tuple(missing), data_as_of, False)

        try:
            vectors = await self._embedder().embed([prepared])
        except KbError:
            return RetrievalResult(
                "degraded", (), (MISSING_EMBEDDING_UNAVAILABLE, *missing), data_as_of, False
            )

        limit = max(1, min(self._settings.kb_top_k, 200))
        rows = (
            await self._session.execute(
                _RECALL_SQL, {"qvec": _vector_literal(vectors[0]), "limit": limit}
            )
        ).all()
        if not rows:
            total = int(await self._session.scalar(_CHUNK_TOTAL_SQL) or 0)
            if total == 0:
                missing.append(MISSING_INDEX_EMPTY)
            return RetrievalResult("empty", (), tuple(missing), data_as_of, False)

        rerank_used = False
        ranked: list[tuple[int, int]] | None = None
        try:
            hits = await self._embedder().rerank(
                prepared, [str(row.content) for row in rows], top_n=top_n
            )
            ranked = [(hit.index, hit.score_bp) for hit in hits]
            rerank_used = True
        except KbError:
            missing.append(MISSING_RERANK_UNAVAILABLE)

        built: list[KbHit] = []
        if ranked is not None:
            for index, score_bp in ranked:
                row = rows[index]
                if score_bp < self._settings.kb_rerank_min_score_bp:
                    continue
                built.append(self._build(row, score_bp=score_bp))
        else:
            for row in rows[:top_n]:
                built.append(self._build(row, score_bp=_bp(float(row.cosine_sim))))
        built = built[:top_n]
        if not built:
            return RetrievalResult("empty", (), tuple(missing), data_as_of, rerank_used)
        status = "degraded" if missing else "ok"
        return RetrievalResult(status, tuple(built), tuple(missing), data_as_of, rerank_used)

    def _embedder(self) -> SiliconFlowClient:
        assert self._client is not None
        return self._client

    def _build(self, row: Row[Any], *, score_bp: int) -> KbHit:
        return KbHit(
            chunk_id=row.chunk_id,
            doc_path=row.doc_path,
            doc_title=row.doc_title,
            heading_path=row.heading_path,
            chunk_index=int(row.chunk_index),
            content=str(row.content),
            similarity_bp=_bp(float(row.cosine_sim)),
            score_bp=score_bp,
        )

    async def _has_vector_extension(self) -> bool:
        return (
            await self._session.scalar(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
        ) is not None

    async def _latest_run_failed(self) -> bool:
        status: str | None = await self._session.scalar(
            text("SELECT status FROM platform.kb_ingest_run ORDER BY started_at DESC LIMIT 1")
        )
        return status == "failed"

    async def _data_as_of(self) -> datetime | None:
        value = await self._session.scalar(
            text("SELECT max(finished_at) FROM platform.kb_ingest_run WHERE status = 'ok'")
        )
        return value if isinstance(value, datetime) else None
