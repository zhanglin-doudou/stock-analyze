"""每日持仓 / 组合暴露只读查询（认知策略 P0，API-131/132/133，T-CS-05）。

设计 `docs/architecture/2026-12-18-cognitive-strategy-data-design.md` §5.2/§5.3：

- API-131 以 `portfolio_exposure_daily` 为日期驱动（分页按日），`holding_daily` 只补
  `items[]`；blocked 日仍返回 day 行（金额由 API 边界转 null），无持仓日也返回 day 行。
- 单页 ≤3 SQL：exposure 分页 + 持仓区间 + `asset_build_state` 一行。
- 未构建 → `state=missing` + `HOLDINGS_NOT_BUILT`；构建 stale → 旧行 + `HOLDINGS_STALE`。
- 读路径不写库、不联网、不补拉。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.clock import Clock

from stock_review.application.assets import ASSET_DEFINITION_VERSION, valuation_end
from stock_review.application.holdings import holding_definition_version
from stock_review.models import HoldingDaily, PortfolioExposureDaily
from stock_review.repositories.assets import AssetRepository
from stock_review.repositories.holdings import (
    HoldingDailyRepository,
    PortfolioExposureRepository,
)

HOLDINGS_NOT_BUILT = "HOLDINGS_NOT_BUILT"
HOLDINGS_STALE = "HOLDINGS_STALE"
HOLDING_VALUATION_BLOCKED = "HOLDING_VALUATION_BLOCKED"

BUILD_STATE_MISSING = "missing"
BUILD_STATE_CURRENT = "current"
BUILD_STATE_STALE = "stale"
BUILD_STATE_BLOCKED = "blocked"

EXPOSURE_MAX_YEARS = 5


@dataclass(frozen=True, slots=True)
class HoldingBuildView:
    """API-131/132/133 的全局 build 块（逐日状态只在 item/exposure_status）。"""

    state: str
    holdings_status: str | None
    holdings_status_reason: str | None
    sector_as_of: date | None
    holdings_built_through: date | None
    last_built_at: datetime | None
    last_built_through: date | None
    definition_version: str
    holding_definition_version: str | None
    holding_rows_count: int
    exposure_rows_count: int
    snapshot_rows_count: int

    def missing(self) -> list[dict[str, object]]:
        codes: list[dict[str, object]] = []
        if self.state == BUILD_STATE_MISSING:
            codes.append({"field": "holdings", "code": HOLDINGS_NOT_BUILT})
        elif self.state == BUILD_STATE_STALE:
            codes.append({"field": "holdings", "code": HOLDINGS_STALE})
        if self.holdings_status == "blocked":
            codes.append({"field": "holding", "code": HOLDING_VALUATION_BLOCKED})
        return codes


async def get_holding_build_view(
    session: AsyncSession, *, user_id: uuid.UUID, clock: Clock
) -> HoldingBuildView:
    """一行 `asset_build_state` 派生全局构建状态（不额外查流水/行情）。"""
    state = await AssetRepository(session).get_state(user_id)
    if state is None:
        return HoldingBuildView(
            state=BUILD_STATE_MISSING,
            holdings_status="missing",
            holdings_status_reason=None,
            sector_as_of=None,
            holdings_built_through=None,
            last_built_at=None,
            last_built_through=None,
            definition_version=ASSET_DEFINITION_VERSION,
            holding_definition_version=None,
            holding_rows_count=0,
            exposure_rows_count=0,
            snapshot_rows_count=0,
        )
    asset_version = state.definition_version or ASSET_DEFINITION_VERSION
    expected_holding_version = holding_definition_version(asset_version)
    base = HoldingBuildView(
        state=BUILD_STATE_CURRENT,
        holdings_status=state.holdings_status,
        holdings_status_reason=state.holdings_status_reason,
        sector_as_of=state.sector_as_of,
        holdings_built_through=state.holdings_built_through,
        last_built_at=state.last_built_at,
        last_built_through=state.last_built_through,
        definition_version=asset_version,
        holding_definition_version=state.holdings_definition_version,
        holding_rows_count=state.holding_rows_count,
        exposure_rows_count=state.exposure_rows_count,
        snapshot_rows_count=state.snapshot_rows_count,
    )
    if (
        state.last_status == BUILD_STATE_BLOCKED
        and state.last_built_through is None
        and not state.holding_rows_count
    ):
        return replace(base, state=BUILD_STATE_BLOCKED)
    if (
        state.holdings_built_through is None
        or state.holding_rows_count == 0
        or state.holdings_definition_version is None
    ):
        return replace(base, state=BUILD_STATE_MISSING)
    stale = (
        state.holdings_definition_version != expected_holding_version
        or valuation_end(clock) > state.holdings_built_through
    )
    if stale:
        return replace(base, state=BUILD_STATE_STALE)
    return base


@dataclass(frozen=True, slots=True)
class HoldingDay:
    """API-131 `days[]` 的一天（金额/比率为标度整数，blocked 由边界转 null）。"""

    trade_date: date
    exposure_id: str
    status: str
    total_assets_units: int
    cash_units: int
    holding_market_value_units: int
    position_ratio_units: int | None
    cash_ratio_units: int | None
    holding_count: int
    missing: list[dict[str, object]]


@dataclass(frozen=True, slots=True)
class HoldingItem:
    """API-131 `items[]` 的真实持仓行（只来自 `holding_daily`）。"""

    row: HoldingDaily


@dataclass(frozen=True, slots=True)
class HoldingDailyPage:
    days: list[HoldingDay]
    items: list[HoldingItem]
    next_cursor: str | None
    build: HoldingBuildView
    missing: list[dict[str, object]]


def _day_from_row(row: PortfolioExposureDaily) -> HoldingDay:
    blocked = row.status == "blocked"
    return HoldingDay(
        trade_date=row.trade_date,
        exposure_id=row.id,
        status=row.status,
        total_assets_units=0 if blocked else int(row.total_assets_units),
        cash_units=0 if blocked else int(row.cash_units),
        holding_market_value_units=0 if blocked else int(row.holding_market_value_units),
        position_ratio_units=None if blocked else row.position_ratio_units,
        cash_ratio_units=None if blocked else row.cash_ratio_units,
        holding_count=0 if blocked else int(row.holding_count),
        missing=(
            [{"field": "holding", "code": HOLDING_VALUATION_BLOCKED}] if blocked else []
        ),
    )


async def list_holding_daily(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    limit: int,
    cursor: str | None,
    date_from: date | None,
    date_to: date | None,
    security_code: str | None = None,
    industry_code: str | None = None,
    status: str | None = None,
) -> HoldingDailyPage:
    """API-131：exposure 驱动按日分页，items 只补当前页日期范围内的真实持仓。"""
    exposure_rows, next_cursor = await PortfolioExposureRepository(session).page(
        user_id,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        cursor=cursor,
    )
    build = await get_holding_build_view(session, user_id=user_id, clock=clock)
    if not exposure_rows:
        missing = build.missing()
        # 无日期过滤且完全没有 exposure 行 → 未构建（§5.3）；有过滤的空区间只是无数据。
        if (
            date_from is None
            and date_to is None
            and all(item["code"] != HOLDINGS_NOT_BUILT for item in missing)
        ):
            missing = [*missing, {"field": "holdings", "code": HOLDINGS_NOT_BUILT}]
        return HoldingDailyPage(
            days=[],
            items=[],
            next_cursor=None,
            build=build,
            missing=missing,
        )
    page_from = exposure_rows[-1].trade_date
    page_to = exposure_rows[0].trade_date
    holding_rows = await HoldingDailyRepository(session).load_range(
        user_id,
        date_from=page_from,
        date_to=page_to,
        security_code=security_code,
        industry_code=industry_code,
        status=status,
    )
    return HoldingDailyPage(
        days=[_day_from_row(row) for row in exposure_rows],
        items=[HoldingItem(row=row) for row in holding_rows],
        next_cursor=next_cursor,
        build=build,
        missing=build.missing(),
    )


@dataclass(frozen=True, slots=True)
class ExposurePage:
    items: list[PortfolioExposureDaily]
    next_cursor: str | None
    build: HoldingBuildView
    missing: list[dict[str, object]]


def resolve_exposure_period(
    *, clock: Clock, date_from: date | None, date_to: date | None
) -> tuple[date, date]:
    """API-132 默认最近 1 年；上限 5 年（H6）。超过上限由调用方转 422。"""
    end = date_to or clock.today()
    start = date_from or (end - timedelta(days=365))
    return start, end


async def list_portfolio_exposure(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    limit: int,
    cursor: str | None,
    date_from: date,
    date_to: date,
) -> ExposurePage:
    """API-132：1 行/日；金额为 `asset_daily` 同事务副本。"""
    rows, next_cursor = await PortfolioExposureRepository(session).page(
        user_id,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        cursor=cursor,
    )
    build = await get_holding_build_view(session, user_id=user_id, clock=clock)
    return ExposurePage(
        items=rows,
        next_cursor=next_cursor,
        build=build,
        missing=build.missing(),
    )


__all__ = [
    "BUILD_STATE_BLOCKED",
    "BUILD_STATE_CURRENT",
    "BUILD_STATE_MISSING",
    "BUILD_STATE_STALE",
    "EXPOSURE_MAX_YEARS",
    "HOLDINGS_NOT_BUILT",
    "HOLDINGS_STALE",
    "HOLDING_VALUATION_BLOCKED",
    "ExposurePage",
    "HoldingBuildView",
    "HoldingDailyPage",
    "HoldingDay",
    "HoldingItem",
    "get_holding_build_view",
    "list_holding_daily",
    "list_portfolio_exposure",
    "resolve_exposure_period",
]
