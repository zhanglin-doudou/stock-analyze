"""基准搜索端点（API-163，设计 v1.3 §5.1 / §10.2）。

只读公共目录 + 用户资产窗口，用于设置页选择基准；历史别名不参与搜索。
`status`/`degraded` 与设置页（API-055）同源，目录缺失或陈旧时显式降级。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.benchmark import (
    BENCHMARK_KINDS,
    L3_COVERAGE_MIN_PCT,
    L3_WINDOW_DEFAULT,
    L3_WINDOW_MAX,
)
from stock_platform.benchmark_catalog import catalog_health
from stock_platform.market_models import Instrument, InstrumentSyncState
from stock_platform.repositories.instruments import InstrumentRepository
from stock_platform.tenant import TenantContext
from stock_review.models import AssetDaily

from stock_api.deps import get_state, get_tenant
from stock_api.routing import StrictQueryRoute
from stock_api.schemas import BenchmarkOptionOut, BenchmarkSearchOut

router = APIRouter(tags=["benchmarks"], route_class=StrictQueryRoute)


def _rank(query: str, instrument: Instrument) -> tuple[int, str]:
    lowered = query.lower()
    code = instrument.code.lower()
    name = instrument.name.lower()
    if code == lowered:
        score = 0
    elif name == lowered:
        score = 1
    elif code.startswith(lowered):
        score = 2
    else:
        score = 3
    return score, instrument.instrument_id


async def _catalog_as_of(session: AsyncSession) -> date | None:
    rows = await session.scalars(select(InstrumentSyncState.as_of))
    dates = [item for item in rows if item is not None]
    return max(dates) if dates else None


async def _asset_dates(session: AsyncSession, user_id: uuid.UUID, window: int) -> list[date]:
    rows = await session.scalars(
        select(AssetDaily.trade_date)
        .where(AssetDaily.user_id == user_id)
        .order_by(AssetDaily.trade_date.desc())
        .limit(window)
    )
    return sorted(rows)


def _coverage(asset_dates: Sequence[date], bar_dates: set[date]) -> int | None:
    if not asset_dates:
        return None
    hits = sum(1 for day in asset_dates if day in bar_dates)
    return (hits * 100 + len(asset_dates) // 2) // len(asset_dates)


@router.get(
    "/benchmarks/search",
    response_model=BenchmarkSearchOut,
    operation_id="searchBenchmarks",
)
async def search_benchmarks(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    q: Annotated[str, Query(max_length=64)] = "",
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    kinds: Annotated[str | None, Query(max_length=64)] = None,
    window: Annotated[int, Query(ge=20, le=L3_WINDOW_MAX)] = L3_WINDOW_DEFAULT,
) -> BenchmarkSearchOut:
    """API-163：按代码/名称搜索可作基准的目录项（含覆盖与降级状态）。"""
    user_id = ctx.require_user()
    state = get_state(request)
    query = q.strip()
    kind_filter: list[str] | None = None
    if kinds:
        kind_filter = [item for item in kinds.split(",") if item in BENCHMARK_KINDS] or None
    async with state.db.session(user_id=user_id, begin=True) as session:
        health = await catalog_health(session)
        catalog_as_of = await _catalog_as_of(session)
        if not query:
            return BenchmarkSearchOut(
                items=[],
                status=health.status,
                degraded=health.status != "ok",
                catalog_as_of=catalog_as_of,
            )
        repo = InstrumentRepository(session)
        rows = await repo.search_candidates(query, kinds=kind_filter)
        ranked = sorted(rows, key=lambda item: _rank(query, item))[:limit]
        asset_dates = await _asset_dates(session, user_id, window)
        symbols = [item.bar_symbol for item in ranked]
        bar_dates_by_symbol: dict[str, set[date]] = {symbol: set() for symbol in symbols}
        if ranked:
            today = state.clock.today()
            start = today - timedelta(days=max(window * 3, 90))
            bars = await state.market_data.get_benchmark_bars(symbols, start, today)
            for bar in bars:
                bar_dates_by_symbol.setdefault(bar.symbol, set()).add(bar.trade_date)
        items: list[BenchmarkOptionOut] = []
        for instrument in ranked:
            bar_dates = bar_dates_by_symbol.get(instrument.bar_symbol, set())
            coverage_pct = _coverage(asset_dates, bar_dates)
            status = "ok"
            reason: str | None = None
            if not instrument.is_active:
                status, reason = "delisted", "delisted"
            elif not bar_dates:
                status, reason = "unavailable", "no_market_data"
            elif coverage_pct is not None and coverage_pct < L3_COVERAGE_MIN_PCT:
                status, reason = "unavailable", "insufficient_history"
            items.append(
                BenchmarkOptionOut(
                    instrument_id=instrument.instrument_id,
                    display_name=instrument.name,
                    kind=instrument.kind,
                    return_basis=instrument.return_basis,
                    price_precision=instrument.price_precision,
                    status=status,
                    coverage_pct=coverage_pct,
                    unavailable_reason=reason,
                )
            )
    return BenchmarkSearchOut(
        items=items,
        status=health.status,
        degraded=health.status != "ok",
        catalog_as_of=catalog_as_of,
    )


__all__ = ["router"]
