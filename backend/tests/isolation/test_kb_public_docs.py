"""帮助文档是公共数据：A/B 账号收到同一结果，且仓储层无 `user_id` 参数。

设计 `docs/architecture/2026-12-22-help-center-doc-rag-design.md` §3.6/AC-10。
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from stock_contracts.clock import SystemClock
from stock_platform.config import Settings
from stock_platform.kb.indexer import index_docs
from stock_platform.kb.retriever import KbRetriever
from stock_platform.kb.siliconflow import RerankHit
from stock_platform.repositories.kb import KbRepository
from stock_review.application.chat import kb
from stock_review.application.chat._common import ToolContext

pytestmark = [pytest.mark.isolation, pytest.mark.integration]

_DIM = 1024


class _Embedder:
    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [[1.0] + [0.0] * (_DIM - 1) for _ in texts]

    async def rerank(self, query: str, documents: Sequence[str], *, top_n: int) -> list[RerankHit]:
        return [
            RerankHit(index=index, score_bp=9000) for index in range(min(top_n, len(documents)))
        ]


@pytest.fixture()
def docs_dir(tmp_path: Path) -> Path:
    root = tmp_path / "user-guide"
    root.mkdir()
    (root / "guide.md").write_text(
        "# 账单导入用户指南\n\n## 4.3 第 3 步：账单类型\n\n系统会把摘要相近的行归成类型。\n",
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


def _ctx(session: AsyncSession, settings: Settings, user_id: uuid.UUID) -> ToolContext:
    return ToolContext(
        session=session,
        user_id=user_id,
        clock=SystemClock(),
        market_data=None,  # type: ignore[arg-type]
        sector_data=None,  # type: ignore[arg-type]
        settings=settings,
    )


async def test_same_help_docs_for_two_users(session: AsyncSession, kb_settings: Settings) -> None:
    await index_docs(kb_settings, client=_Embedder())
    retriever = KbRetriever(session, kb_settings, client=_Embedder())  # type: ignore[arg-type]
    args = {"query": "账单导入第三步怎么选类型"}

    result_a = await kb.run(
        _ctx(session, kb_settings, uuid.uuid4()), args, prefix="c1_", retriever=retriever
    )
    result_b = await kb.run(
        _ctx(session, kb_settings, uuid.uuid4()), args, prefix="c1_", retriever=retriever
    )
    assert result_a.data == result_b.data
    assert result_a.citations == result_b.citations
    assert result_a.data["hit_count"] == 1


def test_kb_repository_methods_take_no_user_id() -> None:
    """公共缓存例外：`KbRepository` 所有方法都不得出现 `user_id` 参数。"""
    for name, member in inspect.getmembers(KbRepository, inspect.isfunction):
        assert "user_id" not in inspect.signature(member).parameters, name
