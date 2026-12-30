"""报告前置数据构建（2026-12-13 报告设计）：rounds → assets → nav → metrics。

从 `rebuild_period_job` 抽取的共享编排：API-083 一键构建与 CLI 共用；
报告生成改为链式前置 `rebuild_period` 复用本编排（`report_generate` 不再
内嵌调用），保证报告读到的是同一口径的最新数据。

与 job 的边界：
- 本函数只做业务编排，不碰 `platform.job`（不 finish/progress）；
- 调用方通过 `checkpoint(percent, stage)` 上报进度并检查取消；返回 `True` 时
  函数立即返回 `{"cancelled": True}`，由调用方收口取消终态；
- 单事务由调用方（runner `tenant_tx`）保证，本函数不提交/回滚。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.clock import Clock
from stock_contracts.errors import ApiError, ErrorCode
from stock_platform.ports import MarketDataSource

from stock_review.application.assets import build_assets
from stock_review.application.metrics import batch_metrics
from stock_review.application.nav import compute_and_store_nav
from stock_review.application.rebuild import parse_period, rebuild_rounds_for_user
from stock_review.metrics.context import period_is_cacheable
from stock_review.metrics.persist import persist_outcome
from stock_review.repositories.metrics import MetricResultRepository

logger = logging.getLogger(__name__)

Checkpoint = Callable[[int, str], Awaitable[bool]]

__all__ = ["Checkpoint", "build_period"]


def _jsonable(value: Any) -> str | None:
    return None if value is None else value.isoformat()


async def build_period(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    market_data: MarketDataSource,
    period: str,
    include_exploratory: bool = False,
    rf_annual: Decimal = Decimal("0.015"),
    checkpoint: Checkpoint | None = None,
    quotes_pull_attempted: bool = False,
) -> dict[str, Any]:
    """按 `period` 构建 rounds/assets/nav/metrics；取消返回 `{"cancelled": True}`。

    `quotes_pull_attempted` 由 API-083 前置 `sync_asset_quotes` 透传（仅影响缺行情提示）；
    `report_generate` 不拉取行情，保持默认 False。
    """
    if not period:
        raise ApiError(
            ErrorCode.INVALID_PERIOD,
            detail="build_period 需要 period(YYYY-MM / YYYY / YYYY-MM-DD..YYYY-MM-DD)",
        )
    period_start, period_end = parse_period(period, today=clock.today())
    cacheable = period_is_cacheable(period)

    async def _checkpoint(percent: int, stage: str) -> bool:
        return False if checkpoint is None else await checkpoint(percent, stage)

    # 阶段①：rounds（period = 脏窗口；受影响证券全历史重建）
    if await _checkpoint(10, "rounds"):
        return {"cancelled": True}
    rounds = await rebuild_rounds_for_user(
        session,
        user_id=user_id,
        clock=clock,
        scope="period",
        period_start=period_start,
        period_end=period_end,
    )

    # 阶段②：assets（auto 增量；指纹/水位线无变化 → no-op）
    if await _checkpoint(40, "assets"):
        return {"cancelled": True}
    assets = await build_assets(
        session,
        user_id=user_id,
        clock=clock,
        market_data=market_data,
        mode="auto",
        quotes_pull_attempted=quotes_pull_attempted,
    )

    # 阶段③：nav（消费同事务 asset_daily）
    if await _checkpoint(60, "nav"):
        return {"cancelled": True}
    nav = await compute_and_store_nav(
        session,
        user_id=user_id,
        period_start=period_start,
        period_end=period_end,
        market_data=market_data,
        clock=clock,
    )

    # 阶段④：metrics（默认核心 10；状态矩阵由引擎评估，blocked/stale 不硬算）
    if await _checkpoint(85, "metrics"):
        return {"cancelled": True}
    batch = await batch_metrics(
        session,
        user_id=user_id,
        clock=clock,
        market_data=market_data,
        rf_annual=rf_annual,
        period=period,
        date_from=None,
        date_to=None,
        benchmark=None,
        ids=None,
        domain=None,
        include_exploratory=include_exploratory,
    )

    # 交叉断言：指标 data_as_of 不得晚于资产口径（同一事务内同一 asset_daily）。
    if assets.data_as_of is not None and batch.data_as_of > assets.data_as_of:
        raise ApiError(
            ErrorCode.INTERNAL_ERROR,
            detail=(
                f"口径分叉：metrics data_as_of {batch.data_as_of} 晚于 "
                f"assets data_as_of {assets.data_as_of}"
            ),
        )

    repository = MetricResultRepository(session)
    persisted = 0
    statuses: dict[str, int] = {}
    for outcome in batch.all_outcomes:
        statuses[outcome.status] = statuses.get(outcome.status, 0) + 1
        if not cacheable:
            continue
        try:
            async with session.begin_nested():
                if await persist_outcome(repository, user_id, outcome, force=True):
                    persisted += 1
        except Exception:
            logger.warning("build_period persist failed: %s", outcome.metric_id, exc_info=True)

    logger.info(
        "build_period metrics: period=%s computed=%d persisted=%d statuses=%s",
        period,
        len(batch.all_outcomes),
        persisted,
        statuses,
    )
    degraded_outcomes = [
        f"{outcome.metric_id}:{outcome.status}:{outcome.reason}"
        for outcome in batch.all_outcomes
        if outcome.status != "ok" or outcome.sample_status != "ok"
    ]
    if degraded_outcomes:
        logger.warning(
            "build_period metrics non-ok: period=%s details=%s", period, degraded_outcomes
        )

    return {
        "period": period,
        "include_exploratory": include_exploratory,
        "rounds": {
            "rounds_total": rounds.rounds_total,
            "rounds_closed": rounds.rounds_closed,
            "rounds_open": rounds.rounds_open,
        },
        "assets": {
            "mode": assets.mode,
            "rows_written": assets.rows_written,
            "status": assets.status,
            "data_as_of": _jsonable(assets.data_as_of),
        },
        "nav": {
            "status": "blocked" if nav.blocked_reasons else ("degraded" if nav.degraded else "ok"),
        },
        "metrics": {
            "computed": len(batch.all_outcomes),
            "persisted": persisted,
            "statuses": statuses,
            "data_as_of": _jsonable(batch.data_as_of),
        },
    }
