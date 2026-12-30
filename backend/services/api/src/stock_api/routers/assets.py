"""资产表端点（API-081/082，Period2-16）：每日资产快照列表 + 构建/增量更新任务。

* `GET /assets`（`listAssets`）：纯读，**不落库、不触发构建**；支持游标分页、日期闭区间
  过滤、状态过滤与白名单排序；金额/比率在本层转**定点字符串**，blocked 行数值显式 `null`；
  响应带 `build` 摘要块（state/last_* /假设/是否新行情），前端零口径。
* `POST /assets/build`（`buildAssets`）：长任务 → `build_assets` job → 202 + Location/
  Retry-After；`Idempotency-Key` 必填（request_hash 基于**解析默认值后**的规范 body）；
  同参单飞复用同一 job（`X-Job-Reused`），异参 → 409；幂等重放带 `Idempotency-Replayed`。
  缺行情（行情缓存完全没有覆盖资产表窗口）→ **200 + `status:"failed"` + `missing[]`**
  （无 job，不占用幂等键），供前端自动触发路径静默跳过。

写作用域：本文件只依赖 `stock_review.application.assets` 的冻结签名（impl-contract §2.4），
**延迟 import** 以保证 review 包尚未落盘时 app 仍可装配（endpoint 调用时才需要）。
跨账号/不存在一律 404，admin 不可读写业务数据（身份越权 → 403）。
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from stock_contracts.benchmark import CHART_DEFINITION_VERSION as CURRENT_CHART_DEFINITION_VERSION
from stock_contracts.errors import ApiError, ErrorCode, FieldError
from stock_core.values import Money, Ratio
from stock_platform.idempotency import IdempotencyStore
from stock_platform.jobs import semantic_params
from stock_platform.tenant import TenantContext

from stock_api.deps import get_market_data, get_state, get_tenant
from stock_api.routing import StrictQueryRoute
from stock_api.schemas import (
    AssetBuildAccepted,
    AssetBuildFailed,
    AssetBuildIn,
    AssetBuildMissingOut,
    AssetBuildStateOut,
    AssetChartOut,
    AssetChartPointOut,
    AssetPageOut,
    AssetPointOut,
    ChartBenchmarkOut,
    ChartBlockedRowOut,
    ChartDegradedReasonOut,
    ChartMissingOut,
    ChartPointMissingOut,
    ChartWarningOut,
    JobLinks,
)

router = APIRouter(tags=["assets"], route_class=StrictQueryRoute)

_JOBS_PREFIX = "/api/v1/jobs"
_ENDPOINT_BUILD = "POST /assets/build"
_VALID_STATUSES = frozenset({"ok", "blocked", "degraded"})
_VALID_SORTS = frozenset({"trade_date", "-trade_date"})


def _pct_2dp(ratio_units: int | None) -> str | None:
    """比率标度整数 → 两位小数百分比字符串（避免出现 "-0.00%"）。"""
    if ratio_units is None:
        return None
    text = Ratio(ratio_units).as_pct(2)
    return "0.00%" if text == "-0.00%" else text


def _asset_point_out(dto: Any) -> AssetPointOut:
    """review DTO（标度整数）→ 边界模型（定点字符串 / blocked 显式 null）。"""
    blocked = dto.status == "blocked"
    # blocked 行 DB 数值恒 0、prev/pnl/return 恒 NULL（设计 §4.1 不变式 3），
    # 但对外必须输出**显式 null**（不是 "0.00"、也不是省略键，D6）。
    return AssetPointOut(
        date=dto.trade_date,
        cash=None if blocked else str(Money(dto.cash_units)),
        market_value=None if blocked else str(Money(dto.market_value_units)),
        total_assets=None if blocked else str(Money(dto.total_assets_units)),
        holding_cost=None if blocked else str(Money(dto.holding_cost_units)),
        unrealized_pnl=None if blocked else str(Money(dto.unrealized_pnl_units)),
        holding_count=0 if blocked else dto.holding_count,
        cashflow=None if blocked else str(Money(dto.cashflow_units)),
        prev_total_assets=(
            None
            if blocked or dto.prev_total_assets_units is None
            else str(Money(dto.prev_total_assets_units))
        ),
        daily_pnl=(
            None if blocked or dto.daily_pnl_units is None else str(Money(dto.daily_pnl_units))
        ),
        daily_return=(
            None
            if blocked or dto.daily_return_units is None
            else str(Ratio(dto.daily_return_units))
        ),
        daily_return_pct=None if blocked else _pct_2dp(dto.daily_return_units),
        status=dto.status,
        status_reason=dto.status_reason,
        remark=dto.remark,
    )


def _build_state_out(dto: Any) -> AssetBuildStateOut:
    return AssetBuildStateOut(
        state=dto.state,
        last_status=dto.last_status,
        last_built_at=dto.last_built_at,
        last_built_through=dto.last_built_through,
        last_mode=dto.last_mode,
        last_rebuild_from=dto.last_rebuild_from,
        last_rows_written=dto.last_rows_written,
        rows_count=dto.rows_count,
        assumption=dto.assumption,
        status_reason=dto.status_reason,
        has_new_market_data=dto.has_new_market_data,
        definition_version=dto.definition_version,
        session_notice=dto.session_notice,
    )


@router.get("/assets", response_model=AssetPageOut, operation_id="listAssets")
async def list_assets_endpoint(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
    status: Annotated[str | None, Query(description="ok|blocked|degraded")] = None,
    sort: Annotated[str, Query(description="trade_date|-trade_date")] = "-trade_date",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> AssetPageOut:
    """API-081：每日资产快照列表（日期倒序默认；闭区间过滤；游标分页）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    market_data = get_market_data(request)
    if status is not None and status not in _VALID_STATUSES:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail=f"非法的 status 过滤值: {status}")
    if sort not in _VALID_SORTS:
        raise ApiError(ErrorCode.INVALID_SORT_FIELD, detail=f"不支持的排序字段: {sort}")
    if date_from is not None and date_to is not None and date_from > date_to:
        raise ApiError(ErrorCode.INVALID_PERIOD, detail="from 必须不晚于 to")

    from stock_review.application.assets import list_assets

    async with state.db.session(user_id=user_id, begin=True) as session:
        points, next_cursor, build = await list_assets(
            session,
            user_id=user_id,
            clock=state.clock,
            market_data=market_data,
            limit=limit,
            cursor=cursor,
            date_from=date_from,
            date_to=date_to,
            status=status,
            sort=sort,
        )
    build_out = _build_state_out(build)
    return AssetPageOut(
        items=[_asset_point_out(point) for point in points],
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        build=build_out,
        # 顶层口径版本与 build 块同源（state.definition_version 无 state 时为当前常量）。
        definition_version=build_out.definition_version,
        # 构建血缘：本次构建读取的 market_data.as_of（未构建为 null）。
        data_as_of=build.data_as_of,
    )


def _chart_point_out(point: Any) -> AssetChartPointOut:
    """application 图表点 → 响应点（已是定点字符串，前端零口径）。"""
    return AssetChartPointOut(
        date=point.date,
        label=point.label,
        on_axis=point.on_axis,
        v=point.v,
        amount_label=point.amount_label,
        cum_return_label=point.cum_return_label,
        cum_return_index=point.cum_return_index,
        cum_return_amount_label=point.cum_return_amount_label,
        benchmark_value_label=point.benchmark_value_label,
        benchmark_index=point.benchmark_index,
        total_index=point.total_index,
        cashflow=point.cashflow,
        cashflow_direction=point.cashflow_direction,
        pre_base=point.pre_base,
        blocked=point.blocked,
        status=point.status,
        missing=[
            ChartPointMissingOut(field=item.field, code=item.code, reason=item.reason)
            for item in point.missing
        ],
    )


@router.get("/assets/chart", response_model=AssetChartOut, operation_id="getAssetsChart")
async def get_assets_chart_endpoint(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    limit: Annotated[int, Query(ge=1, le=500, description="可绘制点数（1~500）")] = 200,
) -> AssetChartOut:
    """API-085：资产三线（总资产/累积收益/基准）+ 原始表；缺失显式降级（HTTP 200）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    market_data = get_market_data(request)

    from stock_review.application.asset_chart import build_asset_chart
    from stock_review.application.assets import list_assets

    async with state.db.session(user_id=user_id, begin=True) as session:
        _points, _next_cursor, build = await list_assets(
            session,
            user_id=user_id,
            clock=state.clock,
            market_data=market_data,
            limit=1,
            cursor=None,
            date_from=None,
            date_to=None,
            status=None,
            sort="-trade_date",
        )
        view = await build_asset_chart(
            session,
            user_id=user_id,
            clock=state.clock,
            market_data=market_data,
            limit=limit,
            definition_version=build.definition_version,
            build_state=build.state,
            data_as_of=build.data_as_of,
        )

    bench = view.benchmark
    return AssetChartOut(
        status=view.status,
        degraded_reasons=[
            ChartDegradedReasonOut(code=item.code, scope=item.scope, message=item.message)
            for item in view.degraded_reasons
        ],
        blocked=[
            ChartBlockedRowOut(date=item.date, label=item.label, reason=item.reason)
            for item in view.blocked
        ],
        missing=[
            ChartMissingOut(
                field=item.field, code=item.code, reason=item.reason, what_to_do=item.what_to_do
            )
            for item in view.missing
        ],
        warnings=[ChartWarningOut(code=item.code, message=item.message) for item in view.warnings],
        points=[_chart_point_out(point) for point in view.points],
        n_points=view.n_points,
        table_row_count=len(view.points),
        base_date=view.base_date,
        base_label=view.base_date.isoformat() if view.base_date is not None else None,
        benchmark=ChartBenchmarkOut(
            instrument_id=bench.benchmark_id,
            code=bench.code,
            name=bench.display_name,
            kind=bench.kind,
            return_basis=bench.return_basis,
            price_precision=bench.price_precision,
            source=bench.source,
            status=bench.status,
            status_reason=bench.unavailable_reason,
            is_proxy=bench.is_proxy,
            last_bar_date=bench.last_available_date,
            coverage_pct=bench.coverage_pct,
        ),
        chart_definition_version=CURRENT_CHART_DEFINITION_VERSION,
        build_state=view.build_state,
        definition_version=view.definition_version,
        data_as_of=view.data_as_of,
    )


@router.post(
    "/assets/build",
    status_code=202,
    response_model=AssetBuildAccepted,
    operation_id="buildAssets",
    responses={
        200: {
            "model": AssetBuildFailed,
            "description": "本次构建未执行（行情源无法补拉且缺少行情数据）：无 job 产生，沿用失败构建状态 + missing[] 提示",
        }
    },
)
async def build_assets_endpoint(
    request: Request,
    response: Response,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    payload: Annotated[AssetBuildIn, Body()] = AssetBuildIn(),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> AssetBuildAccepted | JSONResponse:
    """API-082：入队构建/增量更新资产表（202）；单飞复用 / 异参 409。

    任务链：入口 `sync_asset_quotes`（检测缺口 + 行情补拉）→ 链式 `build_assets`；
    202 响应体 `type` 保持 `"build_assets"`，`job_id` 指向入口补拉 job（后续 build job
    通过其 `result_ref=/api/v1/jobs/{id}` 暴露，前端据此续订）。

    缺行情（有本地缓存但**无法补拉**的行情源，且缓存完全没有覆盖资产表窗口）→
    **200 + 失败构建状态 + 提示**，不入队 doomed job（自动触发路径据此静默跳过）。
    live+本地缓存的行情源不再前置拦截：前置补拉完成后仍缺则以 blocked 行 +
    「缺少行情数据，请联系技术支持解决」表达。
    """
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    state = get_state(request)

    if not idempotency_key or not 16 <= len(idempotency_key) <= 128:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            errors=[FieldError("Idempotency-Key", "required", "该操作必须携带幂等键(16~128)")],
        )

    mode: Literal["auto", "full"] = payload.mode
    # request_hash 基于**解析默认值后**的规范 body：缺省 body 与 {"mode":"auto"} 同 key
    # 必须视为同一请求（否则前端省略 body 的重试会误报 422 IDEMPOTENCY_KEY_REUSED）。
    body_json = json.dumps(payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    request_hash = hashlib.sha256(body_json.encode("utf-8")).hexdigest()

    # 缺行情前置：先于幂等 begin 判定（不占用幂等键、不创建 job），见 API-Catalog API-082。
    from stock_review.application.assets import precheck_market_data

    market_data = get_market_data(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        missing = await precheck_market_data(
            session, user_id=user_id, clock=state.clock, market_data=market_data
        )
    if missing is not None:
        failed = AssetBuildFailed(
            message=missing.reason,
            missing=[AssetBuildMissingOut(reason=missing.reason, what_to_do=missing.what_to_do)],
        )
        return JSONResponse(status_code=200, content=failed.model_dump(mode="json"))

    async with state.db.session(user_id=user_id, begin=True) as session:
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

        # 前置 `sync_asset_quotes` 已完成、后续 `build_assets` 仍在跑 → 同参复用/异参 409。
        assets_scope = f"{user_id}:assets"
        active_build = await state.queue.find_active(
            session, kind="build_assets", scope_key=assets_scope
        )
        if active_build is not None:
            if semantic_params(dict(active_build.params)) == {"mode": mode}:
                job_id, reused = active_build.id, True
            else:
                raise ApiError(
                    ErrorCode.JOB_ALREADY_RUNNING,
                    detail="该用户的资产构建正在执行，请稍后重试",
                )
        else:
            # params 必须是解析默认值后的真实 mode（禁止把 auto 写死，否则 full 会被静默复用）。
            job_id, reused = await state.queue.enqueue(
                session,
                kind="sync_asset_quotes",
                user_id=user_id,
                scope_key=assets_scope,
                params={"mode": mode, "follow_up": "build_assets"},
            )
        accepted = AssetBuildAccepted(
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


__all__ = ["router"]
