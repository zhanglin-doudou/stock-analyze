"""一键构建编排（API-083）：rounds → assets → nav → metrics。

- period token 支持 `YYYY-MM`（月）/ `YYYY`（年）/ `YYYY-MM-DD..YYYY-MM-DD`（自定义区间）；
- 单 job 单事务（runner `tenant_tx`）：任一阶段失败整体回滚，重跑即阶段级恢复
  （rounds 确定性 ID 删后重插、assets 指纹/水位线增量、nav UPSERT、metrics UPSERT）；
- 阶段间检查取消标记（API-064 检查点语义），progress 单调不减；
- 业务编排抽到 `report_build.build_period`（CLI 共用）；报告生成前置链复用本 job
  （`params.follow_up="report_generate"`），完成后链式入队 `report_generate` 并
  `result_ref=/api/v1/jobs/{next_job_id}`；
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

_JOB_RESULT_REF_PREFIX = "/api/v1/jobs/"
_REPORT_TYPES = frozenset({"monthly", "annual"})


async def _enqueue_report_follow_up(
    queue: JobQueue,
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    job_id: str,
    params: dict[str, Any],
) -> str:
    """前置重建完成后链式入队 `report_generate`（并发配额排除当前 job）。"""
    report_id = str(params.get("report_id") or "")
    report_type = str(params.get("report_type") or "")
    period = str(params.get("period") or "")
    trigger = str(params.get("trigger") or "manual")
    if not report_id or report_type not in _REPORT_TYPES or not period:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="follow_up=report_generate 需要 report_id 与合法的 report_type/period",
        )
    next_job_id, _reused = await queue.enqueue(
        session,
        kind="report_generate",
        user_id=user_id,
        scope_key=f"{user_id}:report:{report_type}:{period}:{trigger}",
        params={
            "report_id": report_id,
            "type": report_type,
            "period": period,
            "trigger": trigger,
        },
        exclude_job_id=job_id,
    )
    return next_job_id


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
    follow_up = str(params.get("follow_up") or "")
    if follow_up not in {"", "report_generate"}:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail=f"未知后续任务: {follow_up}")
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

    next_job_id: str | None = None
    if follow_up == "report_generate":
        next_job_id = await _enqueue_report_follow_up(
            queue,
            session,
            user_id=user_id,
            job_id=job_id,
            params=params,
        )
        result["next_job_id"] = next_job_id

    await queue.finish(
        session,
        job_id,
        status=JobStatus.SUCCEEDED,
        result=result,
        result_ref=f"{_JOB_RESULT_REF_PREFIX}{next_job_id}" if next_job_id else None,
    )
    return {"job_id": job_id, **result}
