"""人物画像应用层（P1，T-CS-17a，设计 v1.5 §9）。

- 取「覆盖画像期间的最新 succeeded run」，不拼接多个 run；覆盖上界取请求期末与
  本人已构建 exposure 末日中的较小值（当日数据未同步时不判成无覆盖）；
- 无覆盖 run / 无 confirmed 规则只让 rule_consistency 降级（缺失码进 missing[]），其余维度照常计算；
- 维度纯计算在 `stock_core.strategy_persona`；本层只取数、幂等与落库；
- 本人百分位仅在同期历史 ≥6 期时内部计算并写入 `sample._percentile`，API 不返回。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.enums import ImportBatchStatus
from stock_contracts.errors import ApiError, ErrorCode
from stock_contracts.features import FEATURE_VERSION
from stock_contracts.prompts import PERSONA_COMMENT_PROMPT_VERSION
from stock_contracts.strategy_persona import (
    MISSING_LEDGER_COVERAGE_INCOMPLETE,
    MISSING_NO_CONFIRMED_RULES,
    MISSING_NO_EVAL_RUN,
    MISSING_NO_EXPOSURE_DATA,
    MISSING_NO_LEDGER_DATA,
    MISSING_NO_TRADE_CONTEXT,
    MISSING_NO_TRADE_FLAGS,
    MISSING_SNAPSHOT_NOT_BUILT,
    PERSONA_ENGINE_VERSION,
    classify_persona_period,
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
from stock_core.trade_flags import DEFINITION_VERSION as FLAG_DEFINITION_VERSION
from stock_ledger.models import ImportBatch, Trade
from stock_platform.audit import record
from stock_platform.jobs import JobQueue

from stock_review.models import TradeContext, TradeFlag
from stock_review.repositories.persona import PersonaRepository
from stock_review.repositories.report import PromptTemplateRepository
from stock_review.repositories.strategy import StrategyRepository
from stock_review.repositories.strategy_eval import StrategyEvalRepository
from stock_review.trade_flags import is_analyzed_trade, load_flag_config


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


async def diagnose_persona_gap(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date,
    period_end: date,
) -> list[str]:
    """空态诊断（API-158）：区分「数据源缺失」与「只差一次重建」。

    - 期间内没有 exposure → `PERSONA_NO_EXPOSURE_DATA`（先重建资产）；
    - 否则至少要 `PERSONA_SNAPSHOT_NOT_BUILT`（点重建即出图）；
    - 再附上规则维度的前置缺失（无覆盖评估 / 无 confirmed 规则）。
    """
    data_end = await PersonaRepository(session).latest_exposure_date(
        user_id, date_from=period_start, date_to=period_end
    )
    if data_end is None:
        return [MISSING_NO_EXPOSURE_DATA]
    codes = [MISSING_SNAPSHOT_NOT_BUILT]
    run = await StrategyEvalRepository(session).latest_succeeded_run_covering(
        user_id,
        strategy_id=None,
        period_start=period_start,
        period_end=min(period_end, data_end),
        active_only=True,
    )
    if run is None:
        codes.append(MISSING_NO_EVAL_RUN)
        return codes
    rules = await StrategyRepository(session).rules_for_version(
        user_id, run["strategy_id"], run["strategy_version_id"]
    )
    if not any(rule["status"] == "confirmed" and not _source_missing(rule) for rule in rules):
        codes.append(MISSING_NO_CONFIRMED_RULES)
    return codes


async def ledger_coverage_missing(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date,
    period_end: date,
) -> list[str]:
    """账单缺口检查（API-158）：画像依赖的流水是否覆盖该期间。

    覆盖优先取成功导入批次的 `ranges.from/to`（期间内没交易并不等于漏账单）；
    没有任何批次时退回 `ledger.trade` 的日期区间。任一边界未覆盖 → 覆盖不全；
    完全没有流水也没有批次 → 没有账单。
    """
    batch_from, batch_to = (
        await session.execute(
            select(
                func.min(ImportBatch.ranges["from"].astext),
                func.max(ImportBatch.ranges["to"].astext),
            ).where(
                ImportBatch.user_id == user_id,
                ImportBatch.status == ImportBatchStatus.SUCCEEDED.value,
                ImportBatch.revoked_at.is_(None),
            )
        )
    ).one()
    if batch_to is None:
        trade_from, trade_to, trade_count = (
            await session.execute(
                select(
                    func.min(Trade.trade_date),
                    func.max(Trade.trade_date),
                    func.count(),
                ).where(Trade.user_id == user_id, Trade.deleted_at.is_(None))
            )
        ).one()
        if not trade_count:
            return [MISSING_NO_LEDGER_DATA]
        batch_from, batch_to = trade_from, trade_to
    covered_from = date.fromisoformat(str(batch_from or batch_to))
    covered_to = date.fromisoformat(str(batch_to))
    if covered_to < period_end or covered_from > period_start:
        return [MISSING_LEDGER_COVERAGE_INCOMPLETE]
    return []


async def trade_context_missing(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date,
    period_end: date,
) -> list[str]:
    """逐笔上下文缺口（API-158）：该期间没有任何 `review.trade_context` 行。"""
    count = await session.scalar(
        select(func.count())
        .select_from(TradeContext)
        .where(
            TradeContext.user_id == user_id,
            TradeContext.trade_date >= period_start,
            TradeContext.trade_date <= period_end,
        )
    )
    return [] if count else [MISSING_NO_TRADE_CONTEXT]


async def trade_flags_missing(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date,
    period_end: date,
) -> list[str]:
    """账单旗标缺口（API-158）：期间内有可分析流水，但当前口径下没有任何旗标行。

    判定与构建端同口径：只有 `is_analyzed_trade` 的流水才应产生旗标；读路径按
    `definition_version` + 用户当前 `flags_hash` 过滤（与 API-095/111 一致），
    避免用旧阈值行冒充「已同步」。
    """
    trades = await session.scalars(
        select(Trade).where(
            Trade.user_id == user_id,
            Trade.deleted_at.is_(None),
            Trade.trade_date >= period_start,
            Trade.trade_date <= period_end,
        )
    )
    if not any(is_analyzed_trade(trade) for trade in trades):
        return []
    _, flags_hash = await load_flag_config(session, user_id)
    count = await session.scalar(
        select(func.count())
        .select_from(TradeFlag)
        .where(
            TradeFlag.user_id == user_id,
            TradeFlag.definition_version == FLAG_DEFINITION_VERSION,
            TradeFlag.flags_hash == flags_hash,
            TradeFlag.trade_date >= period_start,
            TradeFlag.trade_date <= period_end,
        )
    )
    return [] if count else [MISSING_NO_TRADE_FLAGS]


async def _prepare_persona_snapshot(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date,
    period_end: date,
) -> dict[str, Any]:
    """纯计算画像快照内容（不写库、不审计），供落库与短评生成共用。"""
    if period_start > period_end:
        raise _invalid("period_start 不能晚于 period_end")

    eval_repo = StrategyEvalRepository(session)
    run = await eval_repo.latest_succeeded_run_covering(
        user_id,
        strategy_id=None,
        period_start=period_start,
        period_end=await _coverage_end(
            session, user_id=user_id, period_start=period_start, period_end=period_end
        ),
        active_only=True,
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
    # 解耦：无覆盖评估/无确认规则只影响 rule_consistency，其余维度照常按本地数据计算。
    exposures = await persona_repo.load_exposures(
        user_id, date_from=period_start, date_to=period_end
    )
    entries = await persona_repo.load_entries(user_id, date_from=period_start, date_to=period_end)
    exits = await persona_repo.load_exits(user_id, date_from=period_start, date_to=period_end)
    rounds = await persona_repo.load_rounds(user_id, date_from=period_start, date_to=period_end)
    flags = await persona_repo.load_flag_hits(user_id, date_from=period_start, date_to=period_end)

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
        period_kind=classify_persona_period(period_start, period_end),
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

    return {
        "status": result.status,
        "engine_version": PERSONA_ENGINE_VERSION,
        "features_version": FEATURE_VERSION,
        "inputs_hash": inputs_hash,
        "sample": sample,
        "dimensions": result.dimensions,
        "tags": list(result.tags),
        "comparison": {},
        "missing": list(result.missing),
    }


#: 短评列默认值（未生成路径只写 status）。
_DEFAULT_COMMENT_FIELDS: dict[str, Any] = {
    "llm_comment_status": "not_generated",
    "llm_comment_text": None,
    "llm_comment_reason_code": None,
    "llm_comment_prompt_hash": None,
    "llm_comment_prompt_version": None,
    "llm_comment_provider": None,
    "llm_comment_model": None,
    "llm_comment_generated_at": None,
}


async def build_and_store_persona(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date,
    period_end: date,
    now: datetime,
    request_id: str | None = None,
    comment_fields: Mapping[str, Any] | None = None,
    use_llm: bool | None = None,
) -> dict[str, Any]:
    """组装并幂等落库一张画像快照（同期间/同输入复用同一行，含短评列）。"""
    prepared = await _prepare_persona_snapshot(
        session, user_id=user_id, period_start=period_start, period_end=period_end
    )
    comment = dict(_DEFAULT_COMMENT_FIELDS)
    if comment_fields:
        comment.update(comment_fields)
    snapshot = await PersonaRepository(session).upsert_snapshot(
        user_id=user_id,
        period_start=period_start,
        period_end=period_end,
        status=prepared["status"],
        engine_version=prepared["engine_version"],
        features_version=prepared["features_version"],
        inputs_hash=prepared["inputs_hash"],
        sample=prepared["sample"],
        dimensions=prepared["dimensions"],
        tags=prepared["tags"],
        comparison=prepared["comparison"],
        missing=prepared["missing"],
        computed_at=now,
        **comment,
    )
    meta: dict[str, Any] = {
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "status": prepared["status"],
        "comment_status": comment["llm_comment_status"],
    }
    if use_llm is not None:
        meta["use_llm"] = use_llm
    await record(
        session,
        action="persona.build",
        actor_id=user_id,
        target_type="persona_snapshot",
        target_id=str(snapshot["persona_id"]),
        meta=meta,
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
    year: int | None = None,
    dedupe: bool = False,
) -> tuple[list[dict[str, Any]], tuple[datetime, uuid.UUID] | None]:
    rows = await PersonaRepository(session).list_history(
        user_id, limit=limit, cursor=cursor, year=year, dedupe=dedupe
    )
    items = rows[:limit]
    next_cursor = None
    if len(rows) > limit and items:
        next_cursor = (items[-1]["computed_at"], items[-1]["persona_id"])
    return items, next_cursor


def _comment_fields_disabled() -> dict[str, Any]:
    return {
        "llm_comment_status": "disabled",
        "llm_comment_text": None,
        "llm_comment_reason_code": None,
        "llm_comment_prompt_hash": None,
        "llm_comment_prompt_version": None,
        "llm_comment_provider": None,
        "llm_comment_model": None,
        "llm_comment_generated_at": None,
    }


def _comment_fields_unavailable(
    reason_code: str,
    *,
    prompt_hash: str | None = None,
    prompt_version: str | None = None,
    provider: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    return {
        "llm_comment_status": "unavailable",
        "llm_comment_text": None,
        "llm_comment_reason_code": reason_code,
        "llm_comment_prompt_hash": prompt_hash,
        "llm_comment_prompt_version": prompt_version,
        "llm_comment_provider": provider,
        "llm_comment_model": model,
        "llm_comment_generated_at": None,
    }


def _stored_prompt_hash(value: str | None) -> str | None:
    """快照列 `llm_comment_prompt_hash` 为 VARCHAR(64)：存裸 sha256 hex（去掉 `sha256:` 前缀）。"""
    if not value:
        return None
    return value.removeprefix("sha256:")


async def _generate_comment_fields(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    prepared: Mapping[str, Any],
    period_start: date,
    period_end: date,
    now: datetime,
    comment_generator: Any,
) -> dict[str, Any]:
    """调用注入的短评生成器（delivery），任何异常/失败都降级为 unavailable。"""
    if comment_generator is None:
        return _comment_fields_unavailable(
            "LLM_NOT_CONFIGURED", prompt_version=PERSONA_COMMENT_PROMPT_VERSION
        )
    override = await PromptTemplateRepository(session).get(user_id, "persona", "comment")
    template = str(override["content"]) if override is not None else None
    try:
        result = await comment_generator.generate(
            snapshot=prepared,
            period_start=period_start,
            period_end=period_end,
            user_prompt_template=template,
        )
    except Exception:  # 短评失败绝不阻断画像构建
        return _comment_fields_unavailable(
            "LLM_UNAVAILABLE", prompt_version=PERSONA_COMMENT_PROMPT_VERSION
        )
    if result.status == "ok":
        return {
            "llm_comment_status": "ok",
            "llm_comment_text": result.text,
            "llm_comment_reason_code": None,
            "llm_comment_prompt_hash": _stored_prompt_hash(result.prompt_hash),
            "llm_comment_prompt_version": result.prompt_version,
            "llm_comment_provider": result.provider,
            "llm_comment_model": result.model,
            "llm_comment_generated_at": now,
        }
    return _comment_fields_unavailable(
        result.reason_code or "LLM_UNAVAILABLE",
        prompt_hash=_stored_prompt_hash(result.prompt_hash),
        prompt_version=result.prompt_version,
        provider=result.provider,
        model=result.model,
    )


async def run_persona_job(
    queue: JobQueue,
    session: AsyncSession,
    job: Mapping[str, Any],
    clock: Any,
    comment_generator: Any = None,
) -> dict[str, Any]:
    """worker `persona_build`：读 P0/P1 本地表 → 组装 →（可选）短评 → 幂等落库。

    - `params.use_llm` 缺省按 `false`（不调用 LLM，短评列 `disabled`）；
    - 取消安全点在 LLM 调用前：已取消则不调用 LLM、不落库；
    - 短评失败/超时/未配置只写 `unavailable` + `reason_code`，job 仍 succeeded。
    """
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
    use_llm = params.get("use_llm") is True

    if await queue.is_cancel_requested(session, job_id):
        await queue.finish(session, job_id, status=JobStatus.CANCELLED, result={"cancelled": True})
        return {"job_id": job_id, "status": "cancelled"}

    now = clock.now()
    try:
        prepared = await _prepare_persona_snapshot(
            session,
            user_id=user_id,
            period_start=period_start,
            period_end=period_end,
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

    # 取消安全点：LLM 调用前；取消时不调用 LLM、不落快照。
    if await queue.is_cancel_requested(session, job_id):
        await queue.finish(session, job_id, status=JobStatus.CANCELLED, result={"cancelled": True})
        return {"job_id": job_id, "status": "cancelled"}

    if use_llm:
        comment = await _generate_comment_fields(
            session,
            user_id=user_id,
            prepared=prepared,
            period_start=period_start,
            period_end=period_end,
            now=now,
            comment_generator=comment_generator,
        )
        # LLM 返回后再查一次取消：用户已取消则丢弃结果、不落库。
        if await queue.is_cancel_requested(session, job_id):
            await queue.finish(
                session, job_id, status=JobStatus.CANCELLED, result={"cancelled": True}
            )
            return {"job_id": job_id, "status": "cancelled"}
    else:
        comment = _comment_fields_disabled()

    snapshot = await PersonaRepository(session).upsert_snapshot(
        user_id=user_id,
        period_start=period_start,
        period_end=period_end,
        status=prepared["status"],
        engine_version=prepared["engine_version"],
        features_version=prepared["features_version"],
        inputs_hash=prepared["inputs_hash"],
        sample=prepared["sample"],
        dimensions=prepared["dimensions"],
        tags=prepared["tags"],
        comparison=prepared["comparison"],
        missing=prepared["missing"],
        computed_at=now,
        **comment,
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
            "status": prepared["status"],
            "use_llm": use_llm,
            "comment_status": comment["llm_comment_status"],
        },
    )
    comment_status = str(comment["llm_comment_status"])
    await queue.finish(
        session,
        job_id,
        status=JobStatus.SUCCEEDED,
        result={
            "persona_id": str(snapshot["persona_id"]),
            "status": snapshot["status"],
            "comment_status": comment_status,
        },
        result_ref=str(snapshot["persona_id"]),
    )
    return {
        "job_id": job_id,
        "status": "succeeded",
        "persona_id": str(snapshot["persona_id"]),
        "comment_status": comment_status,
    }


__all__ = [
    "build_and_store_persona",
    "diagnose_persona_gap",
    "get_persona",
    "ledger_coverage_missing",
    "list_persona_history",
    "run_persona_job",
    "trade_context_missing",
    "trade_flags_missing",
]
