"""`platform.kb_*` 帮助文档索引仓储（公共数据：**无 `user_id`、无 RLS**）。

设计 `docs/architecture/2026-12-22-help-center-doc-rag-design.md` §5.1/§6。

帮助文档是仓库内的公共静态内容，不含任何用户数据，因此这里的方法**不收 `user_id`**
——显式例外，与 `SectorRepository`（`market.*` 公共缓存）同类。仓储只做读写，
不做切片/打分/回答措辞；`embedding` 是模型输出的稠密向量，不是金额/比率。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from stock_platform.models import KbChunk, KbDocument, KbIngestRun


@dataclass(frozen=True, slots=True)
class KbChunkInput:
    """待写入的切片（embedding 为 None 表示未向量化）。"""

    chunk_index: int
    heading_path: str
    content: str
    content_sha256: str
    char_len: int
    embedding: Sequence[float] | None = None


class KbRepository:
    __slots__ = ("_session",)

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ── 文档 ────────────────────────────────────────────
    async def list_documents(self) -> list[KbDocument]:
        stmt = select(KbDocument).order_by(KbDocument.doc_path)
        return list((await self._session.scalars(stmt)).all())

    async def get_document(self, doc_path: str) -> KbDocument | None:
        return await self._session.scalar(select(KbDocument).where(KbDocument.doc_path == doc_path))

    async def replace_document(
        self,
        *,
        doc_path: str,
        doc_title: str,
        checksum: str,
        size_bytes: int,
        chunks: Sequence[KbChunkInput],
        indexed_at: datetime,
        embedding_model: str | None,
    ) -> KbDocument:
        """整文档替换：upsert 文档行 + 删旧切片 + 写新切片（调用方负责事务边界）。"""
        document = await self.get_document(doc_path)
        if document is None:
            document = KbDocument(id=uuid.uuid4(), doc_path=doc_path)
            self._session.add(document)
        document.doc_title = doc_title
        document.checksum = checksum
        document.size_bytes = size_bytes
        document.chunk_count = len(chunks)
        document.status = "indexed"
        document.error_code = None
        document.last_error = None
        document.indexed_at = indexed_at
        await self._session.flush()

        await self._session.execute(delete(KbChunk).where(KbChunk.document_id == document.id))
        for item in chunks:
            self._session.add(
                KbChunk(
                    id=uuid.uuid4(),
                    document_id=document.id,
                    chunk_index=item.chunk_index,
                    heading_path=item.heading_path,
                    content=item.content,
                    content_sha256=item.content_sha256,
                    char_len=item.char_len,
                    embedding=list(item.embedding) if item.embedding is not None else None,
                    embedding_model=embedding_model,
                    embedded_at=indexed_at if item.embedding is not None else None,
                )
            )
        await self._session.flush()
        return document

    async def mark_document_failed(
        self,
        *,
        doc_path: str,
        doc_title: str,
        checksum: str,
        size_bytes: int,
        error_code: str,
        last_error: str,
    ) -> KbDocument:
        """标记文档索引失败；保留旧切片（旧索引仍可检索，设计 §9）。"""
        document = await self.get_document(doc_path)
        if document is None:
            document = KbDocument(id=uuid.uuid4(), doc_path=doc_path)
            self._session.add(document)
        document.doc_title = doc_title
        document.checksum = checksum
        document.size_bytes = size_bytes
        document.status = "failed"
        document.error_code = error_code
        document.last_error = last_error[:1000]
        await self._session.flush()
        return document

    async def mark_missing(self, doc_paths: Sequence[str]) -> int:
        """盘上已消失的文档：置 `status='missing'` 并删其切片。返回受影响文档数。"""
        if not doc_paths:
            return 0
        rows = (
            await self._session.scalars(
                select(KbDocument).where(KbDocument.doc_path.in_(list(doc_paths)))
            )
        ).all()
        for document in rows:
            document.status = "missing"
            document.chunk_count = 0
            await self._session.execute(delete(KbChunk).where(KbChunk.document_id == document.id))
        await self._session.flush()
        return len(rows)

    # ── 切片 ────────────────────────────────────────────
    async def list_chunks(self, document_id: uuid.UUID) -> list[KbChunk]:
        stmt = (
            select(KbChunk).where(KbChunk.document_id == document_id).order_by(KbChunk.chunk_index)
        )
        return list((await self._session.scalars(stmt)).all())

    async def get_embeddings_by_sha(
        self, content_shas: Sequence[str], *, embedding_model: str
    ) -> dict[str, list[float]]:
        """同 `content_sha256` 的既有向量（文档内/跨文档复用，避免重复调用 embedding）。"""
        if not content_shas:
            return {}
        stmt = select(KbChunk.content_sha256, KbChunk.embedding).where(
            KbChunk.content_sha256.in_(list(content_shas)),
            KbChunk.embedding.is_not(None),
            KbChunk.embedding_model == embedding_model,
        )
        rows = (await self._session.execute(stmt)).all()
        out: dict[str, list[float]] = {}
        for sha, vector in rows:
            if vector is not None and sha not in out:
                out[sha] = list(vector)
        return out

    # ── 索引执行记录 ────────────────────────────────────
    async def start_run(self, run_id: uuid.UUID, *, started_at: datetime) -> None:
        self._session.add(KbIngestRun(id=run_id, started_at=started_at, status="running"))
        await self._session.flush()

    async def finish_run(
        self,
        run_id: uuid.UUID,
        *,
        finished_at: datetime,
        status: str,
        files_total: int,
        files_new: int,
        files_updated: int,
        files_deleted: int,
        files_skipped: int,
        files_failed: int,
        chunks_written: int,
        embed_calls: int,
        error: str | None = None,
    ) -> None:
        run = await self._session.get(KbIngestRun, run_id)
        if run is None:
            return
        run.finished_at = finished_at
        run.status = status
        run.files_total = files_total
        run.files_new = files_new
        run.files_updated = files_updated
        run.files_deleted = files_deleted
        run.files_skipped = files_skipped
        run.files_failed = files_failed
        run.chunks_written = chunks_written
        run.embed_calls = embed_calls
        run.error = error[:1000] if error else None
        await self._session.flush()

    async def latest_successful_run(self) -> KbIngestRun | None:
        stmt = (
            select(KbIngestRun)
            .where(KbIngestRun.status == "ok")
            .order_by(KbIngestRun.finished_at.desc())
            .limit(1)
        )
        return await self._session.scalar(stmt)

    async def latest_run(self) -> KbIngestRun | None:
        stmt = select(KbIngestRun).order_by(KbIngestRun.started_at.desc()).limit(1)
        return await self._session.scalar(stmt)
