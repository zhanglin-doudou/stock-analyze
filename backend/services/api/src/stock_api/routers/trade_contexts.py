"""逐笔上下文端点（认知策略 P0，API-135/136/164，T-CS-11）。

* `GET /trades/{trade_id}/context`（`getTradeContext`）：先校验流水归属（跨账号 404），
  再按场景返回上下文；未构建 → 200 + `status="missing"` + `HOLDINGS_NOT_BUILT`。
* `GET /trade-contexts`（`listTradeContexts`）：期间/证券/方向/场景过滤，默认排除
  `orphan`（软删/撤销）行；游标分页，不返回 count。
* `POST /trade-contexts/rebuild`（`buildTradeContexts`，API-164）：入队 `build_trade_context`
  job → 202 + Location/Retry-After；无流水 422；单飞复用 `X-Job-Reused`，幂等重放
  `Idempotency-Replayed`。
"""

from __future__ import annotations

import hashlib
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from stock_contracts.errors import ApiError, ErrorCode, FieldError
from stock_core.values import Money, Price, Qty, Ratio
from stock_ledger.models import Trade
from stock_platform.idempotency import IdempotencyStore
from stock_platform.tenant import TenantContext

from stock_api.deps import get_state, get_tenant
from stock_api.routing import StrictQueryRoute
from stock_api.schemas import (
    HoldingsMissingOut,
    JobLinks,
    TradeContextBuildAccepted,
    TradeContextOut,
    TradeContextPageOut,
    TradeContextScenarioOut,
)

router = APIRouter(tags=["trade-contexts"], route_class=StrictQueryRoute)

_JOBS_PREFIX = "/api/v1/jobs"
_ENDPOINT_BUILD = "POST /trade-contexts/rebuild"

_CONTEXT_STATUSES = frozenset({"ok", "degraded", "insufficient", "blocked", "orphan"})
_SIDES = frozenset({"buy", "sell"})


def _ratio(units: int | None) -> str | None:
    return None if units is None else str(Ratio(units))


def _price(units: int | None) -> str | None:
    return None if units is None else str(Price(units))


def _money(units: int | None) -> str | None:
    return None if units is None else str(Money(units))


def _context_out(detail: Any) -> TradeContextOut:
    """ContextDetail（trade + 可选 context 行）→ 边界模型（缺失显式 null）。"""
    from stock_review.application.trade_context import (
        CONTEXT_DEFINITION_VERSION,
        HORIZON_BARS,
        SCENARIO_CODE,
        SCENARIO_SOURCE,
        STOP_PCT_BPS,
        TARGET_PCT_BPS,
    )

    trade = detail.trade
    row = detail.context
    if row is None:
        scenario = TradeContextScenarioOut(
            code=SCENARIO_CODE,
            source=SCENARIO_SOURCE,
            scenario_hash=detail.scenario_hash,
            stop_pct_bps=STOP_PCT_BPS,
            target_pct_bps=TARGET_PCT_BPS,
            horizon_bars=HORIZON_BARS,
        )
        return TradeContextOut(
            trade_id=trade.id,
            trade_version=trade.version,
            trade_date=trade.trade_date,
            side=trade.side,
            security_code=trade.security_code,
            security_name=trade.security_name,
            definition_version=CONTEXT_DEFINITION_VERSION,
            status="missing",
            scenario=scenario,
            industry_status_before="not_applicable",
            industry_status_after="not_applicable",
            missing=[HoldingsMissingOut(**item) for item in detail.missing],
        )
    scenario = TradeContextScenarioOut(
        code=row.scenario_code,
        source=row.scenario_source,
        scenario_hash=row.scenario_hash,
        stop_pct_bps=row.stop_pct_bps,
        target_pct_bps=row.target_pct_bps,
        horizon_bars=row.horizon_bars,
    )
    return TradeContextOut(
        context_id=row.id,
        trade_id=row.trade_id,
        trade_version=row.trade_version,
        trade_date=row.trade_date,
        side=row.side,
        security_code=row.security_code,
        security_name=row.security_name,
        definition_version=row.definition_version,
        asset_definition_version=row.asset_definition_version,
        status=row.status,
        scenario=scenario,
        measure_start_date=row.measure_start_date,
        measure_end_date=row.measure_end_date,
        entry_net_price=_price(row.entry_net_price_units),
        avg_cost_before=_money(row.avg_cost_before_units),
        position_before=None
        if row.position_before_units is None
        else str(Qty(row.position_before_units)),
        position_after=None
        if row.position_after_units is None
        else str(Qty(row.position_after_units)),
        weight_mv_total_before=_ratio(row.weight_mv_total_before_units),
        weight_mv_total_after=_ratio(row.weight_mv_total_after_units),
        weight_cost_total_before=_ratio(row.weight_cost_total_before_units),
        weight_cost_total_after=_ratio(row.weight_cost_total_after_units),
        weight_mv_equity_before=_ratio(row.weight_mv_equity_before_units),
        weight_mv_equity_after=_ratio(row.weight_mv_equity_after_units),
        weight_cost_equity_before=_ratio(row.weight_cost_equity_before_units),
        weight_cost_equity_after=_ratio(row.weight_cost_equity_after_units),
        industry_weight_before=_ratio(row.industry_weight_before_units),
        industry_weight_after=_ratio(row.industry_weight_after_units),
        industry_status_before=row.industry_status_before,
        industry_status_after=row.industry_status_after,
        ret_5d_pre=_ratio(row.ret_5d_pre_units),
        ret_20d_pre=_ratio(row.ret_20d_pre_units),
        up_streak_pre=row.up_streak_pre,
        dist_high_20=_ratio(row.dist_high_20_units),
        dist_high_60=_ratio(row.dist_high_60_units),
        fee_bps=_ratio(row.fee_bps_units),
        ret_vs_cost=_ratio(row.ret_vs_cost_units),
        holding_trading_days=row.holding_trading_days,
        mfe_pct=_ratio(row.mfe_pct_units),
        mae_pct=_ratio(row.mae_pct_units),
        mfe_day_index=row.mfe_day_index,
        mae_day_index=row.mae_day_index,
        days_to_stop=row.days_to_stop,
        days_to_target=row.days_to_target,
        first_hit=row.first_hit,
        post_buy_5=_ratio(row.post_buy_5_units),
        post_buy_10=_ratio(row.post_buy_10_units),
        post_buy_20=_ratio(row.post_buy_20_units),
        post_sell_5=_ratio(row.post_sell_5_units),
        post_sell_10=_ratio(row.post_sell_10_units),
        post_sell_20=_ratio(row.post_sell_20_units),
        max_close_20=_price(row.max_close_20_units),
        forward_status=dict(row.forward_status or {}),
        feature_status=dict(row.feature_status or {}),
        missing=[HoldingsMissingOut(**item) for item in (row.missing or [])],
        bars_fingerprint=row.bars_fingerprint,
        holding_definition_version=row.holding_definition_version,
        holdings_built_through=row.holdings_built_through,
        data_as_of=row.data_as_of,
        sector_as_of=row.sector_as_of,
        computed_at=row.computed_at,
    )


@router.get(
    "/trades/{trade_id}/context",
    response_model=TradeContextOut,
    operation_id="getTradeContext",
)
async def get_trade_context_endpoint(
    trade_id: str,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    scenario_hash: Annotated[str | None, Query(max_length=64)] = None,
) -> TradeContextOut:
    """API-135：单笔入场/退出上下文 + 场景 + `feature_status/missing`。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)

    from stock_review.application.context_read import get_trade_context_detail

    async with state.db.session(user_id=user_id, begin=True) as session:
        detail = await get_trade_context_detail(
            session,
            user_id=user_id,
            trade_id=trade_id,
            scenario_hash=scenario_hash,
        )
    return _context_out(detail)


@router.get("/trade-contexts", response_model=TradeContextPageOut, operation_id="listTradeContexts")
async def list_trade_contexts_endpoint(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
    security_code: Annotated[str | None, Query(max_length=16)] = None,
    side: Annotated[str | None, Query()] = None,
    scenario_hash: Annotated[str | None, Query(max_length=64)] = None,
    status: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> TradeContextPageOut:
    """API-136：上下文列表（默认排除 orphan；期间/证券/方向过滤）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    if side is not None and side not in _SIDES:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail=f"非法的 side 过滤值: {side}")
    if status is not None and status not in _CONTEXT_STATUSES:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail=f"非法的 status 过滤值: {status}")
    if date_from is not None and date_to is not None and date_from > date_to:
        raise ApiError(ErrorCode.INVALID_PERIOD, detail="from 必须不晚于 to")

    from stock_review.application.context_read import list_trade_contexts

    async with state.db.session(user_id=user_id, begin=True) as session:
        page = await list_trade_contexts(
            session,
            user_id=user_id,
            date_from=date_from,
            date_to=date_to,
            security_code=security_code,
            side=side,
            scenario_hash=scenario_hash,
            status=status,
            limit=limit,
            cursor=cursor,
        )
    return TradeContextPageOut(
        items=[_row_out(row) for row in page.items],
        next_cursor=page.next_cursor,
        has_more=page.next_cursor is not None,
    )


@router.post(
    "/trade-contexts/rebuild",
    status_code=202,
    response_model=TradeContextBuildAccepted,
    operation_id="buildTradeContexts",
)
async def build_trade_contexts_endpoint(
    request: Request,
    response: Response,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> TradeContextBuildAccepted | JSONResponse:
    """API-164：入队重建逐笔上下文（202）；无流水 422，同参单飞复用。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    if not idempotency_key or not 16 <= len(idempotency_key) <= 128:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            errors=[FieldError("Idempotency-Key", "required", "该操作必须携带幂等键(16~128)")],
        )
    state = get_state(request)
    request_hash = hashlib.sha256(b"trade-contexts.rebuild:v1").hexdigest()

    async with state.db.session(user_id=user_id, begin=True) as session:
        trade_count = await session.scalar(
            select(func.count())
            .select_from(Trade)
            .where(Trade.user_id == user_id, Trade.deleted_at.is_(None))
        )
        if not trade_count:
            raise ApiError(
                ErrorCode.VALIDATION_ERROR,
                detail="还没有账单流水，请先导入账单再重建逐笔上下文",
            )
        try:
            record = await state.idempotency.begin(
                session,
                user_id=user_id,
                endpoint=_ENDPOINT_BUILD,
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
            kind="build_trade_context",
            user_id=user_id,
            scope_key=f"{user_id}:trade_context",
            params={},
        )
        accepted = TradeContextBuildAccepted(
            job_id=job_id,
            links=JobLinks(
                self=f"{_JOBS_PREFIX}/{job_id}",
                events=f"{_JOBS_PREFIX}/{job_id}/events",
            ),
        )
        await state.idempotency.complete(
            session,
            user_id=user_id,
            endpoint=_ENDPOINT_BUILD,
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


def _row_out(row: Any) -> TradeContextOut:
    """列表项复用详情转换（trade 信息取自 context 行副本）。"""
    from types import SimpleNamespace

    trade = SimpleNamespace(
        id=row.trade_id,
        version=row.trade_version,
        trade_date=row.trade_date,
        side=row.side,
        security_code=row.security_code,
        security_name=row.security_name,
    )
    return _context_out(SimpleNamespace(trade=trade, context=row, scenario_hash=row.scenario_hash))


__all__ = ["router"]
