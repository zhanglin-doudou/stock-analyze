"""每日持仓端点（认知策略 P0，API-131/134，T-CS-05/06）。

* `GET /holdings/daily`（`listHoldingDaily`）：纯读；以 `portfolio_exposure_daily` 为
  日期驱动分页（按日），`holding_daily` 只补当前页日期范围内的 `items[]`；blocked 日
  金额**显式 null** + `missing[]`；无持仓日仍返回 day 行；未构建 200 + `state=missing`；
  build stale → 旧行 + `HOLDINGS_STALE`；单页 ≤3 SQL。
* `POST /holdings/rebuild`（`rebuildHoldings`）：仅 `scope=sector`；创建
  `kind=build_assets`、`scope_key={user}:assets`、`params={scope:sector}` 任务，
  202 + `Location: /api/v1/jobs/{id}`；`Idempotency-Key` 必填；同 kind 冲突 409。

跨账号/不存在 404；admin 不可读写业务数据 → 403 `ADMIN_CANNOT_READ_TRADES`。
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from stock_contracts.errors import ApiError, ErrorCode, FieldError
from stock_core.values import Money, Price, Qty, Ratio
from stock_platform.idempotency import IdempotencyStore
from stock_platform.tenant import TenantContext

from stock_api.deps import get_state, get_tenant
from stock_api.routing import StrictQueryRoute
from stock_api.schemas import (
    HoldingBuildStateOut,
    HoldingDailyPageOut,
    HoldingDayOut,
    HoldingItemOut,
    HoldingRebuildAccepted,
    HoldingRebuildIn,
    HoldingsMissingOut,
    JobLinks,
)

router = APIRouter(tags=["holdings"], route_class=StrictQueryRoute)

_JOBS_PREFIX = "/api/v1/jobs"
_ENDPOINT_REBUILD = "POST /holdings/rebuild"
_HOLDING_STATUSES = frozenset({"ok", "degraded"})


def ratio_2dp(units: int | None) -> str | None:
    """比率标度整数 → 两位小数百分比串（避免 "-0.00%"）。"""
    if units is None:
        return None
    text = Ratio(units).as_pct(2)
    return "0.00%" if text == "-0.00%" else text


def _ratio(units: int | None) -> str | None:
    return None if units is None else str(Ratio(units))


def _money(units: int | None) -> str | None:
    return None if units is None else str(Money(units))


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


def _day_out(day: Any) -> HoldingDayOut:
    blocked = day.status == "blocked"
    return HoldingDayOut(
        date=day.trade_date,
        exposure_status=day.status,
        total_assets=None if blocked else _money(day.total_assets_units),
        cash=None if blocked else _money(day.cash_units),
        holding_market_value=None if blocked else _money(day.holding_market_value_units),
        position_ratio=None if blocked else _ratio(day.position_ratio_units),
        position_ratio_pct=None if blocked else ratio_2dp(day.position_ratio_units),
        cash_ratio=None if blocked else _ratio(day.cash_ratio_units),
        cash_ratio_pct=None if blocked else ratio_2dp(day.cash_ratio_units),
        holding_count=day.holding_count,
        missing=[HoldingsMissingOut(**item) for item in day.missing],
    )


def _item_out(row: Any) -> HoldingItemOut:
    return HoldingItemOut(
        date=row.trade_date,
        security_code=row.security_code,
        security_name=row.security_name,
        asset_class=row.asset_class,
        quantity=str(Qty(row.quantity_units)),
        cost=str(Money(row.cost_units)),
        avg_cost=str(Money(row.avg_cost_units)),
        close_price=None if row.close_price_units is None else str(Price(row.close_price_units)),
        market_value=str(Money(row.market_value_units)),
        unrealized_pnl=str(Money(row.unrealized_pnl_units)),
        weight_mv_total=_ratio(row.weight_mv_total_units),
        weight_mv_total_pct=ratio_2dp(row.weight_mv_total_units),
        weight_cost_total=_ratio(row.weight_cost_total_units),
        weight_cost_total_pct=ratio_2dp(row.weight_cost_total_units),
        weight_mv_equity=_ratio(row.weight_mv_equity_units),
        weight_mv_equity_pct=ratio_2dp(row.weight_mv_equity_units),
        weight_cost_equity=_ratio(row.weight_cost_equity_units),
        weight_cost_equity_pct=ratio_2dp(row.weight_cost_equity_units),
        weight_industry=_ratio(row.weight_industry_units),
        weight_industry_pct=ratio_2dp(row.weight_industry_units),
        industry_code=row.industry_code,
        industry_name=row.industry_name,
        industry_status=row.industry_status,
        industry_effective_from=row.industry_effective_from,
        classification_version=row.classification_version,
        sector_as_of=row.sector_as_of,
        valuation_basis=row.valuation_basis,
        status=row.status,
        status_reason=row.status_reason,
    )


@router.get("/holdings/daily", response_model=HoldingDailyPageOut, operation_id="listHoldingDaily")
async def list_holding_daily_endpoint(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
    security_code: Annotated[str | None, Query(max_length=16)] = None,
    industry_code: Annotated[str | None, Query(max_length=32)] = None,
    status: Annotated[str | None, Query(description="ok|degraded")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> HoldingDailyPageOut:
    """API-131：按日分页的每日持仓 + 当前页真实持仓 items。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    if status is not None and status not in _HOLDING_STATUSES:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail=f"非法的 status 过滤值: {status}")
    if date_from is not None and date_to is not None and date_from > date_to:
        raise ApiError(ErrorCode.INVALID_PERIOD, detail="from 必须不晚于 to")

    from stock_review.application.holdings_read import list_holding_daily

    async with state.db.session(user_id=user_id, begin=True) as session:
        page = await list_holding_daily(
            session,
            user_id=user_id,
            clock=state.clock,
            limit=limit,
            cursor=cursor,
            date_from=date_from,
            date_to=date_to,
            security_code=security_code,
            industry_code=industry_code,
            status=status,
        )
    return HoldingDailyPageOut(
        days=[_day_out(day) for day in page.days],
        items=[_item_out(item.row) for item in page.items],
        next_cursor=page.next_cursor,
        has_more=page.next_cursor is not None,
        build=_build_out(page.build),
        missing=[HoldingsMissingOut(**item) for item in page.missing],
    )


@router.post(
    "/holdings/rebuild",
    status_code=202,
    response_model=HoldingRebuildAccepted,
    operation_id="rebuildHoldings",
)
async def rebuild_holdings_endpoint(
    request: Request,
    response: Response,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    payload: Annotated[HoldingRebuildIn, Body()] = HoldingRebuildIn(),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> HoldingRebuildAccepted | JSONResponse:
    """API-134：仅刷新行业列（`scope=sector`）；全量回填走 API-082 mode=full。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    state = get_state(request)

    if not idempotency_key or not 16 <= len(idempotency_key) <= 128:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            errors=[FieldError("Idempotency-Key", "required", "该操作必须携带幂等键(16~128)")],
        )

    body_json = json.dumps(payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    request_hash = hashlib.sha256(body_json.encode("utf-8")).hexdigest()

    from stock_review.application.holdings_read import (
        BUILD_STATE_MISSING,
        get_holding_build_view,
    )

    async with state.db.session(user_id=user_id, begin=True) as session:
        build = await get_holding_build_view(session, user_id=user_id, clock=state.clock)
    if build.state == BUILD_STATE_MISSING:
        raise ApiError(
            ErrorCode.HOLDINGS_BASE_NOT_READY,
            detail="请先完成资产/持仓构建（POST /assets/build）",
        )

    async with state.db.session(user_id=user_id, begin=True) as session:
        # 前置行情补拉（API-082/083 入口）活跃时直接 409，避免与即将到来的资产构建抢锁。
        if await state.queue.has_active(
            session, kind="sync_asset_quotes", scope_key=f"{user_id}:assets"
        ):
            raise ApiError(
                ErrorCode.JOB_ALREADY_RUNNING,
                detail="该用户的资产构建正在执行，请稍后重试",
            )
        try:
            record = await state.idempotency.begin(
                session,
                user_id=user_id,
                endpoint=_ENDPOINT_REBUILD,
                key=idempotency_key,
                request_hash=request_hash,
            )
        except ApiError as exc:
            if exc.code is ErrorCode.IDEMPOTENCY_IN_PROGRESS:
                job_ref = exc.metadata.get("job_id")
                raise ApiError(
                    ErrorCode.IDEMPOTENCY_IN_PROGRESS,
                    detail="该幂等键正在处理中",
                    headers={"X-Job-Id": str(job_ref)} if job_ref else {},
                ) from exc
            raise

        if record is not None:
            replayed = IdempotencyStore.payload_of(record)
            if replayed is not None:
                return JSONResponse(
                    content=replayed,
                    status_code=IdempotencyStore.status_of(record),
                    headers={
                        "Idempotency-Replayed": "true",
                        "Location": f"{_JOBS_PREFIX}/{replayed.get('job_id')}",
                        "Retry-After": "1",
                    },
                )

        job_id, reused = await state.queue.enqueue(
            session,
            kind="build_assets",
            user_id=user_id,
            scope_key=f"{user_id}:assets",
            params={"scope": "sector"},
        )
        accepted = HoldingRebuildAccepted(
            job_id=job_id,
            links=JobLinks(
                self=f"{_JOBS_PREFIX}/{job_id}",
                events=f"{_JOBS_PREFIX}/{job_id}/events",
            ),
        )
        await state.idempotency.complete(
            session,
            user_id=user_id,
            endpoint=_ENDPOINT_REBUILD,
            key=idempotency_key,
            status_code=202,
            body=accepted.model_dump(mode="json"),
            job_id=job_id,
        )

    response.headers["Location"] = f"{_JOBS_PREFIX}/{job_id}"
    response.headers["Retry-After"] = "1"
    if reused:
        response.headers["X-Job-Reused"] = "true"
    return accepted


__all__ = ["router"]
