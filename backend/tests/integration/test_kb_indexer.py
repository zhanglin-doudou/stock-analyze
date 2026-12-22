"""离线索引链集成验收（T-HC-05；AC-01/02/03/04 + 失败与单飞）。

需要真实 Postgres（`make db-up` + `STOCK_DB_PORT=5433`，迁移已到 0039）。
embedding 用桩，不外呼网络。
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from stock_platform.config import Settings
from stock_platform.kb.indexer import (
    DocsDirError,
    IndexLockedError,
    IndexNotConfiguredError,
    index_docs,
)
from stock_platform.kb.siliconflow import KbEmbeddingError

pytestmark = pytest.mark.integration

_DIM = 1024
_VECTOR = [0.01] * _DIM


class _StubEmbedder:
    def __init__(self, *, fail: bool = False) -> None:
        self.texts: list[str] = []
        self.batches: list[int] = []
        self._fail = fail

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if self._fail:
            raise KbEmbeddingError("stub embedding failure")
        self.texts.extend(texts)
        self.batches.append(len(texts))
        return [_VECTOR for _ in texts]


def _write(path: Path, title: str, body: str) -> None:
    path.write_text(f"# {title}\n\n## 1. 小节\n\n{body}\n", encoding="utf-8")


@pytest.fixture()
def docs_dir(tmp_path: Path) -> Path:
    root = tmp_path / "user-guide"
    root.mkdir()
    _write(root / "a.md", "文档甲", "甲" * 120)
    _write(root / "b.md", "文档乙", "乙" * 120)
    return root


@pytest.fixture()
def kb_settings(settings: Settings, docs_dir: Path) -> Settings:
    return settings.model_copy(
        update={
            "kb_docs_dir": docs_dir,
            "siliconflow_api_key": "test-key",
            "kb_embed_batch": 2,
        }
    )


async def _count(engine: AsyncEngine, sql: str) -> int:
    async with engine.connect() as conn:
        return int(await conn.scalar(text(sql)) or 0)


async def test_first_run_indexes_all_documents(
    kb_settings: Settings, owner_engine: AsyncEngine
) -> None:
    """AC-01：文档数 = md 文件数，切片全部带 1024 维向量。"""
    stub = _StubEmbedder()
    stats = await index_docs(kb_settings, client=stub)
    assert (stats.new, stats.updated, stats.deleted, stats.skipped, stats.failed) == (
        2,
        0,
        0,
        0,
        0,
    )
    assert stats.chunks_written == 2
    assert await _count(owner_engine, "SELECT count(*) FROM platform.kb_document") == 2
    assert await _count(owner_engine, "SELECT count(*) FROM platform.kb_chunk") == 2
    assert (
        await _count(
            owner_engine,
            "SELECT count(*) FROM platform.kb_chunk "
            "WHERE embedding IS NOT NULL AND vector_dims(embedding) = 1024",
        )
        == 2
    )


async def test_second_run_is_idempotent(kb_settings: Settings, owner_engine: AsyncEngine) -> None:
    """AC-02：不改文件再跑，new/updated/deleted 全 0，切片与 embedded_at 不变。"""
    await index_docs(kb_settings, client=_StubEmbedder())
    async with owner_engine.connect() as conn:
        before = (
            await conn.execute(
                text(
                    "SELECT string_agg(id::text || ':' || coalesce(embedded_at::text, ''), ',' "
                    "ORDER BY id) FROM platform.kb_chunk"
                )
            )
        ).scalar()

    stub = _StubEmbedder()
    stats = await index_docs(kb_settings, client=stub)
    assert (stats.new, stats.updated, stats.deleted, stats.skipped) == (0, 0, 0, 2)
    assert stub.texts == []
    async with owner_engine.connect() as conn:
        after = (
            await conn.execute(
                text(
                    "SELECT string_agg(id::text || ':' || coalesce(embedded_at::text, ''), ',' "
                    "ORDER BY id) FROM platform.kb_chunk"
                )
            )
        ).scalar()
    assert before == after


async def test_update_rewrites_only_changed_document(
    kb_settings: Settings, owner_engine: AsyncEngine
) -> None:
    """AC-03：只改一个文档，仅该文档重写，且只对变化切片调用 embedding。"""
    docs_dir = kb_settings.kb_docs_dir
    await index_docs(kb_settings, client=_StubEmbedder())
    async with owner_engine.connect() as conn:
        b_before = (
            await conn.execute(
                text(
                    "SELECT string_agg(c.id::text || ':' || coalesce(c.embedded_at::text, ''), ',' "
                    "ORDER BY c.id) FROM platform.kb_chunk c "
                    "JOIN platform.kb_document d ON d.id = c.document_id "
                    "WHERE d.doc_path = 'b.md'"
                )
            )
        ).scalar()
    _write(docs_dir / "a.md", "文档甲", "甲" * 80 + "改")

    stub = _StubEmbedder()
    stats = await index_docs(kb_settings, client=stub)
    assert (stats.new, stats.updated, stats.skipped) == (0, 1, 1)
    assert len(stub.texts) == 1
    assert "改" in stub.texts[0]
    async with owner_engine.connect() as conn:
        b_after = (
            await conn.execute(
                text(
                    "SELECT string_agg(c.id::text || ':' || coalesce(c.embedded_at::text, ''), ',' "
                    "ORDER BY c.id) FROM platform.kb_chunk c "
                    "JOIN platform.kb_document d ON d.id = c.document_id "
                    "WHERE d.doc_path = 'b.md'"
                )
            )
        ).scalar()
    assert b_before == b_after


async def test_delete_marks_missing_and_drops_chunks(
    kb_settings: Settings, owner_engine: AsyncEngine
) -> None:
    """AC-04：删除 md 后文档 status=missing 且切片清空。"""
    docs_dir = kb_settings.kb_docs_dir
    await index_docs(kb_settings, client=_StubEmbedder())
    (docs_dir / "b.md").unlink()

    stats = await index_docs(kb_settings, client=_StubEmbedder())
    assert stats.deleted == 1
    async with owner_engine.connect() as conn:
        status = (
            await conn.execute(
                text("SELECT status FROM platform.kb_document WHERE doc_path = 'b.md'")
            )
        ).scalar()
        chunks = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM platform.kb_chunk c "
                    "JOIN platform.kb_document d ON d.id = c.document_id "
                    "WHERE d.doc_path = 'b.md'"
                )
            )
        ).scalar()
    assert status == "missing"
    assert chunks == 0


async def test_dry_run_never_writes_or_calls_embedding(
    kb_settings: Settings, owner_engine: AsyncEngine
) -> None:
    stub = _StubEmbedder(fail=True)  # 被调用即失败
    stats = await index_docs(kb_settings, client=stub, dry_run=True)
    assert (stats.new, stats.updated) == (2, 0)
    assert stats.details
    assert await _count(owner_engine, "SELECT count(*) FROM platform.kb_document") == 0


async def test_dry_run_reports_deletion_without_writing(
    kb_settings: Settings, owner_engine: AsyncEngine
) -> None:
    docs_dir = kb_settings.kb_docs_dir
    await index_docs(kb_settings, client=_StubEmbedder())
    (docs_dir / "b.md").unlink()

    stats = await index_docs(kb_settings, client=_StubEmbedder(), dry_run=True)
    assert stats.deleted == 1
    assert any(line.startswith("deleted ") for line in stats.details)
    assert await _count(owner_engine, "SELECT count(*) FROM platform.kb_document") == 2


async def test_empty_document_marks_failed(
    kb_settings: Settings, owner_engine: AsyncEngine
) -> None:
    docs_dir = kb_settings.kb_docs_dir
    (docs_dir / "b.md").write_text("   \n\n", encoding="utf-8")
    stats = await index_docs(kb_settings, client=_StubEmbedder())
    assert stats.new == 1 and stats.failed == 1
    async with owner_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT status, error_code FROM platform.kb_document WHERE doc_path = 'b.md'")
            )
        ).first()
    assert row is not None
    assert tuple(row) == ("failed", "EMPTY_DOCUMENT")


async def test_embed_failure_keeps_old_chunks(
    kb_settings: Settings, owner_engine: AsyncEngine
) -> None:
    docs_dir = kb_settings.kb_docs_dir
    await index_docs(kb_settings, client=_StubEmbedder())
    async with owner_engine.connect() as conn:
        old_content = (
            await conn.execute(
                text(
                    "SELECT c.content FROM platform.kb_chunk c "
                    "JOIN platform.kb_document d ON d.id = c.document_id "
                    "WHERE d.doc_path = 'a.md'"
                )
            )
        ).scalar()
    _write(docs_dir / "a.md", "文档甲", "新" * 120)

    stats = await index_docs(kb_settings, client=_StubEmbedder(fail=True))
    assert stats.failed == 1
    async with owner_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT status, error_code FROM platform.kb_document WHERE doc_path = 'a.md'")
            )
        ).first()
        content = (
            await conn.execute(
                text(
                    "SELECT c.content FROM platform.kb_chunk c "
                    "JOIN platform.kb_document d ON d.id = c.document_id "
                    "WHERE d.doc_path = 'a.md'"
                )
            )
        ).scalar()
    assert row is not None and tuple(row) == ("failed", "EMBED_FAILED")
    assert content == old_content


async def test_advisory_lock_conflict_exits_3(
    kb_settings: Settings, owner_engine: AsyncEngine
) -> None:
    async with owner_engine.connect() as conn:
        await conn.execute(text("SELECT pg_try_advisory_lock(hashtext('kb_index_docs'))"))
        with pytest.raises(IndexLockedError) as excinfo:
            await index_docs(kb_settings, client=_StubEmbedder())
        await conn.execute(text("SELECT pg_advisory_unlock(hashtext('kb_index_docs'))"))
    assert excinfo.value.exit_code == 3


async def test_missing_key_requires_config_but_dry_run_ok(kb_settings: Settings) -> None:
    no_key = kb_settings.model_copy(update={"siliconflow_api_key": ""})
    with pytest.raises(IndexNotConfiguredError) as excinfo:
        await index_docs(no_key, client=_StubEmbedder())
    assert excinfo.value.exit_code == 4
    stats = await index_docs(no_key, client=_StubEmbedder(fail=True), dry_run=True)
    assert stats.new == 2


async def test_path_outside_docs_root_rejected(kb_settings: Settings) -> None:
    with pytest.raises(DocsDirError) as excinfo:
        await index_docs(kb_settings, client=_StubEmbedder(), path="../etc")
    assert excinfo.value.exit_code == 2


async def test_dry_run_records_no_ingest_run(
    kb_settings: Settings, owner_engine: AsyncEngine
) -> None:
    """dry-run 仍是只读：不写 kb_ingest_run，也不做任何外部调用。"""
    await index_docs(kb_settings, client=_StubEmbedder(), dry_run=True)
    assert await _count(owner_engine, "SELECT count(*) FROM platform.kb_ingest_run") == 0
