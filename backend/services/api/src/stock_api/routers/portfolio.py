"""组合暴露端点（认知策略 P0，API-132，T-CS-05）。

`GET /portfolio/exposure`（`listPortfolioExposure`）：1 行/日，金额为 `asset_daily`
同事务副本；`from/to` 默认最近 1 年、上限 5 年（超限 422 `INVALID_PERIOD`）；
blocked 行金额显式 null；游标损坏 400 `INVALID_CURSOR`；不返回 count。
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from stock_contracts.errors import ApiError, ErrorCode
from stock_core.values import Money, Ratio
from stock_platform.tenant import TenantContext

from stock_api.deps import get_state, get_tenant
from stock_api.routing import StrictQueryRoute
from stock_api.schemas import (
    ExposurePageOut,
    ExposurePointOut,
    HoldingBuildStateOut,
    HoldingsMissingOut,
)

router = APIRouter(tags=["portfolio"], route_class=StrictQueryRoute)


def _ratio(units: int | None) -> str | None:
    return None if units is None else str(Ratio(units))


def _pct(units: int | None) -> str | None:
    if units is None:
        return None
    text = Ratio(units).as_pct(2)
    return "0.00%" if text == "-0.00%" else text


def _build_out(build: Any) -> HoldingBuildStateOut:
    return HoldingBuildStateOut(
        state=build.state,
        holdings_status=build.holdings_status,
        holdings_status_reason=build.holdings_status_reason,
        sector_as_of=build.sector_as_of,
        holdings_built_through=build.holdings_built_through,
        last_built_at=build.last_built_at,
        last_built_through=build.last_built_through,
        definition_version=build.definition_version,
        holding_definition_version=build.holding_definition_version,
        holding_rows_count=build.holding_rows_count,
        exposure_rows_count=build.exposure_rows_count,
        snapshot_rows_count=build.snapshot_rows_count,
    )


def _point_out(row: Any) -> ExposurePointOut:
    blocked = row.status == "blocked"

    def money(value: int) -> str | None:
        return None if blocked else str(Money(value))

    def ratio(value: int | None) -> str | None:
        return None if blocked else _ratio(value)

    def pct(value: int | None) -> str | None:
        return None if blocked else _pct(value)

    return ExposurePointOut(
        date=row.trade_date,
        status=row.status,
        status_reason=row.status_reason,
        cash=money(row.cash_units),
        holding_market_value=money(row.holding_market_value_units),
        total_assets=money(row.total_assets_units),
        holding_cost=money(row.holding_cost_units),
        unrealized_pnl=money(row.unrealized_pnl_units),
        equity_market_value=money(row.equity_market_value_units),
        equity_cost=money(row.equity_cost_units),
        non_stock_market_value=money(row.non_stock_market_value_units),
        mapped_market_value=money(row.mapped_market_value_units),
        unclassified_market_value=money(row.unclassified_market_value_units),
        coverage=ratio(row.coverage_units),
        coverage_pct=pct(row.coverage_units),
        equity_ratio=ratio(row.equity_ratio_units),
        equity_ratio_pct=pct(row.equity_ratio_units),
        position_ratio=ratio(row.position_ratio_units),
        position_ratio_pct=pct(row.position_ratio_units),
        cash_ratio=ratio(row.cash_ratio_units),
        cash_ratio_pct=pct(row.cash_ratio_units),
        holding_count=0 if blocked else row.holding_count,
        equity_holding_count=0 if blocked else row.equity_holding_count,
        classified_holding_count=0 if blocked else row.classified_holding_count,
        top1_mv_total=ratio(row.top1_mv_total_units),
        top3_mv_total=ratio(row.top3_mv_total_units),
        top1_mv_equity=ratio(row.top1_mv_equity_units),
        top3_mv_equity=ratio(row.top3_mv_equity_units),
        hhi_total=ratio(row.hhi_total_units),
        hhi_equity=ratio(row.hhi_equity_units),
        industry_count=0 if blocked else row.industry_count,
        industry_top1=ratio(row.industry_top1_units),
        industry_top1_pct=pct(row.industry_top1_units),
        industry_hhi=ratio(row.industry_hhi_units),
        data_as_of=row.data_as_of,
        sector_as_of=row.sector_as_of,
        missing=[HoldingsMissingOut(**item) for item in (row.missing or [])],
    )


@router.get(
    "/portfolio/exposure",
    response_model=ExposurePageOut,
    operation_id="listPortfolioExposure",
)
async def list_portfolio_exposure_endpoint(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> ExposurePageOut:
    """API-132：组合暴露日序列（默认近 1 年，上限 5 年）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)

    from stock_review.application.holdings_read import (
        EXPOSURE_MAX_YEARS,
        list_portfolio_exposure,
        resolve_exposure_period,
    )

    start, end = resolve_exposure_period(clock=state.clock, date_from=date_from, date_to=date_to)
    if start > end:
        raise ApiError(ErrorCode.INVALID_PERIOD, detail="from 必须不晚于 to")
    if (end - start).days > EXPOSURE_MAX_YEARS * 366:
        raise ApiError(
            ErrorCode.INVALID_PERIOD,
            detail=f"区间不得超过 {EXPOSURE_MAX_YEARS} 年",
        )

    async with state.db.session(user_id=user_id, begin=True) as session:
        page = await list_portfolio_exposure(
            session,
            user_id=user_id,
            clock=state.clock,
            limit=limit,
            cursor=cursor,
            date_from=start,
            date_to=end,
        )
    return ExposurePageOut(
        items=[_point_out(row) for row in page.items],
        next_cursor=page.next_cursor,
        has_more=page.next_cursor is not None,
        build=_build_out(page.build),
        definition_version=page.build.definition_version,
        data_as_of=page.items[0].data_as_of if page.items else None,
        missing=[HoldingsMissingOut(**item) for item in page.missing],
    )


__all__ = ["router"]
