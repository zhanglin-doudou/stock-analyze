"""`docs_search` 在线检索验收（T-HC-06）：三态 / 降级 / 排序 / 引用。

需要真实 Postgres（`make db-up` + `STOCK_DB_PORT=5433`）；embedding 与 rerank 用桩。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from stock_contracts.clock import SystemClock
from stock_platform.config import Settings
from stock_platform.kb.indexer import index_docs
from stock_platform.kb.retriever import (
    KbRetriever,
    RetrievalResult,
    _prepare_query,
)
from stock_platform.kb.siliconflow import KbRerankUnavailableError, RerankHit
from stock_review.application.chat import kb
from stock_review.application.chat._common import ToolContext

pytestmark = pytest.mark.integration

_QUERY = "账单导入第三步怎么选类型"
_DIM = 1024


class _IndexEmbedder:
    """含「类型」的文本吃到第一维，其余吃到第二维（朴素余弦金标可手算）。"""

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = []
        for item in texts:
            vector = [0.0] * _DIM
            vector[0 if "类型" in item else 1] = 1.0
            vectors.append(vector)
        return vectors


class _RetrievalClient:
    def __init__(self, *, rerank_fails: bool = False) -> None:
        self._rerank_fails = rerank_fails
        self.rerank_calls = 0

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [[1.0] + [0.0] * (_DIM - 1) for _ in texts]

    async def rerank(self, query: str, documents: Sequence[str], *, top_n: int) -> list[RerankHit]:
        self.rerank_calls += 1
        if self._rerank_fails:
            raise KbRerankUnavailableError("rerank down")
        hits = [
            RerankHit(index=index, score_bp=9000 if "类型" in doc else 2000)
            for index, doc in enumerate(documents)
        ]
        hits.sort(key=lambda hit: -hit.score_bp)
        return hits[:top_n]


@pytest.fixture()
def docs_dir(tmp_path: Path) -> Path:
    root = tmp_path / "user-guide"
    root.mkdir()
    (root / "import.md").write_text(
        "# 账单导入用户指南\n\n## 4.3 第 3 步：账单类型\n\n系统会把摘要相近的行归成类型。\n",
        encoding="utf-8",
    )
    (root / "strategy.md").write_text(
        "# 认知策略\n\n## 1. 概述\n\n规则覆盖表示人工修订后的规则。\n",
        encoding="utf-8",
    )
    return root


@pytest.fixture()
def kb_settings(settings: Settings, docs_dir: Path) -> Settings:
    return settings.model_copy(update={"kb_docs_dir": docs_dir, "siliconflow_api_key": "test-key"})


@pytest.fixture()
async def session(owner_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    factory = async_sessionmaker(owner_engine, expire_on_commit=False)
    async with factory() as db_session:
        yield db_session


async def _index(kb_settings: Settings) -> None:
    stats = await index_docs(kb_settings, client=_IndexEmbedder())
    assert stats.failed == 0


def _retriever(session: AsyncSession, kb_settings: Settings, client: object) -> KbRetriever:
    return KbRetriever(session, kb_settings, client=client)  # type: ignore[arg-type]


def _ctx(session: AsyncSession, kb_settings: Settings) -> ToolContext:
    return ToolContext(
        session=session,
        user_id=uuid.uuid4(),
        clock=SystemClock(),
        market_data=None,  # type: ignore[arg-type]
        sector_data=None,  # type: ignore[arg-type]
        settings=kb_settings,
    )


def test_prepare_query_strips_and_truncates() -> None:
    assert _prepare_query("  账单导入，怎么选？ ") == "账单导入，怎么选"
    assert len(_prepare_query("问" * 500)) == 200


async def test_search_hits_with_rerank_threshold(
    session: AsyncSession, kb_settings: Settings
) -> None:
    await _index(kb_settings)
    client = _RetrievalClient()
    result = await _retriever(session, kb_settings, client).search(_QUERY, top_n=5)
    assert result.status == "ok"
    assert result.rerank_used is True
    assert result.missing == ()
    assert len(result.hits) == 1
    hit = result.hits[0]
    assert hit.heading_path.endswith("4.3 第 3 步：账单类型")
    assert hit.score_bp == 9000
    assert isinstance(hit.score_bp, int) and isinstance(hit.similarity_bp, int)
    assert hit.similarity_bp > 9000


async def test_handler_builds_tool_result_with_citations(
    session: AsyncSession, kb_settings: Settings
) -> None:
    await _index(kb_settings)
    ctx = _ctx(session, kb_settings)
    result = await kb.run(
        ctx,
        {"query": _QUERY, "top_n": 5},
        prefix="c1_",
        retriever=_retriever(session, kb_settings, _RetrievalClient()),
    )
    assert result.status.value == "ok"
    assert result.data["status"] == "ok"
    assert result.data["hit_count"] == 1
    assert result.data["query_chars"] == len(_QUERY)
    first = result.data["hits"][0]
    assert first["doc_path"].endswith("import.md")
    assert first["snippet"].startswith("系统会把摘要相近的行归成类型")
    assert result.data["citations"][0]["number"] == 1
    assert result.citations[0].citation_id == "c1_1"
    assert "4.3 第 3 步：账单类型" in result.citations[0].value_display
    assert result.data_as_of is not None


async def test_handler_truncates_snippet(session: AsyncSession, kb_settings: Settings) -> None:
    long_body = "类型说明。" + "字" * 600
    (kb_settings.kb_docs_dir / "import.md").write_text(
        f"# 账单导入用户指南\n\n## 4.3 第 3 步：账单类型\n\n{long_body}\n", encoding="utf-8"
    )
    await _index(kb_settings)
    result = await kb.run(
        _ctx(session, kb_settings),
        {"query": _QUERY},
        prefix="c1_",
        retriever=_retriever(session, kb_settings, _RetrievalClient()),
    )
    snippet = result.data["hits"][0]["snippet"]
    assert len(snippet) == 401
    assert snippet.endswith("…")


async def test_missing_key_degrades_without_http(
    session: AsyncSession, kb_settings: Settings
) -> None:
    await _index(kb_settings)
    no_key = kb_settings.model_copy(update={"siliconflow_api_key": ""})
    result = await kb.run(
        _ctx(session, no_key),
        {"query": _QUERY},
        prefix="c1_",
        retriever=_retriever(session, no_key, _RetrievalClient()),
    )
    assert result.data["status"] == "degraded"
    assert result.data["missing"] == ["EMBEDDING_NOT_CONFIGURED"]
    assert result.status.value == "degraded"
    assert [entry.code for entry in result.missing] == ["EMBEDDING_NOT_CONFIGURED"]


async def test_empty_index_returns_empty(session: AsyncSession, kb_settings: Settings) -> None:
    result = await kb.run(
        _ctx(session, kb_settings),
        {"query": _QUERY},
        prefix="c1_",
        retriever=_retriever(session, kb_settings, _RetrievalClient()),
    )
    assert result.data["status"] == "empty"
    assert result.data["hit_count"] == 0
    assert result.data["missing"] == ["INDEX_EMPTY"]
    assert result.citations == ()


async def test_rerank_failure_falls_back_to_vector_order(
    session: AsyncSession, kb_settings: Settings
) -> None:
    await _index(kb_settings)
    client = _RetrievalClient(rerank_fails=True)
    result = await _retriever(session, kb_settings, client).search(_QUERY, top_n=5)
    assert result.status == "degraded"
    assert result.rerank_used is False
    assert "RERANK_UNAVAILABLE" in result.missing
    assert [hit.doc_path.endswith("import.md") for hit in result.hits] == [True, False]
    assert all(hit.score_bp == hit.similarity_bp for hit in result.hits)


async def test_stale_index_is_reported(session: AsyncSession, kb_settings: Settings) -> None:
    await _index(kb_settings)
    await session.execute(
        text(
            "INSERT INTO platform.kb_ingest_run (id, started_at, finished_at, status) "
            "VALUES (:id, now(), now(), 'failed')"
        ),
        {"id": uuid.uuid4()},
    )
    await session.commit()
    result = await _retriever(session, kb_settings, _RetrievalClient()).search(_QUERY, top_n=5)
    assert "INDEX_STALE" in result.missing
    assert result.status == "degraded"
    assert result.data_as_of is not None


async def test_missing_vector_extension_degrades(
    session: AsyncSession, kb_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    retriever = _retriever(session, kb_settings, _RetrievalClient())

    async def _missing() -> bool:
        return False

    monkeypatch.setattr(retriever, "_has_vector_extension", _missing)
    result: RetrievalResult = await retriever.search(_QUERY, top_n=5)
    assert result.status == "degraded"
    assert result.missing == ("VECTOR_EXTENSION_MISSING",)
    assert result.hits == ()
