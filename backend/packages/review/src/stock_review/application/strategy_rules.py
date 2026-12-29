"""策略规则应用层（P1，T-CS-16b）：抽取落库、重抽取语义、规则编辑/确认/拒绝/手工创建。

边界：
- 抽取端口由 worker 注入（`StrategyExtractionPort`）；本层不 import delivery/provider。
- 所有写操作同事务落审计（`strategy.extract` / `strategy.rule.*`），不写正文。
- 重抽取身份 `(source_version_id, clause_key)`：confirmed 内容变化 → 旧行 superseded，
  新行按置信度自动确认（≥850000）或留 draft + `reconfirm_required=true`；消失的 confirmed
  在 `source_span.source_missing` 标记并暂停参与评估（16c 消费），draft 直接清理。
- 数值全部走 core 纯函数校验；本层只做事务、身份与状态机。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import Mapping
from contextlib import suppress
from datetime import datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.enums import JobStatus
from stock_contracts.errors import ApiError, ErrorCode, FieldError
from stock_contracts.features import FEATURE_VERSION
from stock_contracts.strategy import (
    EXTRACTION_ERROR_BAD_RESPONSE,
    EXTRACTION_ERROR_INVALID_SCHEMA,
    EXTRACTION_ERROR_VERSION_MISSING,
    EXTRACTION_QUOTE_MAX_CODEPOINTS,
    EXTRACTION_REVIEW_CONFIDENCE_PPM,
    EXTRACTION_SCHEMA_VERSION,
    ExtractedClause,
    ExtractionResponse,
    StrategyExtractionError,
    StrategyExtractionPort,
)
from stock_contracts.strategy_rules import get_rule_type
from stock_core.strategy_extract import (
    normalize_nfc,
    parse_extraction,
    parse_scaled,
    validate_explanation,
    validate_rule_params_values,
    validate_rule_threshold,
    validate_sample_min,
)
from stock_platform.audit import record
from stock_platform.jobs import JobQueue
from stock_platform.obs import get_logger

from stock_review.repositories.strategy import StrategyRepository

RULE_STATUSES: tuple[str, ...] = ("draft", "confirmed", "rejected", "superseded")

log = get_logger("stock_review.strategy_rules")


# ── 边界辅助 ──────────────────────────────────────────────
def _not_found(strategy_id: uuid.UUID) -> ApiError:
    return ApiError(ErrorCode.NOT_FOUND, detail=f"策略文档 {strategy_id} 不存在")


def _rule_not_found(rule_id: uuid.UUID) -> ApiError:
    return ApiError(ErrorCode.NOT_FOUND, detail=f"策略规则 {rule_id} 不存在")


def _archived() -> ApiError:
    return ApiError(ErrorCode.STRATEGY_DOC_ARCHIVED, detail="已归档的策略只读")


def _conflict(detail: str) -> ApiError:
    return ApiError(ErrorCode.VERSION_CONFLICT, detail=detail)


def _state_conflict(detail: str) -> ApiError:
    """规则状态/重复冲突（不是 If-Match 版本过期），文案与 detail 对齐。"""
    return ApiError(ErrorCode.STRATEGY_RULE_CONFLICT, detail=detail)


def _invalid(field: str, detail: str) -> ApiError:
    return ApiError(
        ErrorCode.VALIDATION_ERROR,
        detail=detail,
        errors=[FieldError(field, "invalid", detail)],
    )


async def _document_guard(
    repo: StrategyRepository,
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    require_version: bool = False,
    allow_archived: bool = False,
) -> dict[str, Any]:
    document = await repo.get_document(user_id, strategy_id)
    if document is None:
        raise _not_found(strategy_id)
    if document["status"] == "archived" and not allow_archived:
        raise _archived()
    if require_version and document["current_version_id"] is None:
        raise _invalid("current_version", "策略还没有任何正文版本")
    return document


def rule_payload_hash(
    *,
    rule_type: str,
    threshold_units: int,
    threshold_scale: int,
    threshold_max_units: int | None,
    threshold_max_scale: int | None,
    sample_min: int,
    rule_params: Mapping[str, Any] | None,
    explanation: str | None,
) -> str:
    payload = {
        "rule_type": rule_type,
        "threshold_units": threshold_units,
        "threshold_scale": threshold_scale,
        "threshold_max_units": threshold_max_units,
        "threshold_max_scale": threshold_max_scale,
        "sample_min": sample_min,
        "rule_params": dict(rule_params or {}),
        "explanation": explanation or "",
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _rule_key(strategy_id: uuid.UUID, version_id: uuid.UUID, clause_key: str) -> str:
    raw = f"{strategy_id}:{version_id}:{clause_key}".encode()
    return "rk_" + hashlib.sha256(raw).hexdigest()[:24]


def _validate_rule_values(
    rule_type: str,
    *,
    threshold_units: int,
    threshold_scale: int,
    threshold_max_units: int | None,
    threshold_max_scale: int | None,
    sample_min: int,
    rule_params: Mapping[str, Any] | None,
    explanation: str | None,
    field: str = "rule",
) -> dict[str, Any] | None:
    """统一校验阈值/样本/rule_params/解释；失败转 422 `VALIDATION_ERROR`。"""
    try:
        spec = get_rule_type(rule_type)
    except KeyError as exc:
        raise _invalid(field, f"未注册的 rule_type: {rule_type}") from exc
    try:
        validate_rule_threshold(
            spec.rule_type,
            threshold_units=threshold_units,
            threshold_scale=threshold_scale,
            threshold_max_units=threshold_max_units,
            threshold_max_scale=threshold_max_scale,
        )
        validate_sample_min(sample_min)
        params = validate_rule_params_values(spec.rule_type, rule_params)
        validate_explanation(explanation)
    except ValueError as exc:
        raise _invalid(field, str(exc)) from exc
    return params


def _rule_insert_fields(
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    version_id: uuid.UUID,
    clause_key: str,
    rule_version: int,
    rule_type: str,
    threshold_units: int,
    threshold_scale: int,
    threshold_max_units: int | None,
    threshold_max_scale: int | None,
    sample_min: int,
    rule_params: Mapping[str, Any] | None,
    explanation: str | None,
    status: str,
    confidence_ppm: int | None,
    source_span: Mapping[str, Any] | None,
    source_quote: str | None,
    manual_edited: bool,
    reconfirm_required: bool,
    confirmed_at: datetime | None = None,
) -> dict[str, Any]:
    spec = get_rule_type(rule_type)
    params = dict(rule_params or {})
    quote = source_quote or None
    return {
        "user_id": user_id,
        "strategy_id": strategy_id,
        "source_version_id": version_id,
        "clause_key": clause_key,
        "rule_key": _rule_key(strategy_id, version_id, clause_key),
        "rule_version": rule_version,
        "rule_type": rule_type,
        "threshold_units": threshold_units,
        "threshold_scale": threshold_scale,
        "threshold_max_units": threshold_max_units,
        "threshold_max_scale": threshold_max_scale,
        "unit": spec.unit,
        "sample_min": sample_min,
        "status": status,
        "confirmed_at": confirmed_at,
        "confidence_ppm": confidence_ppm,
        "source_span": dict(source_span) if source_span is not None else None,
        "source_quote": (quote[:EXTRACTION_QUOTE_MAX_CODEPOINTS] if quote else None),
        "source_quote_sha256": (
            hashlib.sha256(quote.encode("utf-8")).hexdigest() if quote else None
        ),
        "explanation_md": explanation,
        "manual_edited": manual_edited,
        "reconfirm_required": reconfirm_required,
        "rule_params_hash": (
            hashlib.sha256(
                json.dumps(params, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            if params
            else None
        ),
        "rule_params": params,
    }


async def carry_rules_to_version(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    from_version_id: uuid.UUID,
    to_version_id: uuid.UUID,
) -> int:
    """API-141 保留规则：把旧当前版本的每条规则最新有效行复制到新版本。

    - 同一 `clause_key` 只取 `rule_version` 最大且非 `superseded` 的行；
    - 新版本内 `rule_version` 重置为 1、重建 `rule_key`；
    - 正文已变化，旧的 `source_span/source_quote` 不再可信，携带时清空；
      仅保留原 `source_missing` 标记，避免被标记失效的 confirmed 规则被意外复活。
    """
    repo = StrategyRepository(session)
    rows = await repo.rules_for_version(user_id, strategy_id, from_version_id)
    latest: dict[str, dict[str, Any]] = {}
    for row in rows:
        current = latest.get(str(row["clause_key"]))
        if current is None or int(row["rule_version"]) > int(current["rule_version"]):
            latest[str(row["clause_key"])] = row

    copied = 0
    for row in latest.values():
        if row["status"] == "superseded":
            continue
        old_span = row.get("source_span")
        source_missing = isinstance(old_span, Mapping) and bool(old_span.get("source_missing"))
        await repo.insert_rule(
            **_rule_insert_fields(
                user_id=user_id,
                strategy_id=strategy_id,
                version_id=to_version_id,
                clause_key=str(row["clause_key"]),
                rule_version=1,
                rule_type=str(row["rule_type"]),
                threshold_units=int(row["threshold_units"]),
                threshold_scale=int(row["threshold_scale"]),
                threshold_max_units=row["threshold_max_units"],
                threshold_max_scale=row["threshold_max_scale"],
                sample_min=int(row["sample_min"]),
                rule_params=row["rule_params"],
                explanation=row["explanation_md"],
                status=str(row["status"]),
                confidence_ppm=row["confidence_ppm"],
                source_span={"source_missing": True} if source_missing else None,
                source_quote=None,
                manual_edited=bool(row["manual_edited"]),
                reconfirm_required=bool(row["reconfirm_required"]),
                confirmed_at=row["confirmed_at"],
            )
        )
        copied += 1
    return copied


# ── 抽取：入队前状态与 worker 落库 ─────────────────────────
async def mark_extraction_pending(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    version_id: uuid.UUID,
    job_id: str,
) -> dict[str, Any]:
    """校验版本归属并把版本置 pending；已在途 → 409 `JOB_ALREADY_RUNNING`。"""
    repo = StrategyRepository(session)
    await _document_guard(repo, user_id=user_id, strategy_id=strategy_id)
    version = await repo.version_by_id(user_id, strategy_id, version_id, include_content=False)
    if version is None:
        raise ApiError(
            ErrorCode.NOT_FOUND,
            detail=f"策略文档 {strategy_id} 的版本 {version_id} 不存在",
        )
    if version["extraction_status"] == "pending":
        raise ApiError(
            ErrorCode.JOB_ALREADY_RUNNING,
            detail="该版本已有抽取任务在执行",
        )
    await repo.update_version_extraction(
        user_id=user_id,
        strategy_id=strategy_id,
        version_id=version_id,
        status="pending",
        job_id=job_id,
        summary={},
        meta={},
        error_code=None,
    )
    return version


async def run_extraction_job(
    queue: JobQueue,
    session: AsyncSession,
    job: Mapping[str, Any],
    clock: Any,
    *,
    extraction: StrategyExtractionPort,
) -> dict[str, Any]:
    """worker `strategy_extract`：调用端口 → core 校验 → 落 draft/重抽取。"""
    user_id = uuid.UUID(str(job["user_id"]))
    job_id = str(job["id"])
    params: dict[str, Any] = dict(job.get("params") or {})
    try:
        strategy_id = uuid.UUID(str(params["strategy_id"]))
        version_id = uuid.UUID(str(params["version_id"]))
    except (KeyError, ValueError) as exc:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR, detail="strategy_extract 需要合法 strategy_id/version_id"
        ) from exc

    repo = StrategyRepository(session)
    version = await repo.version_by_id(user_id, strategy_id, version_id)
    if version is None:
        await repo.update_version_extraction(
            user_id=user_id,
            strategy_id=strategy_id,
            version_id=version_id,
            status="failed",
            error_code=EXTRACTION_ERROR_VERSION_MISSING,
        )
        await queue.finish(
            session,
            job_id,
            status=JobStatus.FAILED,
            result={"strategy_id": str(strategy_id), "version_id": str(version_id)},
            error_code=ErrorCode.NOT_FOUND.value,
            error={"code": ErrorCode.NOT_FOUND.value, "detail": "版本不存在"},
        )
        return {"job_id": job_id, "status": "failed", "error": EXTRACTION_ERROR_VERSION_MISSING}

    await queue.progress_committed(
        user_id, job_id, percent=5, stage="preparing", message="已读取正文，准备调用模型"
    )
    # LLM 单次调用通常 30~60s：调用期间由独立短事务每 5s 上报一次心跳进度，
    # 否则前端只能看到 claim 后的 0% 与最终 done（全部 SSE 帧在长事务提交后才可见）。
    ticker = asyncio.create_task(_extraction_progress_ticker(queue, user_id, job_id))
    try:
        text = normalize_nfc(str(version["content_md"]))
        response: ExtractionResponse = await extraction.extract(content_md=text)
        parsed = parse_extraction(response.payload, content_md=text)
    except StrategyExtractionError as exc:
        return await _fail_extraction(
            queue,
            session,
            repo,
            job_id=job_id,
            user_id=user_id,
            strategy_id=strategy_id,
            version_id=version_id,
            clock=clock,
            error_code=exc.code,
            message=exc.message,
        )
    except ValueError as exc:
        return await _fail_extraction(
            queue,
            session,
            repo,
            job_id=job_id,
            user_id=user_id,
            strategy_id=strategy_id,
            version_id=version_id,
            clock=clock,
            error_code=EXTRACTION_ERROR_INVALID_SCHEMA,
            message=str(exc),
        )
    except Exception as exc:  # 端口实现缺陷等未知异常：也必须收口版本，禁止停在 pending
        log.exception("strategy.extract_crashed", version_id=str(version_id), error=str(exc))
        return await _fail_extraction(
            queue,
            session,
            repo,
            job_id=job_id,
            user_id=user_id,
            strategy_id=strategy_id,
            version_id=version_id,
            clock=clock,
            error_code=EXTRACTION_ERROR_BAD_RESPONSE,
            message=str(exc)[:300] or "strategy_extract 未知异常",
        )
    finally:
        ticker.cancel()
        with suppress(asyncio.CancelledError):
            await ticker

    summary = dict(parsed.summary)
    summary["schema_version"] = EXTRACTION_SCHEMA_VERSION
    meta = dict(response.meta.as_dict())
    meta["features_version"] = FEATURE_VERSION

    await queue.progress_committed(
        user_id,
        job_id,
        percent=80,
        stage="validating",
        message=f"校验完成：采纳 {len(parsed.clauses)} 条，拒绝 {len(parsed.rejected)} 条",
    )
    await _persist_rules(
        repo,
        user_id=user_id,
        strategy_id=strategy_id,
        version_id=version_id,
        clauses=parsed.clauses,
        now=clock.now(),
    )
    await queue.progress_committed(
        user_id, job_id, percent=95, stage="persisting", message="写入规则与版本状态"
    )
    await repo.update_version_extraction(
        user_id=user_id,
        strategy_id=strategy_id,
        version_id=version_id,
        status="succeeded",
        summary=summary,
        meta=meta,
        error_code=None,
    )
    await record(
        session,
        action="strategy.extract",
        actor_id=user_id,
        target_type="strategy_document_version",
        target_id=str(version_id),
        meta={
            "accepted": summary.get("accepted", 0),
            "rejected": summary.get("rejected", 0),
            "auto_confirmed": max(
                0, int(summary.get("accepted", 0)) - int(summary.get("needs_review", 0))
            ),
            "needs_review": summary.get("needs_review", 0),
        },
    )
    await queue.finish(
        session,
        job_id,
        status=JobStatus.SUCCEEDED,
        result={
            "strategy_id": str(strategy_id),
            "version_id": str(version_id),
            "accepted": summary.get("accepted", 0),
        },
        result_ref=str(version_id),
    )
    return {
        "job_id": job_id,
        "status": "succeeded",
        "version_id": str(version_id),
        "summary": summary,
    }


async def _extraction_progress_ticker(
    queue: JobQueue,
    user_id: uuid.UUID,
    job_id: str,
    *,
    interval: float = 5.0,
) -> None:
    """LLM 调用期间每 `interval` 秒上报一次心跳进度（best-effort，不阻断抽取）。

    进度在 15%~70% 之间递增，超过 70% 后停在 70% 等校验阶段接手；上报失败一律吞掉，
    业务结果仍以版本状态与 job 终态为准。
    """
    elapsed = 0.0
    while True:
        await asyncio.sleep(interval)
        elapsed += interval
        percent = min(70, 15 + int(elapsed // interval) * 5)
        with suppress(Exception):
            await queue.progress_committed(
                user_id,
                job_id,
                percent=percent,
                stage="llm",
                message=f"正在调用模型抽取规则，已等待 {int(elapsed)} 秒（通常 30~60 秒）",
            )


async def _fail_extraction(
    queue: JobQueue,
    session: AsyncSession,
    repo: StrategyRepository,
    *,
    job_id: str,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    version_id: uuid.UUID,
    clock: Any,
    error_code: str,
    message: str,
) -> dict[str, Any]:
    await repo.update_version_extraction(
        user_id=user_id,
        strategy_id=strategy_id,
        version_id=version_id,
        status="failed",
        error_code=error_code,
    )
    job_code = (
        ErrorCode.LLM_UNAVAILABLE if error_code.startswith("LLM_") else ErrorCode.VALIDATION_ERROR
    )
    await queue.finish(
        session,
        job_id,
        status=JobStatus.FAILED,
        result={"strategy_id": str(strategy_id), "version_id": str(version_id)},
        error_code=job_code.value,
        error={"code": job_code.value, "detail": message[:500]},
    )
    return {
        "job_id": job_id,
        "status": "failed",
        "version_id": str(version_id),
        "error_code": error_code,
    }


async def _persist_rules(
    repo: StrategyRepository,
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    version_id: uuid.UUID,
    clauses: tuple[ExtractedClause, ...],
    now: datetime,
) -> None:
    existing = await repo.rules_for_version(user_id, strategy_id, version_id)
    latest: dict[str, dict[str, Any]] = {}
    for row in existing:
        if row["clause_key"].startswith("manual-"):
            continue
        current = latest.get(row["clause_key"])
        if current is None or int(row["rule_version"]) > int(current["rule_version"]):
            latest[row["clause_key"]] = row

    accepted_keys: set[str] = set()
    for clause in clauses:
        accepted_keys.add(clause.clause_key)
        fingerprint = rule_payload_hash(
            rule_type=clause.rule_type,
            threshold_units=clause.threshold_units,
            threshold_scale=clause.threshold_scale,
            threshold_max_units=clause.threshold_max_units,
            threshold_max_scale=clause.threshold_max_scale,
            sample_min=clause.sample_min,
            rule_params=clause.rule_params,
            explanation=clause.explanation,
        )
        previous = latest.get(clause.clause_key)
        if previous is not None and _row_fingerprint(previous) == fingerprint:
            await _clear_source_missing(
                repo, user_id, strategy_id, previous, clause.rule_params, now=now
            )
            continue
        next_version = 1
        reconfirm = False
        if previous is not None:
            next_version = int(previous["rule_version"]) + 1
            if previous["status"] == "confirmed":
                reconfirm = True
                await repo.update_rule(
                    user_id=user_id,
                    strategy_id=strategy_id,
                    rule_id=previous["rule_id"],
                    values={"status": "superseded", "updated_at": now},
                )
            elif previous["status"] == "draft":
                await repo.delete_rule(user_id, strategy_id, previous["rule_id"])
        # 设计 §6.2：置信度 ≥ 850000 自动确认，低于门槛留 draft 等人工复核。
        auto_confirm = (
            clause.confidence_ppm is not None
            and clause.confidence_ppm >= EXTRACTION_REVIEW_CONFIDENCE_PPM
        )
        await repo.insert_rule(
            **_rule_insert_fields(
                user_id=user_id,
                strategy_id=strategy_id,
                version_id=version_id,
                clause_key=clause.clause_key,
                rule_version=next_version,
                rule_type=clause.rule_type,
                threshold_units=clause.threshold_units,
                threshold_scale=clause.threshold_scale,
                threshold_max_units=clause.threshold_max_units,
                threshold_max_scale=clause.threshold_max_scale,
                sample_min=clause.sample_min,
                rule_params=clause.rule_params,
                explanation=clause.explanation,
                status="confirmed" if auto_confirm else "draft",
                confidence_ppm=clause.confidence_ppm,
                source_span={"start": clause.span.start, "end": clause.span.end},
                source_quote=clause.span.quote,
                manual_edited=False,
                reconfirm_required=False if auto_confirm else reconfirm,
                confirmed_at=now if auto_confirm else None,
            )
        )

    for clause_key, row in latest.items():
        if clause_key in accepted_keys:
            continue
        if row["status"] == "confirmed":
            span = dict(row["source_span"] or {})
            span["source_missing"] = True
            await repo.update_rule(
                user_id=user_id,
                strategy_id=strategy_id,
                rule_id=row["rule_id"],
                values={"source_span": span, "updated_at": now},
            )
        elif row["status"] == "draft":
            await repo.delete_rule(user_id, strategy_id, row["rule_id"])


def _row_fingerprint(row: Mapping[str, Any]) -> str:
    return rule_payload_hash(
        rule_type=str(row["rule_type"]),
        threshold_units=int(row["threshold_units"]),
        threshold_scale=int(row["threshold_scale"]),
        threshold_max_units=row["threshold_max_units"],
        threshold_max_scale=row["threshold_max_scale"],
        sample_min=int(row["sample_min"]),
        rule_params=row["rule_params"],
        explanation=row["explanation_md"],
    )


async def _clear_source_missing(
    repo: StrategyRepository,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    row: Mapping[str, Any],
    rule_params: Mapping[str, Any] | None,
    *,
    now: datetime,
) -> None:
    span = dict(row["source_span"] or {})
    if not span.pop("source_missing", False):
        return
    values: dict[str, Any] = {"source_span": span, "updated_at": now}
    if rule_params is not None:
        values["rule_params"] = dict(rule_params)
    await repo.update_rule(
        user_id=user_id,
        strategy_id=strategy_id,
        rule_id=row["rule_id"],
        values=values,
    )


# ── 规则列表 / 编辑 / 确认 / 拒绝 / 手工创建 ────────────────
UNSET: Any = object()


async def list_rules(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    status: str | None,
    version_id: uuid.UUID | None,
    limit: int,
    cursor: tuple[datetime, uuid.UUID] | None,
) -> tuple[list[dict[str, Any]], tuple[datetime, uuid.UUID] | None]:
    """API-147：本人规则列表（created_at 倒序）；归档文档仍可读。"""
    repo = StrategyRepository(session)
    await _document_guard(repo, user_id=user_id, strategy_id=strategy_id, allow_archived=True)
    if status is not None and status not in RULE_STATUSES:
        raise _invalid("status", "status 只能是 draft/confirmed/rejected/superseded")
    rows = await repo.list_rules(
        user_id,
        strategy_id,
        status=status,
        version_id=version_id,
        limit=limit,
        cursor=cursor,
    )
    has_more = len(rows) > limit
    items = rows[:limit]
    next_cursor = None
    if has_more and items:
        last = items[-1]
        next_cursor = (last["created_at"], last["rule_id"])
    return items, next_cursor


async def update_rule(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    rule_id: uuid.UUID,
    expected_version: int,
    threshold: Mapping[str, Any] | None,
    threshold_max: Any,
    sample_min: int | None,
    explanation: Any,
    rule_params: Any,
    now: datetime,
    request_id: str | None = None,
) -> dict[str, Any]:
    """API-148：编辑阈值/样本/解释/`rule_params`，产出新的 draft 版本。"""
    repo = StrategyRepository(session)
    await _document_guard(repo, user_id=user_id, strategy_id=strategy_id)
    rule = await repo.rule_by_id(user_id, strategy_id, rule_id)
    if rule is None:
        raise _rule_not_found(rule_id)
    if rule["status"] == "superseded":
        raise _state_conflict("该规则已被新版本取代，不能编辑")
    if int(rule["rule_version"]) != expected_version:
        raise _conflict(f"规则版本冲突：当前 {rule['rule_version']}，提交 {expected_version}")

    units, scale = int(rule["threshold_units"]), int(rule["threshold_scale"])
    if threshold is not None:
        try:
            units = parse_scaled(threshold.get("value"), threshold.get("scale"))
            scale = int(threshold.get("scale", 0))
        except ValueError as exc:
            raise _invalid("threshold", str(exc)) from exc
    max_units, max_scale = rule["threshold_max_units"], rule["threshold_max_scale"]
    if threshold_max is not UNSET:
        if threshold_max is None:
            max_units, max_scale = None, None
        else:
            try:
                max_units = parse_scaled(threshold_max.get("value"), threshold_max.get("scale"))
                max_scale = int(threshold_max.get("scale", 0))
            except ValueError as exc:
                raise _invalid("threshold_max", str(exc)) from exc
    next_sample = int(rule["sample_min"]) if sample_min is None else sample_min
    next_explanation = rule["explanation_md"] if explanation is UNSET else explanation
    next_params = rule["rule_params"] if rule_params is UNSET else rule_params
    validated = _validate_rule_values(
        str(rule["rule_type"]),
        threshold_units=units,
        threshold_scale=scale,
        threshold_max_units=max_units,
        threshold_max_scale=max_scale,
        sample_min=next_sample,
        rule_params=next_params,
        explanation=next_explanation,
    )

    next_version = int(rule["rule_version"]) + 1
    reconfirm = rule["status"] == "confirmed"
    if rule["status"] == "confirmed":
        await repo.update_rule(
            user_id=user_id,
            strategy_id=strategy_id,
            rule_id=rule_id,
            values={"status": "superseded", "updated_at": now},
        )
    elif rule["status"] == "draft":
        await repo.delete_rule(user_id, strategy_id, rule_id)

    created = await repo.insert_rule(
        **_rule_insert_fields(
            user_id=user_id,
            strategy_id=strategy_id,
            version_id=rule["source_version_id"],
            clause_key=str(rule["clause_key"]),
            rule_version=next_version,
            rule_type=str(rule["rule_type"]),
            threshold_units=units,
            threshold_scale=scale,
            threshold_max_units=max_units,
            threshold_max_scale=max_scale,
            sample_min=next_sample,
            rule_params=validated,
            explanation=next_explanation,
            status="draft",
            confidence_ppm=rule["confidence_ppm"],
            source_span=rule["source_span"],
            source_quote=rule["source_quote"],
            manual_edited=True,
            reconfirm_required=reconfirm,
        )
    )
    await record(
        session,
        action="strategy.rule.update",
        actor_id=user_id,
        target_type="strategy_rule",
        target_id=str(created["rule_id"]),
        meta={"rule_version": next_version, "rule_type": rule["rule_type"]},
        request_id=request_id,
    )
    return created


async def confirm_rule(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    rule_id: uuid.UUID,
    expected_version: int,
    now: datetime,
    request_id: str | None = None,
) -> dict[str, Any]:
    """API-149：确认前再跑同一套校验；已 confirmed 重放 200。"""
    repo = StrategyRepository(session)
    await _document_guard(repo, user_id=user_id, strategy_id=strategy_id)
    rule = await repo.rule_by_id(user_id, strategy_id, rule_id)
    if rule is None:
        raise _rule_not_found(rule_id)
    if rule["status"] == "confirmed":
        return rule
    if rule["status"] == "superseded":
        raise _state_conflict("该规则已被新版本取代，不能确认")
    if rule["status"] == "rejected":
        raise _state_conflict("已拒绝的规则不能直接确认，请先编辑")
    if int(rule["rule_version"]) != expected_version:
        raise _conflict(f"规则版本冲突：当前 {rule['rule_version']}，提交 {expected_version}")
    _validate_rule_values(
        str(rule["rule_type"]),
        threshold_units=int(rule["threshold_units"]),
        threshold_scale=int(rule["threshold_scale"]),
        threshold_max_units=rule["threshold_max_units"],
        threshold_max_scale=rule["threshold_max_scale"],
        sample_min=int(rule["sample_min"]),
        rule_params=rule["rule_params"],
        explanation=rule["explanation_md"],
    )
    await repo.update_rule(
        user_id=user_id,
        strategy_id=strategy_id,
        rule_id=rule_id,
        values={
            "status": "confirmed",
            "confirmed_at": now,
            "reconfirm_required": False,
            "updated_at": now,
        },
    )
    await record(
        session,
        action="strategy.rule.confirm",
        actor_id=user_id,
        target_type="strategy_rule",
        target_id=str(rule_id),
        meta={"rule_type": rule["rule_type"], "rule_version": rule["rule_version"]},
        request_id=request_id,
    )
    updated = await repo.rule_by_id(user_id, strategy_id, rule_id)
    assert updated is not None  # 刚更新过
    return updated


async def reject_rule(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    rule_id: uuid.UUID,
    expected_version: int,
    now: datetime,
    request_id: str | None = None,
) -> dict[str, Any]:
    """API-150：拒绝保留 span 供审计；已 rejected 重放 200（不重复变更）。"""
    repo = StrategyRepository(session)
    await _document_guard(repo, user_id=user_id, strategy_id=strategy_id)
    rule = await repo.rule_by_id(user_id, strategy_id, rule_id)
    if rule is None:
        raise _rule_not_found(rule_id)
    if rule["status"] == "rejected":
        return rule
    if rule["status"] == "superseded":
        raise _state_conflict("该规则已被新版本取代，不能拒绝")
    if int(rule["rule_version"]) != expected_version:
        raise _conflict(f"规则版本冲突：当前 {rule['rule_version']}，提交 {expected_version}")
    await repo.update_rule(
        user_id=user_id,
        strategy_id=strategy_id,
        rule_id=rule_id,
        values={
            "status": "rejected",
            "confirmed_at": None,
            "reconfirm_required": False,
            "updated_at": now,
        },
    )
    await record(
        session,
        action="strategy.rule.reject",
        actor_id=user_id,
        target_type="strategy_rule",
        target_id=str(rule_id),
        meta={"rule_type": rule["rule_type"], "rule_version": rule["rule_version"]},
        request_id=request_id,
    )
    updated = await repo.rule_by_id(user_id, strategy_id, rule_id)
    assert updated is not None
    return updated


async def create_manual_rule(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    rule_type: str,
    threshold: Mapping[str, Any],
    threshold_max: Mapping[str, Any] | None,
    sample_min: int,
    explanation: str | None,
    rule_params: Mapping[str, Any] | None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """API-162：按 `rule_type` 固定映射生成 draft；同版本同类型 manual 规则唯一。"""
    repo = StrategyRepository(session)
    document = await _document_guard(
        repo, user_id=user_id, strategy_id=strategy_id, require_version=True
    )
    try:
        units = parse_scaled(threshold.get("value"), threshold.get("scale"))
        scale = int(threshold.get("scale", 0))
        max_units = max_scale = None
        if threshold_max is not None:
            max_units = parse_scaled(threshold_max.get("value"), threshold_max.get("scale"))
            max_scale = int(threshold_max.get("scale", 0))
    except ValueError as exc:
        raise _invalid("threshold", str(exc)) from exc
    validated = _validate_rule_values(
        rule_type,
        threshold_units=units,
        threshold_scale=scale,
        threshold_max_units=max_units,
        threshold_max_scale=max_scale,
        sample_min=sample_min,
        rule_params=rule_params,
        explanation=explanation,
    )
    version_id = uuid.UUID(str(document["current_version_id"]))
    existing = await repo.rules_for_version(user_id, strategy_id, version_id)
    if any(
        row["clause_key"].startswith("manual-")
        and row["rule_type"] == rule_type
        and row["status"] in {"draft", "confirmed"}
        for row in existing
    ):
        raise _state_conflict(f"当前版本已存在 {rule_type} 的手工规则")

    try:
        created = await repo.insert_rule(
            **_rule_insert_fields(
                user_id=user_id,
                strategy_id=strategy_id,
                version_id=version_id,
                clause_key=f"manual-{uuid.uuid4().hex}",
                rule_version=1,
                rule_type=rule_type,
                threshold_units=units,
                threshold_scale=scale,
                threshold_max_units=max_units,
                threshold_max_scale=max_scale,
                sample_min=sample_min,
                rule_params=validated,
                explanation=validate_explanation(explanation),
                status="draft",
                confidence_ppm=None,
                source_span=None,
                source_quote=None,
                manual_edited=True,
                reconfirm_required=False,
            )
        )
    except IntegrityError as exc:
        # 迁移 0036 的部分唯一索引兜住并发创建：同版本同 rule_type（draft/confirmed）。
        raise _state_conflict(f"当前版本已存在 {rule_type} 的手工规则") from exc
    await record(
        session,
        action="strategy.rule.create",
        actor_id=user_id,
        target_type="strategy_rule",
        target_id=str(created["rule_id"]),
        meta={"rule_type": rule_type, "manual": True},
        request_id=request_id,
    )
    return created
