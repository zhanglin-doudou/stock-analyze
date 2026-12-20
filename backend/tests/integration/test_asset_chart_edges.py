"""API-085 三线边界（真实 PostgreSQL + 桩行情，设计 v1.3 §3.6/§7）。

覆盖无法用 replay 夹具稳定构造的降级码：
* ``BENCHMARK_NO_OVERLAP``：基准行情与资产窗口零交集；
* ``BENCHMARK_BAR_MISSING``：窗口内部分交易日基准无行情。
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from stock_contracts.clock import FrozenClock
from stock_platform.ports import Bar
from stock_review.application.asset_chart import build_asset_chart

pytestmark = pytest.mark.asyncio

_DEFINITION_VERSION = "1.0"


class _StubMarket:
    """只实现 build_asset_chart 用到的 `get_benchmark_bars`。"""

    def __init__(self, bars_by_symbol: dict[str, list[Bar]]) -> None:
        self._bars = bars_by_symbol

    async def get_benchmark_bars(self, bar_symbols: list[str], start: date, end: date) -> list[Bar]:
        out: list[Bar] = []
        for symbol in bar_symbols:
            out.extend(self._bars.get(symbol, []))
        return out


async def _insert_assets(
    engine: AsyncEngine, *, user_id: uuid.UUID, rows: list[tuple[date, int, int | None]]
) -> None:
    async with engine.begin() as conn:
        for trade_date, total_units, return_units in rows:
            await conn.execute(
                text(
                    "insert into review.asset_daily "
                    "(id, user_id, trade_date, cash_units, market_value_units, "
                    " total_assets_units, holding_cost_units, unrealized_pnl_units, "
                    " holding_count, cashflow_units, prev_total_assets_units, "
                    " daily_pnl_units, daily_return_units, status, status_reason, "
                    " definition_version, rebuilt_at) "
                    "values (:id, :uid, :d, 0, :total, :total, 0, 0, 1, 0, 0, 0, :ret, "
                    "        'ok', null, :version, now())"
                ),
                {
                    "id": f"ast_{uuid.uuid4().hex[:32]}",
                    "uid": user_id,
                    "d": trade_date,
                    "total": total_units,
                    "ret": return_units,
                    "version": _DEFINITION_VERSION,
                },
            )


async def _build(
    engine: AsyncEngine,
    *,
    user_id: uuid.UUID,
    market: Any,
    today: str,
    limit: int = 200,
) -> Any:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        return await build_asset_chart(
            session,
            user_id=user_id,
            clock=FrozenClock(today),
            market_data=market,
            limit=limit,
            definition_version=_DEFINITION_VERSION,
            build_state="current",
            data_as_of=date(2026, 6, 30),
        )


async def test_benchmark_no_overlap_degrades(
    owner_engine: AsyncEngine, account_factory: Any
) -> None:
    acc = await account_factory()
    await _insert_assets(
        owner_engine,
        user_id=acc.user_id,
        rows=[
            (date(2025, 1, 2), 100_000_000, None),
            (date(2025, 1, 3), 101_000_000, 1_000_000),
        ],
    )
    # 行情只覆盖 2026-06-30，与 2025 资产窗口零交集；别名 hs300_tr 走代理 510300。
    market = _StubMarket(
        {
            "510300": [
                Bar(
                    symbol="510300",
                    trade_date=date(2026, 6, 30),
                    close_units=4_000_000,
                    return_units=0,
                )
            ]
        }
    )
    view = await _build(
        owner_engine, user_id=acc.user_id, market=market, today="2026-12-20T10:00:00+08:00"
    )
    codes = {item.code for item in view.degraded_reasons}
    assert "BENCHMARK_NO_OVERLAP" in codes, codes
    assert view.status in {"degraded", "empty"}
    assert view.base_date == date(2025, 1, 2)


async def test_benchmark_bar_missing_marks_point(
    owner_engine: AsyncEngine, account_factory: Any
) -> None:
    acc = await account_factory()
    await _insert_assets(
        owner_engine,
        user_id=acc.user_id,
        rows=[
            (date(2026, 6, 29), 100_000_000, None),
            (date(2026, 6, 30), 101_000_000, 1_000_000),
        ],
    )
    # 基准只有 06-29，06-30 缺 bar → 该点 BENCHMARK_BAR_MISSING，顶层 degraded。
    market = _StubMarket(
        {
            "510300": [
                Bar(
                    symbol="510300",
                    trade_date=date(2026, 6, 29),
                    close_units=4_000_000,
                    return_units=0,
                ),
            ]
        }
    )
    view = await _build(
        owner_engine, user_id=acc.user_id, market=market, today="2026-06-30T18:00:00+08:00"
    )
    assert view.status == "degraded"
    assert any(item.code == "BENCHMARK_BAR_MISSING" for item in view.missing)
    last = next(point for point in view.points if point.date == date(2026, 6, 30))
    assert any(item.code == "BENCHMARK_BAR_MISSING" for item in last.missing)
