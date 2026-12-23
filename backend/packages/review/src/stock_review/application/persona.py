"""人物画像应用层（P1，T-CS-17a，设计 v1.5 §9）。

- 取「覆盖画像期间的最新 succeeded run」，不拼接多个 run；覆盖上界取请求期末与
  本人已构建 exposure 末日中的较小值（当日数据未同步时不判成无覆盖）；
- 无覆盖 run / 无 confirmed 规则 → `insufficient`；部分维度样本不足 → `partial`；
- 维度纯计算在 `stock_core.strategy_persona`；本层只取数、幂等与落库；
- 本人百分位仅在同期历史 ≥6 期时内部计算并写入 `sample._percentile`，API 不返回。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.errors import ApiError, ErrorCode
from stock_contracts.features import FEATURE_VERSION
from stock_contracts.strategy_eval import classify_period
from stock_contracts.strategy_persona import (
    MISSING_NO_CONFIRMED_RULES,
    MISSING_NO_EVAL_RUN,
    PERSONA_ENGINE_VERSION,
)
from stock_core.strategy_persona import (
    ClosedRound,
    EntryPoint,
    ExitPoint,
    ExposureDay,
    PersonaResult,
    RuleSummary,
    build_persona,
    compute_persona_inputs_hash,
    percentile_rank,
)
from stock_platform.audit import record
from stock_platform.jobs import JobQueue

from stock_review.repositories.persona import PersonaRepository
from stock_review.repositories.strategy import StrategyRepository
from stock_review.repositories.strategy_eval import StrategyEvalRepository


def _invalid(detail: str) -> ApiError:
    return ApiError(ErrorCode.VALIDATION_ERROR, detail=detail)


def _source_missing(rule: Mapping[str, Any]) -> bool:
    span = rule.get("source_span") or {}
    return bool(isinstance(span, Mapping) and span.get("source_missing"))


def _rule_summary(run: Mapping[str, Any] | None) -> RuleSummary | None:
    if run is None:
        return None
    summary = run.get("summary") or {}
    try:
        return RuleSummary(
            measurable=int(summary.get("M") or 0),
            passed=int(summary.get("N") or 0),
            rule_coverage=int(summary.get("rule_coverage") or 0),
            data_coverage=int(summary.get("data_coverage") or 0),
        )
    except (TypeError, ValueError):  # pragma: no cover - JSONB 由引擎写入
        return None


def _exposure_day(row: Any) -> ExposureDay:
    return ExposureDay(
        position_ratio_units=row.position_ratio_units,
        cash_ratio_units=row.cash_ratio_units,
        top1_equity_units=row.top1_mv_equity_units,
        top3_equity_units=row.top3_mv_equity_units,
        hhi_equity_units=row.hhi_equity_units,
        industry_top1_units=row.industry_top1_units,
        industry_status="pit" if row.industry_top1_units is not None else "missing",
    )


def _entry_point(row: Any) -> EntryPoint:
    return EntryPoint(
        ret_20d_pre_units=row.ret_20d_pre_units,
        up_streak_pre=row.up_streak_pre,
        dist_high_20_units=row.dist_high_20_units,
    )


def _exit_point(row: Any) -> ExitPoint:
    return ExitPoint(
        ret_vs_cost_units=row.ret_vs_cost_units,
        first_hit=row.first_hit,
        days_to_stop=row.days_to_stop,
        mfe_pct_units=row.mfe_pct_units,
        mae_pct_units=row.mae_pct_units,
        holding_trading_days=row.holding_trading_days,
    )


async def _coverage_end(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date,
    period_end: date,
) -> date:
    """覆盖判定用的期末：请求期末与本人已构建日频数据的末日取较小值。

    评估 run 的 `period_end` 只会到最近一次评估时的数据日；默认期间「年初~当日」
    在当日行情/账单尚未同步时会永远差一天，若严格要求 `run.period_end >= 请求期末`
    就会被判成无覆盖（`PERSONA_NO_EVAL_RUN`），与实际样本充足矛盾。
    """
    data_end = await PersonaRepository(session).latest_exposure_date(
        user_id, date_from=period_start, date_to=period_end
    )
    return period_end if data_end is None else min(period_end, data_end)


async def ensure_persona_buildable(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date,
    period_end: date,
) -> None:
    """画像前置校验：无已完成覆盖 run 且存在 queued/running 评估 → 409。

    避免「评估刚入队就重建画像」写出 insufficient 空快照；已有 completed run 时
    正常放行，后续取最新 completed run（不等待在途评估）。
    """
    eval_repo = StrategyEvalRepository(session)
    run = await eval_repo.latest_succeeded_run_covering(
        user_id,
        strategy_id=None,
        period_start=period_start,
        period_end=await _coverage_end(
            session, user_id=user_id, period_start=period_start, period_end=period_end
        ),
    )
    if run is not None:
        return
    active = await eval_repo.find_active_run(user_id)
    if active is not None:
        raise ApiError(
            ErrorCode.STRATEGY_EVAL_IN_PROGRESS,
            detail="存在排队/执行中的策略评估，请完成后再重建画像",
        )


async def build_and_store_persona(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date,
    period_end: date,
    now: datetime,
    request_id: str | None = None,
) -> dict[str, Any]:
    """组装并幂等落库一张画像快照（同期间/同输入复用同一行）。"""
    if period_start > period_end:
        raise _invalid("period_start 不能晚于 period_end")

    await ensure_persona_buildable(
        session, user_id=user_id, period_start=period_start, period_end=period_end
    )

    eval_repo = StrategyEvalRepository(session)
    run = await eval_repo.latest_succeeded_run_covering(
        user_id,
        strategy_id=None,
        period_start=period_start,
        period_end=await _coverage_end(
            session, user_id=user_id, period_start=period_start, period_end=period_end
        ),
    )
    coverage_missing: str | None = None
    rule_summary: RuleSummary | None = None
    if run is None:
        coverage_missing = MISSING_NO_EVAL_RUN
    else:
        strategy_repo = StrategyRepository(session)
        rules = await strategy_repo.rules_for_version(
            user_id, run["strategy_id"], run["strategy_version_id"]
        )
        confirmed = [
            rule for rule in rules if rule["status"] == "confirmed" and not _source_missing(rule)
        ]
        if not confirmed:
            coverage_missing = MISSING_NO_CONFIRMED_RULES
        else:
            rule_summary = _rule_summary(run)

    persona_repo = PersonaRepository(session)
    exposures = (
        await persona_repo.load_exposures(user_id, date_from=period_start, date_to=period_end)
        if coverage_missing is None
        else []
    )
    entries = (
        await persona_repo.load_entries(user_id, date_from=period_start, date_to=period_end)
        if coverage_missing is None
        else []
    )
    exits = (
        await persona_repo.load_exits(user_id, date_from=period_start, date_to=period_end)
        if coverage_missing is None
        else []
    )
    rounds = (
        await persona_repo.load_rounds(user_id, date_from=period_start, date_to=period_end)
        if coverage_missing is None
        else []
    )
    flags = (
        await persona_repo.load_flag_hits(user_id, date_from=period_start, date_to=period_end)
        if coverage_missing is None
        else []
    )

    result: PersonaResult = build_persona(
        exposures=[_exposure_day(row) for row in exposures],
        entries=[_entry_point(row) for row in entries],
        exits=[_exit_point(row) for row in exits],
        rounds=[
            ClosedRound(
                holding_days=int(row.holding_days),
                return_rate_units=int(row.return_rate_units),
            )
            for row in rounds
        ],
        flags=flags,
        rule_summary=rule_summary,
        period_kind=classify_period(period_start, period_end),
        coverage_missing=coverage_missing,
    )

    inputs_hash = compute_persona_inputs_hash(
        period_start=period_start,
        period_end=period_end,
        engine_version=PERSONA_ENGINE_VERSION,
        features_version=FEATURE_VERSION,
        run_id=str(run["run_id"]) if run is not None else None,
        run_inputs_hash=str(run["inputs_hash"]) if run is not None else None,
        strategy_version_id=str(run["strategy_version_id"]) if run is not None else None,
    )
    existing = await persona_repo.get_exact(
        user_id,
        period_start=period_start,
        period_end=period_end,
        engine_version=PERSONA_ENGINE_VERSION,
        inputs_hash=inputs_hash,
    )
    prior = await persona_repo.prior_samples(
        user_id,
        period_start=period_start,
        period_end=period_end,
        exclude_id=existing["persona_id"] if existing is not None else None,
    )
    history = [item.get("_scalars") or {} for item in prior]
    internal_percentile: dict[str, int] = {}
    for key, value in result.internal_scalars.items():
        samples = [item[key] for item in history if isinstance(item.get(key), int)]
        rank = percentile_rank(value, samples)
        if rank is not None:
            internal_percentile[key] = rank

    sample = dict(result.sample)
    sample["_scalars"] = result.internal_scalars
    sample["_percentile"] = internal_percentile
    sample["_history_n"] = len(prior)

    snapshot = await persona_repo.upsert_snapshot(
        user_id=user_id,
        period_start=period_start,
        period_end=period_end,
        status=result.status,
        engine_version=PERSONA_ENGINE_VERSION,
        features_version=FEATURE_VERSION,
        inputs_hash=inputs_hash,
        sample=sample,
        dimensions=result.dimensions,
        tags=list(result.tags),
        comparison={},
        missing=list(result.missing),
        computed_at=now,
    )
    await record(
        session,
        action="persona.build",
        actor_id=user_id,
        target_type="persona_snapshot",
        target_id=str(snapshot["persona_id"]),
        meta={
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "status": result.status,
        },
        request_id=request_id,
    )
    return snapshot


async def get_persona(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date | None,
    period_end: date | None,
) -> dict[str, Any] | None:
    """API-158：指定期间取同期最新快照；未指定取本人最新快照。"""
    if (period_start is None) != (period_end is None):
        raise _invalid("period_start 与 period_end 必须同时提供")
    repo = PersonaRepository(session)
    if period_start is None or period_end is None:
        return await repo.latest(user_id)
    if period_start > period_end:
        raise _invalid("period_start 不能晚于 period_end")
    snapshot = await repo.latest_for_period(
        user_id, period_start=period_start, period_end=period_end
    )
    if snapshot is not None:
        return snapshot
    return await repo.latest_covering(user_id, period_start=period_start, period_end=period_end)


async def list_persona_history(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    limit: int,
    cursor: tuple[datetime, uuid.UUID] | None,
) -> tuple[list[dict[str, Any]], tuple[datetime, uuid.UUID] | None]:
    rows = await PersonaRepository(session).list_history(user_id, limit=limit, cursor=cursor)
    items = rows[:limit]
    next_cursor = None
    if len(rows) > limit and items:
        next_cursor = (items[-1]["computed_at"], items[-1]["persona_id"])
    return items, next_cursor


async def run_persona_job(
    queue: JobQueue,
    session: AsyncSession,
    job: Mapping[str, Any],
    clock: Any,
) -> dict[str, Any]:
    """worker `persona_build`：读 P0/P1 本地表 → 组装 → 幂等落库。"""
    from stock_contracts.enums import JobStatus

    user_id = uuid.UUID(str(job["user_id"]))
    job_id = str(job["id"])
    params: dict[str, Any] = dict(job.get("params") or {})
    try:
        period_start = date.fromisoformat(str(params["period_start"]))
        period_end = date.fromisoformat(str(params["period_end"]))
    except (KeyError, ValueError):
        detail = "persona_build 需要合法 period_start/period_end"
        await queue.finish(
            session,
            job_id,
            status=JobStatus.FAILED,
            result={},
            error_code=ErrorCode.VALIDATION_ERROR.value,
            error={"code": ErrorCode.VALIDATION_ERROR.value, "detail": detail},
        )
        return {"job_id": job_id, "status": "failed"}
    if await queue.is_cancel_requested(session, job_id):
        await queue.finish(session, job_id, status=JobStatus.CANCELLED, result={"cancelled": True})
        return {"job_id": job_id, "status": "cancelled"}

    now = clock.now()
    try:
        snapshot = await build_and_store_persona(
            session,
            user_id=user_id,
            period_start=period_start,
            period_end=period_end,
            now=now,
        )
    except ApiError as exc:
        error_code = exc.code.value if exc.code is not None else ErrorCode.VALIDATION_ERROR.value
        detail = exc.detail or "画像构建失败"
        await queue.finish(
            session,
            job_id,
            status=JobStatus.FAILED,
            result={},
            error_code=error_code,
            error={"code": error_code, "detail": detail[:500]},
        )
        return {"job_id": job_id, "status": "failed", "error_code": error_code}

    if await queue.is_cancel_requested(session, job_id):
        await queue.finish(session, job_id, status=JobStatus.CANCELLED, result={"cancelled": True})
        return {"job_id": job_id, "status": "cancelled"}

    await queue.finish(
        session,
        job_id,
        status=JobStatus.SUCCEEDED,
        result={
            "persona_id": str(snapshot["persona_id"]),
            "status": snapshot["status"],
        },
        result_ref=str(snapshot["persona_id"]),
    )
    return {
        "job_id": job_id,
        "status": "succeeded",
        "persona_id": str(snapshot["persona_id"]),
    }


__all__ = [
    "build_and_store_persona",
    "get_persona",
    "list_persona_history",
    "run_persona_job",
]
