"""seed-full / seed-reset / seed-rebuild 真库冒烟（E2E / Playwright 基线）。

覆盖：
- 12 个月账单导入后：60 个已平仓回合/账号（盈利 30 + 亏损 30）+ 1 个持仓；
- 派生数据非空：round_fill / asset_daily / nav_daily / metric_result / trade_flag；
- 月报 succeeded + failed、聊天回放、hs300_tr 基准成分；
- seed-rebuild 可重复执行且行数稳定；seed-reset 清空业务数据并恢复 schema_version。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from stock_api import cli
from stock_api.version import SCHEMA_VERSION
from stock_platform.config import Settings

pytestmark = [pytest.mark.integration]

# 12 个月 × 5 只证券 × 3 个账号（含最后一笔持仓买入）
EXPECTED_TRADES = 363
EXPECTED_CLOSED = 180
EXPECTED_WINS = 90
EXPECTED_LOSSES = 90
EXPECTED_FILLS = 180
EXPECTED_ASSETS = 972
EXPECTED_NAVS = 144
EXPECTED_METRICS = 360
EXPECTED_FLAGS = 3624


async def _counts(conn: object) -> dict[str, int]:
    result: dict[str, int] = {}
    queries = {
        "trades": "select count(*) from ledger.trade where deleted_at is null",
        "closed": "select count(*) from review.round where status = 'closed'",
        "wins": "select count(*) from review.round where status = 'closed' and pnl_units > 0",
        "losses": "select count(*) from review.round where status = 'closed' and pnl_units < 0",
        "fills": "select count(*) from review.round_fill",
        "assets": "select count(*) from review.asset_daily",
        "navs": "select count(*) from review.nav_daily",
        "metrics": "select count(*) from review.metric_result",
        "flags": "select count(*) from review.trade_flag",
        "reports": "select count(*) from review.report",
        "chat_turns": "select count(*) from platform.chat_turn",
        "benchmark_members": "select count(*) from market.benchmark_member",
    }
    for name, sql in queries.items():
        result[name] = int(await conn.scalar(text(sql)) or 0)  # type: ignore[attr-defined]
    return result


async def test_seed_full_reset_and_rebuild_are_idempotent(
    settings: Settings,
    owner_engine: AsyncEngine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "MARKET_DIR", tmp_path / "market")
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    assert await asyncio.wait_for(cli._seed_full(), timeout=300) == 0

    async with owner_engine.connect() as conn:
        seeded = await _counts(conn)
    assert seeded["trades"] == EXPECTED_TRADES
    assert seeded["closed"] == EXPECTED_CLOSED
    assert seeded["wins"] == EXPECTED_WINS
    assert seeded["losses"] == EXPECTED_LOSSES
    assert seeded["fills"] == EXPECTED_FILLS
    assert seeded["assets"] == EXPECTED_ASSETS
    assert seeded["navs"] == EXPECTED_NAVS
    assert seeded["metrics"] == EXPECTED_METRICS
    assert seeded["flags"] == EXPECTED_FLAGS
    assert seeded["reports"] == 2
    assert seeded["chat_turns"] == 3
    assert seeded["benchmark_members"] == 5

    for _ in range(2):
        assert await asyncio.wait_for(cli._seed_rebuild(), timeout=300) == 0
        async with owner_engine.connect() as conn:
            rebuilt = await _counts(conn)
        assert rebuilt == seeded

    assert await asyncio.wait_for(cli._seed_reset(), timeout=120) == 0
    async with owner_engine.connect() as conn:
        users = int(await conn.scalar(text("select count(*) from platform.user")) or 0)
        version = await conn.scalar(
            text("select version from platform.schema_version where id = 1")
        )
        rounds = int(await conn.scalar(text("select count(*) from review.round")) or 0)
    assert users == 0
    assert rounds == 0
    assert version == SCHEMA_VERSION
