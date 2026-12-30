"""一键构建编排（API-083）：rounds → assets → nav → metrics。

- period token 支持 `YYYY-MM`（月）/ `YYYY`（年）/ `YYYY-MM-DD..YYYY-MM-DD`（自定义区间）；
- 单 job 单事务（runner `tenant_tx`）：任一阶段失败整体回滚，重跑即阶段级恢复
  （rounds 确定性 ID 删后重插、assets 指纹/水位线增量、nav UPSERT、metrics UPSERT）；
- 阶段间检查取消标记（API-064 检查点语义），progress 单调不减；
- 业务编排已抽到 `report_build.build_period`，与 worker `report_generate` 共用；
- metrics 阶段消费同一事务内的 asset_daily/nav —— 与 /nav 同一资产口径；
- 物化含 blocked/stale 状态行（`persist_outcome(force=True)`），非 ok 不硬算数值；
  自定义区间不落 `metric_result`（无界缓存）。
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.clock import Clock
from stock_contracts.enums import JobStatus
from stock_contracts.errors import ApiError, ErrorCode
from stock_platform.jobs import JobQueue
from stock_platform.ports import MarketDataSource

from stock_review.application.report_build import build_period

__all__ = ["rebuild_period_job"]


async def rebuild_period_job(
    queue: JobQueue,
    session: AsyncSession,
    job: dict[str, Any],
    clock: Clock,
    market_data: MarketDataSource,
) -> dict[str, Any]:
    """worker handler：rounds(10) → assets(40) → nav(60) → metrics(85) → finish(100)。"""
    user_id = uuid.UUID(str(job["user_id"]))
    job_id = str(job["id"])
    params: dict[str, Any] = dict(job.get("params") or {})
    period = str(params.get("period") or "")
    include_exploratory = bool(params.get("include_exploratory", False))
    rf_annual = Decimal(str(params.get("rf_annual") or "0.015"))
    quotes_pull_attempted = bool(params.get("quotes_pull_attempted", False))
    if not period:
        raise ApiError(
            ErrorCode.INVALID_PERIOD,
            detail="rebuild_period 需要 period(YYYY-MM / YYYY / YYYY-MM-DD..YYYY-MM-DD)",
        )

    async def checkpoint(percent: int, stage: str) -> bool:
        await queue.progress_committed(user_id, job_id, percent=percent, stage=stage)
        if await queue.is_cancel_requested(session, job_id):
            await queue.finish(
                session, job_id, status=JobStatus.CANCELLED, result={"cancelled": True}
            )
            return True
        return False

    result = await build_period(
        session,
        user_id=user_id,
        clock=clock,
        market_data=market_data,
        period=period,
        include_exploratory=include_exploratory,
        rf_annual=rf_annual,
        checkpoint=checkpoint,
        quotes_pull_attempted=quotes_pull_attempted,
    )
    if result.get("cancelled"):
        return {"job_id": job_id, "cancelled": True}

    await queue.finish(session, job_id, status=JobStatus.SUCCEEDED, result=result)
    return {"job_id": job_id, **result}
