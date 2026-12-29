"""策略评估应用层（P1，T-CS-16c）：run 生命周期、判定编排、结果/证据落库。

边界：
- 只读 P0/P1 本地表（`review.*` / `market.daily_bar` / `ledger.trade`），不联网。
- 判定纯逻辑在 `stock_core.strategy_eval`；本层负责取数、幂等/复用、状态机与事务。
- 写操作同事务落审计（`strategy.eval.create` / `strategy.eval.cancel`），不写正文。
- worker 提交前检查 `platform.job.cancel_requested`：命中则回滚（不写结果）并写 cancelled。
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.errors import ApiError, ErrorCode
from stock_contracts.features import FEATURE_VERSION, MissingCode
from stock_contracts.strategy_eval import (
    ENGINE_VERSION,
    MISSING_BUY_REASON_EMPTY,
    classify_period,
)
from stock_contracts.strategy_rules import RULE_BY_TYPE, RULE_CATALOG_VERSION
from stock_core.strategy_eval import (
    MISSING_NO_BAR,
    SAMPLE_STATUS_BLOCKED,
    SAMPLE_STATUS_MISSING,
    SAMPLE_STATUS_OK,
    EvalSample,
    RuleEvaluation,
    StopRecompute,
    aggregate_summary,
    complete_months,
    compute_inputs_hash,
    compute_rules_hash,
    evaluate_rule,
    month_keys,
    recompute_stop_execution,
    rescale_units,
)
from stock_ledger.corporate_actions import is_corporate_action
from stock_ledger.models import Trade
from stock_platform.audit import record
from stock_platform.jobs import JobQueue
from stock_platform.market_models import DailyBar

from stock_review.application.trade_context import CONTEXT_DEFINITION_VERSION
from stock_review.models import TradeContext
from stock_review.repositories.assets import AssetRepository
from stock_review.repositories.holdings import (
    HoldingDailyRepository,
    PortfolioExposureRepository,
    TradePositionSnapshotRepository,
)
from stock_review.repositories.rounds import RoundRepository
from stock_review.repositories.strategy import StrategyRepository
from stock_review.repositories.strategy_eval import StrategyEvalRepository

HOLDING_API = "/api/v1/holdings/daily"
EXPOSURE_API = "/api/v1/portfolio/exposure"
ROUND_API = "/api/v1/rounds"
TRADE_API = "/api/v1/trades"

#: 期间来源为月/季/年/自定义；`complete_months` 只在 R11 使用。
_PERIOD_SCOPE = {"daily", "per_trade", "per_closed_trade", "period"}


@dataclass(frozen=True, slots=True)
class _Context:
    """评估所需的上下文（文档 / 版本 / 确认规则 / P0 水位线）。"""

    document: dict[str, Any]
    version: dict[str, Any]
    rules: tuple[dict[str, Any], ...]
    state: Any
    rules_hash: str
    inputs_hash: str
    period_kind: str


def _not_found(run_id: uuid.UUID) -> ApiError:
    return ApiError(ErrorCode.NOT_FOUND, detail=f"评估 {run_id} 不存在")


def _not_ready(detail: str) -> ApiError:
    return ApiError(ErrorCode.STRATEGY_EVAL_NOT_READY, detail=detail)


def _invalid(detail: str) -> ApiError:
    return ApiError(ErrorCode.VALIDATION_ERROR, detail=detail)


def _display(units: int | None, scale: int | None) -> str | None:
    if units is None or scale is None:
        return None
    return format(Decimal(units).scaleb(-scale), "f")


def _source_missing(rule: Mapping[str, Any]) -> bool:
    span = rule.get("source_span") or {}
    return bool(isinstance(span, Mapping) and span.get("source_missing"))


def _confirmed_rules(rules: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], ...]:
    return tuple(
        dict(rule) for rule in rules if rule["status"] == "confirmed" and not _source_missing(rule)
    )


async def load_context(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    period_start: date,
    period_end: date,
) -> _Context:
    """读取并校验评估前置（active / 当前版本 / ≥1 confirmed / P0 已构建）。"""
    strategy_repo = StrategyRepository(session)
    document = await strategy_repo.get_document(user_id, strategy_id)
    if document is None:
        raise ApiError(ErrorCode.NOT_FOUND, detail=f"策略文档 {strategy_id} 不存在")
    if document["status"] == "archived":
        raise ApiError(ErrorCode.STRATEGY_DOC_ARCHIVED, detail="已归档的策略只读")
    if document["status"] != "active":
        raise _not_ready("策略文档尚未激活")
    version_id = document["current_version_id"]
    if version_id is None:
        raise _not_ready("策略还没有任何正文版本")
    version = await strategy_repo.version_by_id(
        user_id, strategy_id, uuid.UUID(str(version_id)), include_content=True
    )
    if version is None:  # pragma: no cover - FK 保证存在
        raise _not_ready("当前版本不存在")

    rules = _confirmed_rules(
        await strategy_repo.rules_for_version(user_id, strategy_id, uuid.UUID(str(version_id)))
    )
    if not rules:
        raise _not_ready("策略没有已确认规则")

    state = await AssetRepository(session).get_state(user_id)
    if state is None or state.holdings_built_through is None:
        raise _not_ready("持仓尚未构建，请先构建资产/持仓")
    if state.last_status == "blocked" or state.holdings_status == "blocked":
        raise _not_ready("资产构建被阻断，无法评估")

    eval_repo = StrategyEvalRepository(session)
    fingerprints = await eval_repo.context_fingerprints(
        user_id, date_from=period_start, date_to=period_end
    )
    metrics = await eval_repo.metric_definition_versions(user_id)
    rules_hash = compute_rules_hash(rules, rule_catalog_version=RULE_CATALOG_VERSION)
    inputs_hash = compute_inputs_hash(
        strategy_version_hash=str(version["content_sha256"]),
        rules_hash=rules_hash,
        period_start=period_start,
        period_end=period_end,
        engine_version=ENGINE_VERSION,
        features_version=FEATURE_VERSION,
        holding_definition_version=state.holdings_definition_version,
        holdings_built_through=state.holdings_built_through,
        data_as_of=state.data_as_of,
        sector_as_of=state.sector_as_of,
        context_definition_version=CONTEXT_DEFINITION_VERSION,
        context_bars_fingerprint=",".join(fingerprints) or "none",
        metric_definition_versions=metrics,
    )
    return _Context(
        document=document,
        version=version,
        rules=rules,
        state=state,
        rules_hash=rules_hash,
        inputs_hash=inputs_hash,
        period_kind=classify_period(period_start, period_end),
    )


async def create_evaluation(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    period_start: date,
    period_end: date,
    force: bool,
    now: datetime,
    request_id: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """API-152：创建 run；同 `inputs_hash` 已成功且非 force → 复用（200+reused）。"""
    if period_start > period_end:
        raise _invalid("period_start 不能晚于 period_end")
    context = await load_context(
        session,
        user_id=user_id,
        strategy_id=strategy_id,
        period_start=period_start,
        period_end=period_end,
    )
    repo = StrategyEvalRepository(session)
    if not force:
        existing = await repo.find_succeeded_by_inputs(user_id, strategy_id, context.inputs_hash)
        if existing is not None:
            return existing, True
    active = await repo.find_active_run(user_id)
    if active is not None:
        raise ApiError(ErrorCode.STRATEGY_EVAL_IN_PROGRESS, detail="已有评估在队列/执行中")

    run = await repo.insert_run(
        user_id=user_id,
        strategy_id=strategy_id,
        strategy_version_id=uuid.UUID(str(context.version["version_id"])),
        period_start=period_start,
        period_end=period_end,
        status="queued",
        engine_version=ENGINE_VERSION,
        features_version=FEATURE_VERSION,
        rule_catalog_version=RULE_CATALOG_VERSION,
        rules_hash=context.rules_hash,
        inputs_hash=context.inputs_hash,
        force=force,
        data_as_of=context.state.data_as_of,
        holdings_built_through=context.state.holdings_built_through,
        sector_as_of=context.state.sector_as_of,
        summary={},
    )
    await record(
        session,
        action="strategy.eval.create",
        actor_id=user_id,
        target_type="strategy_eval_run",
        target_id=str(run["run_id"]),
        meta={
            "strategy_id": str(strategy_id),
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "force": force,
        },
        request_id=request_id,
    )
    return run, False


async def attach_job(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    run_id: uuid.UUID,
    job_id: str,
) -> None:
    await StrategyEvalRepository(session).update_run(user_id, run_id, {"job_id": job_id})


async def list_evaluations(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID | None,
    status: str | None,
    limit: int,
    cursor: tuple[datetime, uuid.UUID] | None,
) -> tuple[list[dict[str, Any]], tuple[datetime, uuid.UUID] | None]:
    if status is not None and status not in {
        "queued",
        "running",
        "succeeded",
        "failed",
        "cancelled",
    }:
        raise _invalid("status 不在 queued/running/succeeded/failed/cancelled 内")
    rows = await StrategyEvalRepository(session).list_runs(
        user_id,
        strategy_id=strategy_id,
        status=status,
        limit=limit,
        cursor=cursor,
    )
    items = rows[:limit]
    next_cursor = None
    if len(rows) > limit and items:
        next_cursor = (items[-1]["created_at"], items[-1]["run_id"])
    return items, next_cursor


async def get_evaluation(
    session: AsyncSession, *, user_id: uuid.UUID, run_id: uuid.UUID
) -> dict[str, Any]:
    run = await StrategyEvalRepository(session).get_run(user_id, run_id)
    if run is None:
        raise _not_found(run_id)
    return run


async def list_results(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    run_id: uuid.UUID,
    verdict: str | None,
    limit: int,
    cursor: tuple[datetime, uuid.UUID] | None,
) -> tuple[list[dict[str, Any]], tuple[datetime, uuid.UUID] | None]:
    if verdict is not None and verdict not in {
        "pass",
        "violation",
        "insufficient",
        "not_applicable",
    }:
        raise _invalid("verdict 不在 pass/violation/insufficient/not_applicable 内")
    repo = StrategyEvalRepository(session)
    if await repo.get_run(user_id, run_id) is None:
        raise _not_found(run_id)
    rows = await repo.list_results(user_id, run_id, verdict=verdict, limit=limit, cursor=cursor)
    items = rows[:limit]
    next_cursor = None
    if len(rows) > limit and items:
        next_cursor = (items[-1]["computed_at"], items[-1]["result_id"])
    return items, next_cursor


async def list_evidence(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    run_id: uuid.UUID,
    result_id: uuid.UUID | None,
    limit: int,
    cursor: tuple[str, int, uuid.UUID] | None,
) -> tuple[list[dict[str, Any]], tuple[str, int, uuid.UUID] | None]:
    repo = StrategyEvalRepository(session)
    if await repo.get_run(user_id, run_id) is None:
        raise _not_found(run_id)
    rows = await repo.list_evidence(
        user_id, run_id, result_id=result_id, limit=limit, cursor=cursor
    )
    items = rows[:limit]
    next_cursor = None
    if len(rows) > limit and items:
        last = items[-1]
        next_cursor = (str(last["result_id"]), int(last["rank"]), last["evidence_id"])
    return items, next_cursor


async def cancel_evaluation(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    run_id: uuid.UUID,
    queue: JobQueue,
    now: datetime,
    request_id: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """API-155：queued/running → cancelled（running 由 worker 在提交前收口）。

    返回 `(run, changed)`；已终态重放返回 200（不重复变更）。
    """
    repo = StrategyEvalRepository(session)
    run = await repo.get_run(user_id, run_id)
    if run is None:
        raise _not_found(run_id)
    if run["status"] in {"succeeded", "failed", "cancelled"}:
        return run, False
    job_id = run["job_id"]
    changed = True
    if job_id:
        status = await queue.request_cancel(session, str(job_id))
        if status is not None and status.value == "running":
            # worker 正在执行：只置 cancel_requested，由 worker 回滚并写 cancelled。
            run["cancel_requested"] = True
            return run, True
    await repo.update_run(
        user_id,
        run_id,
        {"status": "cancelled", "finished_at": now, "error_code": None},
    )
    await record(
        session,
        action="strategy.eval.cancel",
        actor_id=user_id,
        target_type="strategy_eval_run",
        target_id=str(run_id),
        meta={"job_id": job_id},
        request_id=request_id,
    )
    updated = await repo.get_run(user_id, run_id)
    assert updated is not None
    return updated, changed


# ── worker：计算并落库 ─────────────────────────────────────
async def run_evaluation_job(
    queue: JobQueue,
    session: AsyncSession,
    job: Mapping[str, Any],
    clock: Any,
) -> dict[str, Any]:
    """worker `strategy_eval`：计算 → 提交前检查取消 → 同事务写结果/证据。"""
    from stock_contracts.enums import JobStatus

    user_id = uuid.UUID(str(job["user_id"]))
    job_id = str(job["id"])
    params: dict[str, Any] = dict(job.get("params") or {})
    try:
        run_id = uuid.UUID(str(params["run_id"]))
    except (KeyError, ValueError) as exc:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail="strategy_eval 需要合法 run_id") from exc

    repo = StrategyEvalRepository(session)
    run = await repo.get_run(user_id, run_id)
    if run is None:
        await queue.finish(
            session,
            job_id,
            status=JobStatus.FAILED,
            result={"run_id": str(run_id)},
            error_code=ErrorCode.NOT_FOUND.value,
            error={"code": ErrorCode.NOT_FOUND.value, "detail": "评估不存在"},
        )
        return {"job_id": job_id, "status": "failed"}
    if run["status"] in {"succeeded", "failed", "cancelled"}:
        await queue.finish(
            session,
            job_id,
            status=JobStatus.SUCCEEDED,
            result={"run_id": str(run_id), "status": run["status"], "skipped": True},
            result_ref=str(run_id),
        )
        return {"job_id": job_id, "status": run["status"], "skipped": True}

    now = clock.now()
    if await queue.is_cancel_requested(session, job_id):
        await _mark_cancelled(repo, user_id, run_id, clock=now)
        await queue.finish(
            session,
            job_id,
            status=JobStatus.CANCELLED,
            result={"run_id": str(run_id), "cancelled": True},
            result_ref=str(run_id),
        )
        return {"job_id": job_id, "status": "cancelled"}

    await repo.update_run(user_id, run_id, {"status": "running", "started_at": now})
    try:
        computed = await _compute(session, user_id=user_id, run=run, now=now)
    except ApiError as exc:
        error_code = exc.code.value if exc.code is not None else ErrorCode.VALIDATION_ERROR.value
        detail = exc.detail or "评估失败"
        await _mark_failed(repo, user_id, run_id, error_code, detail, clock=now)
        await queue.finish(
            session,
            job_id,
            status=JobStatus.FAILED,
            result={"run_id": str(run_id)},
            result_ref=str(run_id),
            error_code=error_code,
            error={"code": error_code, "detail": detail[:500]},
        )
        return {"job_id": job_id, "status": "failed", "error_code": error_code}
    except ValueError as exc:
        # 规则/特征标度不可换算等数据问题（如 R08 阈值存成 0.08 天）：按校验错误收口。
        detail = str(exc) or "评估输入不合法"
        await _mark_failed(
            repo, user_id, run_id, ErrorCode.VALIDATION_ERROR.value, detail, clock=now
        )
        await queue.finish(
            session,
            job_id,
            status=JobStatus.FAILED,
            result={"run_id": str(run_id)},
            result_ref=str(run_id),
            error_code=ErrorCode.VALIDATION_ERROR.value,
            error={"code": ErrorCode.VALIDATION_ERROR.value, "detail": detail[:500]},
        )
        return {
            "job_id": job_id,
            "status": "failed",
            "error_code": ErrorCode.VALIDATION_ERROR.value,
        }
    except Exception as exc:  # 未知异常也必须把 run 收口，禁止前端停在 queued/running
        detail = str(exc) or "评估内部错误"
        await _mark_failed(repo, user_id, run_id, ErrorCode.INTERNAL_ERROR.value, detail, clock=now)
        await queue.finish(
            session,
            job_id,
            status=JobStatus.FAILED,
            result={"run_id": str(run_id)},
            result_ref=str(run_id),
            error_code=ErrorCode.INTERNAL_ERROR.value,
            error={"code": ErrorCode.INTERNAL_ERROR.value, "detail": detail[:500]},
        )
        return {"job_id": job_id, "status": "failed", "error_code": ErrorCode.INTERNAL_ERROR.value}

    # 提交前最后检查：请求取消 → 不写结果，回滚由调用方事务边界负责。
    if await queue.is_cancel_requested(session, job_id):
        await _mark_cancelled(repo, user_id, run_id, clock=clock.now())
        await queue.finish(
            session,
            job_id,
            status=JobStatus.CANCELLED,
            result={"run_id": str(run_id), "cancelled": True},
            result_ref=str(run_id),
        )
        return {"job_id": job_id, "status": "cancelled"}

    for item in computed["results"]:
        stored = await repo.insert_result(
            user_id=user_id,
            run_id=run_id,
            rule_id=item["rule_id"],
            verdict=item["verdict"],
            measured_units=item["measured_units"],
            measured_scale=item["measured_scale"],
            threshold_units=item["threshold_units"],
            threshold_scale=item["threshold_scale"],
            threshold_max_units=item["threshold_max_units"],
            threshold_max_scale=item["threshold_max_scale"],
            sample_n=item["sample_n"],
            applicable_n=item["applicable_n"],
            sample_min=item["sample_min"],
            evidence_summary=item["evidence_summary"],
            missing=item["missing"],
            explanation_md=item.get("explanation_md"),
            computed_at=now,
        )
        evidence_rows = _evidence_rows(
            user_id=user_id,
            run_id=run_id,
            result_id=stored["result_id"],
            samples=item["samples"],
            data_as_of=run["data_as_of"],
        )
        if evidence_rows:
            await repo.insert_evidence(evidence_rows)

    await repo.update_run(
        user_id,
        run_id,
        {
            "status": "succeeded",
            "summary": computed["summary"],
            "finished_at": now,
            "error_code": None,
            "error_detail": None,
        },
    )
    await record(
        session,
        action="strategy.eval.finish",
        actor_id=user_id,
        target_type="strategy_eval_run",
        target_id=str(run_id),
        meta={"M": computed["summary"]["M"], "N": computed["summary"]["N"]},
    )
    await queue.finish(
        session,
        job_id,
        status=JobStatus.SUCCEEDED,
        result={"run_id": str(run_id), "M": computed["summary"]["M"]},
        result_ref=str(run_id),
    )
    return {"job_id": job_id, "status": "succeeded", "run_id": str(run_id)}


async def _mark_cancelled(
    repo: StrategyEvalRepository, user_id: uuid.UUID, run_id: uuid.UUID, *, clock: datetime
) -> None:
    await repo.update_run(user_id, run_id, {"status": "cancelled", "finished_at": clock})


async def _mark_failed(
    repo: StrategyEvalRepository,
    user_id: uuid.UUID,
    run_id: uuid.UUID,
    error_code: str,
    detail: str,
    *,
    clock: datetime,
) -> None:
    await repo.update_run(
        user_id,
        run_id,
        {
            "status": "failed",
            "finished_at": clock,
            "error_code": error_code,
            "error_detail": detail[:500],
        },
    )


def _evidence_rows(
    *,
    user_id: uuid.UUID,
    run_id: uuid.UUID,
    result_id: uuid.UUID,
    samples: Sequence[EvalSample],
    data_as_of: date | None,
) -> list[dict[str, Any]]:
    ordered = sorted(
        samples,
        key=lambda sample: (
            sample.evidence_date is None,
            -(sample.evidence_date.toordinal() if sample.evidence_date else 0),
            sample.evidence_id,
        ),
    )[:20]
    rows: list[dict[str, Any]] = []
    for rank, sample in enumerate(ordered, start=1):
        rows.append(
            {
                "user_id": user_id,
                "run_id": run_id,
                "result_id": result_id,
                "rank": rank,
                "evidence_type": sample.evidence_type,
                "evidence_id": sample.evidence_id,
                "evidence_date": sample.evidence_date,
                "label": sample.label,
                "value_units": sample.value_units,
                "value_scale": sample.value_scale,
                "unit": sample.unit,
                "value_display": _display(sample.value_units, sample.value_scale),
                "status": sample.status,
                "api_path": sample.api_path,
                "definition_version": sample.definition_version,
                "data_as_of": sample.data_as_of or data_as_of,
            }
        )
    return rows


# ── 取数与判定 ────────────────────────────────────────────
async def _compute(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    run: Mapping[str, Any],
    now: datetime,
) -> dict[str, Any]:
    strategy_id = uuid.UUID(str(run["strategy_id"]))
    period_start: date = run["period_start"]
    period_end: date = run["period_end"]
    context = await load_context(
        session,
        user_id=user_id,
        strategy_id=strategy_id,
        period_start=period_start,
        period_end=period_end,
    )
    if context.inputs_hash != run["inputs_hash"]:
        raise ApiError(
            ErrorCode.STRATEGY_EVAL_NOT_READY,
            detail="评估输入已变化（策略/规则/数据版本），请重新发起评估",
        )

    data = await _load_inputs(
        session,
        user_id=user_id,
        period_start=period_start,
        period_end=period_end,
        data_as_of=context.state.data_as_of,
    )
    results: list[dict[str, Any]] = []
    for rule in context.rules:
        spec = RULE_BY_TYPE.get(str(rule["rule_type"]))
        if spec is None:  # pragma: no cover - 规则写入已校验目录
            continue
        try:
            evaluation, samples = _evaluate_rule(
                rule=rule,
                spec=spec,
                period_kind=context.period_kind,
                data=data,
                period_start=period_start,
                period_end=period_end,
            )
        except ValueError as exc:
            # 单条规则的数据问题也要点名到规则，用户才能定位去改哪一条。
            raise ApiError(
                ErrorCode.VALIDATION_ERROR,
                detail=(
                    f"规则「{spec.label}」（{spec.rule_type}，rule_id={rule['rule_id']}）"
                    f"评估失败：{exc}"
                ),
            ) from exc
        results.append(
            {
                "rule_id": uuid.UUID(str(rule["rule_id"])),
                "verdict": evaluation.verdict,
                "measured_units": evaluation.measured_units,
                "measured_scale": evaluation.measured_scale,
                "threshold_units": int(rule["threshold_units"]),
                "threshold_scale": int(rule["threshold_scale"]),
                "threshold_max_units": rule["threshold_max_units"],
                "threshold_max_scale": rule["threshold_max_scale"],
                "sample_n": evaluation.sample_n,
                "applicable_n": evaluation.applicable_n,
                "sample_min": int(rule["sample_min"]),
                "evidence_summary": evaluation.evidence_summary,
                "missing": list(evaluation.missing),
                "samples": samples,
            }
        )

    summary = aggregate_summary(
        results,
        confirmed_rules=len(context.rules),
        engine_version=ENGINE_VERSION,
        features_version=FEATURE_VERSION,
    )
    return {"results": results, "summary": summary}


@dataclass(frozen=True, slots=True)
class _Inputs:
    holdings: Sequence[Any]
    exposures: Sequence[Any]
    buy_contexts: Sequence[TradeContext]
    sell_contexts: Sequence[TradeContext]
    snapshots: Mapping[str, Any]
    rounds_by_close_trade: Mapping[str, Any]
    buy_trades: Sequence[Trade]
    bars: Mapping[str, Sequence[tuple[date, int]]]
    corporate_action_symbols: frozenset[str]
    data_as_of: date


async def _load_inputs(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date,
    period_end: date,
    data_as_of: date | None,
) -> _Inputs:
    holdings = await HoldingDailyRepository(session).load_range(
        user_id, date_from=period_start, date_to=period_end
    )
    exposures = await PortfolioExposureRepository(session).load_range(
        user_id, date_from=period_start, date_to=period_end
    )
    contexts = list(
        await session.scalars(
            select(TradeContext)
            .where(
                TradeContext.user_id == user_id,
                TradeContext.trade_date >= period_start,
                TradeContext.trade_date <= period_end,
                TradeContext.status != "orphan",
            )
            .order_by(TradeContext.trade_date.asc(), TradeContext.id.asc())
        )
    )
    buys = [row for row in contexts if row.side == "buy"]
    sells = [row for row in contexts if row.side == "sell"]
    snapshot_rows = await TradePositionSnapshotRepository(session).load_by_dedupe_keys(
        user_id,
        dedupe_keys=[row.trade_dedupe_key for row in contexts],
        date_from=period_start,
        date_to=period_end,
    )
    snapshots = {str(row["trade_dedupe_key"]): row for row in snapshot_rows}
    rounds = await RoundRepository(session).in_period(user_id, period_start, period_end)
    rounds_by_close = {
        str(row.close_trade_id): row for row in rounds if row.close_trade_id is not None
    }
    trades = list(
        await session.scalars(
            select(Trade)
            .where(
                Trade.user_id == user_id,
                Trade.trade_date >= period_start,
                Trade.trade_date <= period_end,
                Trade.deleted_at.is_(None),
            )
            .order_by(Trade.trade_date.asc(), Trade.id.asc())
        )
    )
    buy_trades = [
        trade
        for trade in trades
        if trade.side == "buy"
        and trade.quantity_units > 0
        and not is_corporate_action(
            category=trade.category,
            summary=trade.summary,
            quantity_units=trade.quantity_units,
            amount_units=trade.amount_units,
        )
    ]
    corporate_symbols = {
        trade.security_code
        for trade in trades
        if is_corporate_action(
            category=trade.category,
            summary=trade.summary,
            quantity_units=trade.quantity_units,
            amount_units=trade.amount_units,
        )
    }
    resolved_as_of = data_as_of or period_end
    bars = await _load_bars(
        session,
        symbols={row.security_code for row in sells},
        period_start=period_start,
        period_end=resolved_as_of,
    )
    return _Inputs(
        holdings=holdings,
        exposures=exposures,
        buy_contexts=buys,
        sell_contexts=sells,
        snapshots=snapshots,
        rounds_by_close_trade=rounds_by_close,
        buy_trades=buy_trades,
        bars=bars,
        corporate_action_symbols=frozenset(corporate_symbols),
        data_as_of=resolved_as_of,
    )


async def _load_bars(
    session: AsyncSession,
    *,
    symbols: set[str],
    period_start: date,
    period_end: date,
) -> dict[str, list[tuple[date, int]]]:
    """只读 `market.daily_bar`（不复权），不联网。"""
    if not symbols:
        return {}
    rows = await session.scalars(
        select(DailyBar)
        .where(
            DailyBar.symbol.in_(sorted(symbols)),
            DailyBar.adjust == "",
            DailyBar.trade_date >= period_start,
            DailyBar.trade_date <= period_end,
        )
        .order_by(DailyBar.symbol.asc(), DailyBar.trade_date.asc())
    )
    grouped: dict[str, list[tuple[date, int]]] = defaultdict(list)
    for row in rows:
        grouped[row.symbol].append((row.trade_date, row.close_units))
    return dict(grouped)


def _missing_code(context: TradeContext, field: str, default: str) -> str:
    for item in context.missing or []:
        if isinstance(item, Mapping) and item.get("field") == field:
            code = item.get("code")
            if isinstance(code, str):
                return code
    return default


def _evaluate_rule(
    *,
    rule: Mapping[str, Any],
    spec: Any,
    period_kind: str,
    data: _Inputs,
    period_start: date,
    period_end: date,
) -> tuple[RuleEvaluation, tuple[EvalSample, ...]]:
    rule_type = str(rule["rule_type"])
    if rule_type == "max_single_position_weight":
        samples = _holding_samples(data.holdings, spec)
        return _evaluate(spec, rule, samples, period_kind), samples
    if rule_type in {"max_industry_weight", "min_cash_ratio", "position_ratio_range"}:
        samples = _exposure_samples(data.exposures, spec, rule_type)
        return _evaluate(spec, rule, samples, period_kind), samples
    if rule_type in {
        "max_pre_entry_return_20d",
        "max_consecutive_up_days",
        "max_distance_from_high_20d",
    }:
        samples = _entry_samples(data.buy_contexts, spec)
        return _evaluate(spec, rule, samples, period_kind), samples
    if rule_type == "stop_loss_execution":
        samples = _stop_samples(data, rule, spec)
        return _evaluate(spec, rule, samples, period_kind), samples
    if rule_type in {"max_mae", "min_holding_period"}:
        samples = _exit_samples(data.sell_contexts, spec)
        return _evaluate(spec, rule, samples, period_kind), samples
    if rule_type == "max_trades_per_month":
        return _month_rule(
            data,
            rule,
            spec,
            period_kind=period_kind,
            period_start=period_start,
            period_end=period_end,
        )
    if rule_type == "buy_reason_completeness":
        return _reason_rule(data, rule, spec)
    raise ApiError(  # pragma: no cover - 目录已冻结
        ErrorCode.STRATEGY_EVAL_NOT_READY, detail=f"规则类型 {rule_type} 暂不支持评估"
    )


def _evaluate(
    spec: Any,
    rule: Mapping[str, Any],
    samples: tuple[EvalSample, ...],
    period_kind: str,
) -> RuleEvaluation:
    threshold = rescale_units(
        int(rule["threshold_units"]),
        from_scale=int(rule["threshold_scale"]),
        to_scale=spec.scale,
    )
    threshold_max = (
        rescale_units(
            int(rule["threshold_max_units"]),
            from_scale=int(rule["threshold_max_scale"]),
            to_scale=spec.scale,
        )
        if rule["threshold_max_units"] is not None and rule["threshold_max_scale"] is not None
        else None
    )
    return evaluate_rule(
        operator=spec.operator,
        threshold_units=threshold,
        threshold_max_units=threshold_max,
        samples=samples,
        sample_min=int(rule["sample_min"]),
        scope=spec.scope,
        period_kind=period_kind,
        measured_scale=spec.scale,
    )


def _holding_samples(rows: Sequence[Any], spec: Any) -> tuple[EvalSample, ...]:
    samples: list[EvalSample] = []
    for row in rows:
        value = row.weight_mv_total_units
        samples.append(
            EvalSample(
                evidence_type="holding",
                evidence_id=row.id,
                evidence_date=row.trade_date,
                label=f"{row.trade_date.isoformat()} {row.security_name} 单票权重",
                value_units=value,
                value_scale=spec.scale,
                unit=spec.unit,
                status=SAMPLE_STATUS_OK if value is not None else SAMPLE_STATUS_BLOCKED,
                api_path=f"{HOLDING_API}?from={row.trade_date}&to={row.trade_date}",
                missing_code=(
                    None if value is not None else MissingCode.HOLDING_VALUATION_BLOCKED.value
                ),
            )
        )
    return tuple(samples)


def _exposure_samples(rows: Sequence[Any], spec: Any, rule_type: str) -> tuple[EvalSample, ...]:
    field = {
        "max_industry_weight": "industry_top1_units",
        "min_cash_ratio": "cash_ratio_units",
        "position_ratio_range": "position_ratio_units",
    }[rule_type]
    label = {
        "max_industry_weight": "行业最大权重",
        "min_cash_ratio": "现金比例",
        "position_ratio_range": "仓位比例",
    }[rule_type]
    samples: list[EvalSample] = []
    for row in rows:
        value = getattr(row, field)
        blocked = row.status == "blocked"
        code = (
            MissingCode.HOLDING_VALUATION_BLOCKED.value
            if blocked
            else MissingCode.SECTOR_DATA_MISSING.value
            if rule_type == "max_industry_weight"
            else MissingCode.HOLDING_VALUATION_BLOCKED.value
        )
        samples.append(
            EvalSample(
                evidence_type="exposure",
                evidence_id=row.id,
                evidence_date=row.trade_date,
                label=f"{row.trade_date.isoformat()} {label}",
                value_units=value,
                value_scale=spec.scale,
                unit=spec.unit,
                status=SAMPLE_STATUS_OK if value is not None else SAMPLE_STATUS_BLOCKED,
                api_path=f"{EXPOSURE_API}?from={row.trade_date}&to={row.trade_date}",
                missing_code=None if value is not None else code,
            )
        )
    return tuple(samples)


def _entry_samples(rows: Sequence[TradeContext], spec: Any) -> tuple[EvalSample, ...]:
    field = {
        "entry.ret_20d_pre": "ret_20d_pre_units",
        "entry.up_streak_pre": "up_streak_pre",
        "entry.dist_high_20": "dist_high_20_units",
    }[spec.feature_key]
    name = {
        "entry.ret_20d_pre": "买入前20日涨幅",
        "entry.up_streak_pre": "买入前连涨天数",
        "entry.dist_high_20": "距前20日高点",
    }[spec.feature_key]
    samples: list[EvalSample] = []
    for row in rows:
        value = getattr(row, field)
        samples.append(
            EvalSample(
                evidence_type="trade_context",
                evidence_id=row.id,
                evidence_date=row.trade_date,
                label=f"{row.trade_date.isoformat()} 买入 {row.security_name} {name}",
                value_units=value,
                value_scale=spec.scale,
                unit=spec.unit,
                status=SAMPLE_STATUS_OK if value is not None else SAMPLE_STATUS_MISSING,
                api_path=f"{TRADE_API}/{row.trade_id}",
                missing_code=(
                    None
                    if value is not None
                    else _missing_code(
                        row, spec.feature_key.split(".", 1)[1], "INSUFFICIENT_HISTORY"
                    )
                ),
            )
        )
    return tuple(samples)


def _exit_samples(rows: Sequence[TradeContext], spec: Any) -> tuple[EvalSample, ...]:
    field = "mae_pct_units" if spec.feature_key == "exit.mae_pct" else "holding_trading_days"
    name = "最大不利偏移" if field == "mae_pct_units" else "持有交易日"
    samples: list[EvalSample] = []
    for row in rows:
        value = getattr(row, field)
        samples.append(
            EvalSample(
                evidence_type="trade_context",
                evidence_id=row.id,
                evidence_date=row.trade_date,
                label=f"{row.trade_date.isoformat()} 卖出 {row.security_name} {name}",
                value_units=value,
                value_scale=spec.scale,
                unit=spec.unit,
                status=SAMPLE_STATUS_OK if value is not None else SAMPLE_STATUS_MISSING,
                api_path=f"{TRADE_API}/{row.trade_id}",
                missing_code=(
                    None
                    if value is not None
                    else _missing_code(row, spec.feature_key.split(".", 1)[1], "NO_BAR")
                ),
            )
        )
    return tuple(samples)


def _stop_samples(data: _Inputs, rule: Mapping[str, Any], spec: Any) -> tuple[EvalSample, ...]:
    params = dict(rule.get("rule_params") or {})
    samples: list[EvalSample] = []
    for row in data.sell_contexts:
        snapshot = data.snapshots.get(row.trade_dedupe_key)
        round_row = data.rounds_by_close_trade.get(row.trade_id)
        outcome: StopRecompute
        start_date = cast(date | None, snapshot.get("streak_start_date")) if snapshot else None
        entry_net = (
            cast(int | None, snapshot.get("streak_first_buy_net_units")) if snapshot else None
        )
        if snapshot is None or start_date is None:
            outcome = StopRecompute(status=SAMPLE_STATUS_MISSING, missing_code=MISSING_NO_BAR)
        else:
            outcome = recompute_stop_execution(
                bars=data.bars.get(row.security_code, ()),
                streak_start_date=start_date,
                entry_net_units=entry_net,
                holding_trading_days=row.holding_trading_days,
                stop_pct=params.get("stop_pct"),
                target_pct=params.get("target_pct"),
                horizon_bars=int(params.get("horizon_bars") or 0),
                corporate_action=row.security_code in data.corporate_action_symbols,
            )
        if outcome.status == "not_applicable":
            continue
        value = outcome.delay_days if outcome.status == SAMPLE_STATUS_OK else None
        samples.append(
            EvalSample(
                evidence_type="round" if round_row is not None else "trade_context",
                evidence_id=str(round_row.id) if round_row is not None else row.id,
                evidence_date=(round_row.close_date if round_row is not None else row.trade_date),
                label=f"{row.trade_date.isoformat()} 卖出 {row.security_name} 止损延迟",
                value_units=value,
                value_scale=spec.scale,
                unit=spec.unit,
                status=outcome.status,
                api_path=(
                    f"{ROUND_API}/{round_row.id}"
                    if round_row is not None
                    else f"{TRADE_API}/{row.trade_id}"
                ),
                missing_code=outcome.missing_code,
            )
        )
    return tuple(samples)


def _month_rule(
    data: _Inputs,
    rule: Mapping[str, Any],
    spec: Any,
    *,
    period_kind: str,
    period_start: date,
    period_end: date,
) -> tuple[RuleEvaluation, tuple[EvalSample, ...]]:
    counts: dict[tuple[int, int], int] = defaultdict(int)
    for trade in data.buy_trades:
        counts[month_keys(trade.trade_date)] += 1
    months = complete_months(period_start, period_end, as_of=data.data_as_of)
    samples: list[EvalSample] = []
    if not months:
        samples.append(
            EvalSample(
                evidence_type="metric",
                evidence_id="period",
                evidence_date=None,
                label="期间无完整自然月",
                value_units=None,
                value_scale=spec.scale,
                unit=spec.unit,
                status=SAMPLE_STATUS_MISSING,
                api_path="/api/v1/metrics",
                missing_code=MissingCode.NO_CALENDAR.value,
            )
        )
        return _evaluate(spec, rule, tuple(samples), "month"), tuple(samples)
    for year, month in months:
        count = counts.get((year, month), 0)
        samples.append(
            EvalSample(
                evidence_type="metric",
                evidence_id=f"month:{year:04d}-{month:02d}",
                evidence_date=date(year, month, 1),
                label=f"{year:04d}-{month:02d} 买入笔数",
                value_units=count,
                value_scale=spec.scale,
                unit=spec.unit,
                status=SAMPLE_STATUS_OK,
                api_path="/api/v1/trades",
            )
        )
    evaluation = evaluate_rule(
        operator=spec.operator,
        threshold_units=rescale_units(
            int(rule["threshold_units"]),
            from_scale=int(rule["threshold_scale"]),
            to_scale=spec.scale,
        ),
        threshold_max_units=None,
        samples=tuple(samples),
        sample_min=int(rule["sample_min"]),
        scope=spec.scope,
        period_kind=period_kind,
        measured_scale=spec.scale,
    )
    measured = (
        max((sample.value_units or 0) for sample in samples)
        if evaluation.verdict not in {"insufficient", "not_applicable"}
        else None
    )
    evaluation = RuleEvaluation(
        verdict=evaluation.verdict,
        measured_units=measured,
        measured_scale=spec.scale if measured is not None else None,
        sample_n=evaluation.sample_n,
        applicable_n=evaluation.applicable_n,
        data_coverage=evaluation.data_coverage,
        missing=evaluation.missing,
        evidence_summary=evaluation.evidence_summary,
        samples=evaluation.samples,
    )
    return evaluation, tuple(samples)


def _reason_rule(
    data: _Inputs, rule: Mapping[str, Any], spec: Any
) -> tuple[RuleEvaluation, tuple[EvalSample, ...]]:
    total = len(data.buy_trades)
    complete = sum(1 for trade in data.buy_trades if (trade.note or "").strip())
    samples = tuple(
        EvalSample(
            evidence_type="trade",
            evidence_id=trade.id,
            evidence_date=trade.trade_date,
            label=(
                f"{trade.trade_date.isoformat()} 买入 {trade.security_name} "
                f"{'有' if (trade.note or '').strip() else '无'}理由"
            ),
            value_units=1 if (trade.note or "").strip() else 0,
            value_scale=8,
            unit="ratio",
            status=SAMPLE_STATUS_OK,
            api_path=f"{TRADE_API}/{trade.id}",
        )
        for trade in data.buy_trades
    )
    summary = {
        "sample_n": total,
        "applicable_n": total,
        "blocked_n": 0,
        "data_coverage": 100 if total else 0,
        "complete_n": complete,
    }
    if total == 0:
        return (
            RuleEvaluation(
                verdict="not_applicable",
                measured_units=None,
                measured_scale=None,
                sample_n=0,
                applicable_n=0,
                data_coverage=0,
                missing=(),
                evidence_summary=summary,
                samples=samples,
            ),
            samples,
        )
    measured = complete * 100_000_000 // total
    if complete == 0:
        return (
            RuleEvaluation(
                verdict="insufficient",
                measured_units=measured,
                measured_scale=8,
                sample_n=total,
                applicable_n=total,
                data_coverage=100,
                missing=({"code": MISSING_BUY_REASON_EMPTY, "count": total},),
                evidence_summary=summary,
                samples=samples,
            ),
            samples,
        )
    verdict = (
        "pass"
        if measured
        >= rescale_units(
            int(rule["threshold_units"]),
            from_scale=int(rule["threshold_scale"]),
            to_scale=8,
        )
        else "violation"
    )
    summary["violation_n"] = 0 if verdict == "pass" else total - complete
    summary["pass_n"] = complete
    return (
        RuleEvaluation(
            verdict=verdict,
            measured_units=measured,
            measured_scale=8,
            sample_n=total,
            applicable_n=total,
            data_coverage=100,
            missing=(),
            evidence_summary=summary,
            samples=samples,
        ),
        samples,
    )


__all__ = [
    "attach_job",
    "cancel_evaluation",
    "create_evaluation",
    "get_evaluation",
    "list_evaluations",
    "list_evidence",
    "list_results",
    "load_context",
    "run_evaluation_job",
]
