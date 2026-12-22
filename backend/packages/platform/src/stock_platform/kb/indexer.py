"""离线索引链：扫描 `docs/user-guide/**/*.md` → 比对 checksum → 切片 → 向量化 → 落库。

设计 `docs/architecture/2026-12-22-help-center-doc-rag-design.md` §3.2/§5.4/§6。

- 单文档单事务：写失败只影响该文档，旧切片保留（`status=failed`，可重试）。
- 同 `content_sha256` 复用既有 embedding（文档内/跨文档），不改内容不重复外呼。
- 单飞：`pg_try_advisory_lock(hashtext('kb_index_docs'))`，拿不到直接失败（退出码 3）。
- `--dry-run` 只读库、不联网、不写库；盘上消失的文档置 `status='missing'` 并删切片。
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol

from sqlalchemy import text
from stock_contracts.clock import SystemClock
from stock_core.kb.chunking import Chunk, chunk_document
from stock_core.kb.normalize import checksum as text_checksum
from stock_core.kb.normalize import normalize

from stock_platform.config import REPO_ROOT, Settings
from stock_platform.db import Database
from stock_platform.kb.siliconflow import KbError, SiliconFlowClient
from stock_platform.repositories.kb import KbChunkInput, KbRepository

_LOCK_KEY = "kb_index_docs"
_HEADING_TITLE = ("# ",)


class EmbedClient(Protocol):
    """索引链只需要 embedding 能力（测试可注入桩）。"""

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class IndexDocsError(Exception):
    """索引链失败；`exit_code` 直接映射 CLI 退出码。"""

    exit_code: int = 6


class DocsDirError(IndexDocsError):
    exit_code = 2


class IndexLockedError(IndexDocsError):
    exit_code = 3


class IndexNotConfiguredError(IndexDocsError):
    exit_code = 4


class VectorExtensionMissingError(IndexDocsError):
    exit_code = 5


@dataclass(slots=True)
class IndexStats:
    files_total: int = 0
    new: int = 0
    updated: int = 0
    deleted: int = 0
    skipped: int = 0
    failed: int = 0
    chunks_written: int = 0
    embed_calls: int = 0
    #: dry-run 时的逐条计划（new/updated/deleted 明细）。
    details: list[str] = field(default_factory=list)

    def as_line(self) -> str:
        return (
            f"new={self.new} updated={self.updated} deleted={self.deleted} "
            f"skipped={self.skipped} failed={self.failed} "
            f"chunks={self.chunks_written} embed_calls={self.embed_calls}"
        )


def _resolve_target(root: Path, path: str | None) -> Path:
    if not root.is_dir():
        raise DocsDirError(f"KB_DOCS_DIR 不存在或不是目录：{root}")
    resolved_root = root.resolve()
    if path is None:
        return resolved_root
    target = (resolved_root / path).resolve()
    if not target.is_relative_to(resolved_root):
        raise DocsDirError(f"--path 必须位于 {resolved_root} 内：{path}")
    if not target.exists():
        raise DocsDirError(f"--path 指向的文件/目录不存在：{path}")
    return target


def _discover(target: Path, max_files: int | None) -> list[Path]:
    if target.is_file():
        if target.suffix.lower() != ".md":
            raise DocsDirError(f"--path 只接受 .md 文件：{target}")
        files = [target]
    else:
        files = sorted(target.rglob("*.md"))
    if max_files is not None:
        if max_files <= 0:
            raise DocsDirError("--max-files 必须为正整数")
        files = files[:max_files]
    return files


def _doc_path(file: Path) -> str:
    resolved = file.resolve()
    try:
        return resolved.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return resolved.name


def _extract_title(normalized: str, fallback: str) -> str:
    for line in normalized.split("\n"):
        if line.startswith(_HEADING_TITLE):
            title = line[2:].strip()
            if title:
                return title
    return fallback


async def _has_vector_extension(db: Database) -> bool:
    async with db.session(begin=False) as session:
        return (
            await session.scalar(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
            is not None
        )


async def _mark_failed(
    db: Database,
    *,
    doc_path: str,
    doc_title: str,
    checksum: str,
    size_bytes: int,
    error_code: str,
    last_error: str,
) -> None:
    async with db.session() as session:
        await KbRepository(session).mark_document_failed(
            doc_path=doc_path,
            doc_title=doc_title,
            checksum=checksum,
            size_bytes=size_bytes,
            error_code=error_code,
            last_error=last_error,
        )


async def _index_one(
    db: Database,
    client: EmbedClient,
    settings: Settings,
    file: Path,
    *,
    force: bool,
    indexed_at: datetime,
) -> tuple[str, int, int]:
    """处理单个文档；返回 `(kind, chunks_written, embed_calls)`。"""
    doc_path = _doc_path(file)
    try:
        raw = file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        await _mark_failed(
            db,
            doc_path=doc_path,
            doc_title=file.stem,
            checksum="",
            size_bytes=0,
            error_code="READ_FAILED",
            last_error=str(exc),
        )
        return ("failed", 0, 0)

    normalized = normalize(raw)
    size_bytes = len(raw.encode("utf-8"))
    checksum = text_checksum(raw)
    doc_title = _extract_title(normalized, file.stem)

    async with db.session(begin=False) as session:
        existing = await KbRepository(session).get_document(doc_path)
    if (
        existing is not None
        and not force
        and existing.checksum == checksum
        and existing.status == "indexed"
    ):
        return ("skipped", 0, 0)
    kind = "updated" if existing is not None else "new"

    chunks: tuple[Chunk, ...] = chunk_document(
        doc_title,
        normalized,
        max_chars=settings.kb_chunk_max_chars,
        min_chars=settings.kb_chunk_min_chars,
        overlap_chars=settings.kb_chunk_overlap_chars,
    )
    if not normalized.strip() or not chunks:
        await _mark_failed(
            db,
            doc_path=doc_path,
            doc_title=doc_title,
            checksum=checksum,
            size_bytes=size_bytes,
            error_code="EMPTY_DOCUMENT",
            last_error="归一化后为空，未产生切片",
        )
        return ("failed", 0, 0)

    shas = [chunk.content_sha256 for chunk in chunks]
    async with db.session(begin=False) as session:
        cached = await KbRepository(session).get_embeddings_by_sha(
            shas, embedding_model=settings.kb_embedding_model
        )
    pending = [chunk for chunk in chunks if chunk.content_sha256 not in cached]
    embed_calls = math.ceil(len(pending) / settings.kb_embed_batch) if pending else 0
    try:
        vectors = await client.embed([chunk.content for chunk in pending]) if pending else []
    except KbError as exc:
        await _mark_failed(
            db,
            doc_path=doc_path,
            doc_title=doc_title,
            checksum=checksum,
            size_bytes=size_bytes,
            error_code="EMBED_FAILED",
            last_error=str(exc),
        )
        return ("failed", 0, embed_calls)
    for chunk, vector in zip(pending, vectors, strict=True):
        cached[chunk.content_sha256] = vector

    inputs = [
        KbChunkInput(
            chunk_index=chunk.chunk_index,
            heading_path=chunk.heading_path,
            content=chunk.content,
            content_sha256=chunk.content_sha256,
            char_len=chunk.char_len,
            embedding=cached[chunk.content_sha256],
        )
        for chunk in chunks
    ]
    try:
        async with db.session() as session:
            await KbRepository(session).replace_document(
                doc_path=doc_path,
                doc_title=doc_title,
                checksum=checksum,
                size_bytes=size_bytes,
                chunks=inputs,
                indexed_at=indexed_at,
                embedding_model=settings.kb_embedding_model,
            )
    except Exception as exc:
        await _mark_failed(
            db,
            doc_path=doc_path,
            doc_title=doc_title,
            checksum=checksum,
            size_bytes=size_bytes,
            error_code="WRITE_FAILED",
            last_error=str(exc),
        )
        return ("failed", 0, embed_calls)
    return (kind, len(chunks), embed_calls)


def _count(kind: str, chunks: int, embed_calls: int, stats: IndexStats) -> None:
    if kind == "new":
        stats.new += 1
    elif kind == "updated":
        stats.updated += 1
    elif kind == "skipped":
        stats.skipped += 1
    else:
        stats.failed += 1
    stats.chunks_written += chunks
    stats.embed_calls += embed_calls


async def _dry_run(
    db: Database,
    settings: Settings,
    files: Sequence[Path],
    stats: IndexStats,
    *,
    force: bool,
    full_scan: bool,
) -> None:
    async with db.session(begin=False) as session:
        repo = KbRepository(session)
        existing = {doc.doc_path: doc for doc in await repo.list_documents()}
    for file in files:
        doc_path = _doc_path(file)
        try:
            raw = file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            stats.failed += 1
            stats.details.append(f"failed {doc_path}（读取失败）")
            continue
        normalized = normalize(raw)
        current = existing.get(doc_path)
        checksum = text_checksum(raw)
        if current is not None and not force and current.checksum == checksum:
            stats.skipped += 1
            stats.details.append(f"skipped {doc_path}")
            continue
        doc_title = _extract_title(normalized, file.stem)
        chunks = chunk_document(
            doc_title,
            normalized,
            max_chars=settings.kb_chunk_max_chars,
            min_chars=settings.kb_chunk_min_chars,
            overlap_chars=settings.kb_chunk_overlap_chars,
        )
        kind = "updated" if current is not None else "new"
        if not normalized.strip() or not chunks:
            stats.failed += 1
            stats.details.append(f"failed {doc_path}（归一化后为空）")
            continue
        _count(kind, len(chunks), 0, stats)
        stats.details.append(f"{kind} {doc_path}（{len(chunks)} 片）")

    if full_scan:
        discovered = {_doc_path(file) for file in files}
        for doc_path, doc in existing.items():
            if doc_path not in discovered and doc.status != "missing":
                stats.deleted += 1
                stats.details.append(f"deleted {doc_path}")


async def index_docs(
    settings: Settings,
    *,
    dry_run: bool = False,
    force: bool = False,
    path: str | None = None,
    max_files: int | None = None,
    client: EmbedClient | None = None,
    db: Database | None = None,
) -> IndexStats:
    """执行一次离线索引；异常经 `IndexDocsError.exit_code` 映射 CLI 退出码。"""
    root = settings.kb_docs_dir
    target = _resolve_target(root, path)
    files = _discover(target, max_files)
    if not dry_run and not settings.siliconflow_api_key:
        raise IndexNotConfiguredError(
            "SILICONFLOW_API_KEY 未配置，无法生成向量（--dry-run 不需要 key）"
        )

    database = db or Database(settings, role="app")
    own_db = db is None
    embedder = client or SiliconFlowClient(settings)
    stats = IndexStats(files_total=len(files))
    now = SystemClock().now()
    try:
        if not await _has_vector_extension(database):
            raise VectorExtensionMissingError(
                "数据库缺少 vector 扩展：请用 pgvector/pgvector:pg16 或执行 CREATE EXTENSION vector"
            )
        if dry_run:
            await _dry_run(
                database,
                settings,
                files,
                stats,
                force=force,
                full_scan=path is None and max_files is None,
            )
            return stats

        run_id = uuid.uuid4()
        async with database.session(begin=False) as lock_session:
            locked = await lock_session.scalar(
                text(f"SELECT pg_try_advisory_lock(hashtext('{_LOCK_KEY}'))")
            )
            if locked is not True:
                raise IndexLockedError("已有索引任务在跑（advisory lock 被占用）")
            try:
                async with database.session() as session:
                    await KbRepository(session).start_run(run_id, started_at=now)
                for file in files:
                    kind, chunks, embed_calls = await _index_one(
                        database, embedder, settings, file, force=force, indexed_at=now
                    )
                    _count(kind, chunks, embed_calls, stats)
                if path is None and max_files is None:
                    await _mark_deleted(database, {_doc_path(file) for file in files}, stats)
                async with database.session() as session:
                    await KbRepository(session).finish_run(
                        run_id,
                        finished_at=SystemClock().now(),
                        status="failed" if stats.failed else "ok",
                        files_total=stats.files_total,
                        files_new=stats.new,
                        files_updated=stats.updated,
                        files_deleted=stats.deleted,
                        files_skipped=stats.skipped,
                        files_failed=stats.failed,
                        chunks_written=stats.chunks_written,
                        embed_calls=stats.embed_calls,
                    )
            finally:
                await lock_session.execute(
                    text(f"SELECT pg_advisory_unlock(hashtext('{_LOCK_KEY}'))")
                )
        return stats
    finally:
        if own_db:
            await database.dispose()
        if client is None and isinstance(embedder, SiliconFlowClient):
            await embedder.aclose()


async def _mark_deleted(db: Database, discovered: set[str], stats: IndexStats) -> None:
    async with db.session(begin=False) as session:
        repo = KbRepository(session)
        stale = [
            doc.doc_path
            for doc in await repo.list_documents()
            if doc.doc_path not in discovered and doc.status != "missing"
        ]
    if not stale:
        return
    async with db.session() as session:
        stats.deleted += await KbRepository(session).mark_missing(stale)
