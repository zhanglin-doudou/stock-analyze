"""报告生成 / 列表 / 详情（API-039~041，2026-12-13 报告设计）。

* API-039 POST：校验 type/period → 写 `review.report(pending)`（模板快照）→ 入队
  前置链入口 `sync_asset_quotes`（单飞 `{user}:assets`）→ 链式 `rebuild_period`
  （`{user}:period:{period}`）→ `report_generate`（`{user}:report:{type}:{period}:{trigger}`）
  → 202 `report_id/job_id` + Location；同 `Idempotency-Key` 重放同一 `report_id`。
* API-040 GET：按 period 倒序分组，默认每 period 最新 2 份；`include_all=true` 必须
  带 period（返回该期全量）。
* API-041 GET：薄元数据 + assistant 正文 + `turn_id`（前端据此拉 trace）；
  pending/running 且无正文 → 409 `REPORT_NOT_READY`；跨租户 404；admin 403。
* API-042（HTML/PDF 下载）已移除，本模块不实现。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Path, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.enums import JobStatus
from stock_contracts.errors import ApiError, ErrorCode, FieldError
from stock_core.preferences import effective_report_auto
from stock_platform.idempotency import IdempotencyStore
from stock_platform.ids import new_id
from stock_platform.jobs import JobQueue
from stock_platform.prompt_templates import (
    PromptTemplateDescriptor,
    prompt_template_descriptor,
    prompt_templates_dir,
)
from stock_platform.repositories.chat import ChatRepository
from stock_platform.repositories.users import UserSettingRepository
from stock_platform.tenant import TenantContext
from stock_review.application.report_scheduler import (
    SHANGHAI,
    load_calendar,
    parse_trigger_time,
    upcoming_triggers,
)
from stock_review.repositories.report import (
    PromptTemplateRepository,
    ReportRepository,
    ReportScheduleEventRepository,
)

from stock_api.deps import AppState, get_state, get_tenant
from stock_api.routing import StrictQueryRoute, parse_last_event_id
from stock_api.schemas import (
    JobLinks,
    ReportAcceptedOut,
    ReportAutoMissedOut,
    ReportAutoStatusOut,
    ReportAutoTriggerOut,
    ReportCreateIn,
    ReportDetailOut,
    ReportListItemOut,
    ReportListOut,
)

router = APIRouter(tags=["reports"], route_class=StrictQueryRoute)

_JOBS_PREFIX = "/api/v1/jobs"
_ENDPOINT_REPORTS_CREATE = "POST /reports"
_PREVIEW_CHARS = 200
_MAX_PERIOD_GROUPS = 12

ReportType = Literal["monthly", "annual"]


def _validate_period(report_type: str, period: str) -> None:
    """type 与 period 必须匹配：monthly=`YYYY-MM`、annual=`YYYY`；非法 → 422。"""
    ok = False
    if report_type == "monthly":
        if len(period) == 7 and period[4] == "-":
            try:
                year, month = int(period[:4]), int(period[5:])
                ok = year >= 1900 and 1 <= month <= 12
            except ValueError:
                ok = False
    elif report_type == "annual":
        ok = len(period) == 4 and period.isdigit()
    if not ok:
        raise ApiError(
            ErrorCode.INVALID_PERIOD,
            detail=f"{report_type} 的 period 格式不合法：{period}",
        )


async def _skill_snapshot(
    session: AsyncSession,
    user_id: UUID,
    report_type: ReportType,
    default: PromptTemplateDescriptor,
) -> tuple[str, str]:
    """生成时模板快照：用户副本优先，否则系统默认（`skill_content`/`skill_hash`）。"""
    row = await PromptTemplateRepository(session).get(user_id, "report", report_type)
    if row is not None:
        return str(row["content"]), str(row["content_hash"])
    return default.default_content, default.content_hash


async def _effective_report_state(
    queue: JobQueue,
    session: AsyncSession,
    user_id: UUID,
    report_id: str,
    status: str,
    error: str | None,
) -> tuple[str, str | None]:
    """读取时对齐终态任务：报告 pending/running 但任务已失败/取消 → 展示终态。

    历史缺陷（2026-12-15 前）：handler 事务回滚会让 `review.report` 永远停在
    pending。这里只做只读映射，不改写数据库，保证旧数据和新数据都能显示真实状态。
    """
    if status not in {"pending", "running"}:
        return status, error
    job = await queue.get_latest_for_report(session, user_id, report_id)
    if job is None:
        return status, error
    if job.status == JobStatus.FAILED.value:
        detail = str((job.error or {}).get("detail") or "")
        return "failed", error or detail or "报告生成失败"
    if job.status == JobStatus.CANCELLED.value:
        return "failed", error or "报告生成已取消"
    return status, error


@router.post(
    "/reports",
    status_code=202,
    response_model=ReportAcceptedOut,
    operation_id="createReport",
)
async def create_report_endpoint(
    payload: ReportCreateIn,
    request: Request,
    response: Response,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ReportAcceptedOut | JSONResponse:
    """API-039：异步生成月报/年报（LLM 按 skill.md + 只读工具自由生成 Markdown）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    state = get_state(request)

    if not idempotency_key or not 16 <= len(idempotency_key) <= 128:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            errors=[FieldError("Idempotency-Key", "required", "该操作必须携带幂等键(16~128)")],
        )
    _validate_period(payload.type, payload.period)

    body_json = json.dumps(payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    request_hash = hashlib.sha256(body_json.encode("utf-8")).hexdigest()
    default = prompt_template_descriptor(
        directory=prompt_templates_dir(state.settings),
        purpose="report",
        template_key=payload.type,
    )

    async with state.db.session(user_id=user_id, begin=True) as session:
        try:
            record = await state.idempotency.begin(
                session,
                user_id=user_id,
                endpoint=_ENDPOINT_REPORTS_CREATE,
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

        skill_content, skill_hash = await _skill_snapshot(session, user_id, payload.type, default)
        conversation, _ = await ChatRepository(session).get_or_create_conversation(
            user_id, kind="report"
        )
        report_id = new_id("rpt")
        await ReportRepository(session).create_pending(
            user_id=user_id,
            report_id=report_id,
            conversation_id=str(conversation["id"]),
            report_type=payload.type,
            period=payload.period,
            trigger="manual",
            skill_content=skill_content,
            skill_hash=skill_hash,
        )
        # 统一单飞语义（与 API-082/083/自动调度共享队列 scope）：
        # 1) 同报告 scope 已有 report_generate 在跑 → 409；
        # 2) 同 period 已有 rebuild_period 在跑（含其他输入的链）→ 409；
        # 3) 入口 sync_asset_quotes 共享 `{user}:assets`（同参复用、异参 409）。
        report_scope = f"{user_id}:report:{payload.type}:{payload.period}:manual"
        existing_report = await state.queue.find_active(
            session, kind="report_generate", scope_key=report_scope
        )
        if existing_report is not None:
            raise ApiError(
                ErrorCode.JOB_ALREADY_RUNNING,
                detail=f"已有任务 {existing_report.id} 正在执行",
            )
        active_rebuild = await state.queue.find_active(
            session,
            kind="rebuild_period",
            scope_key=f"{user_id}:period:{payload.period}",
        )
        if active_rebuild is not None:
            raise ApiError(
                ErrorCode.JOB_ALREADY_RUNNING,
                detail="该时间区间的重建任务正在执行，请稍后重试",
            )
        # 报告链：sync_asset_quotes（补拉行情）→ rebuild_period（数据构建）
        # → report_generate（只读取数 + LLM 生成），逐段 result_ref 切换。
        job_id, reused = await state.queue.enqueue(
            session,
            kind="sync_asset_quotes",
            user_id=user_id,
            scope_key=f"{user_id}:assets",
            params={
                "mode": "auto",
                "follow_up": "rebuild_period",
                "period": payload.period,
                "include_exploratory": False,
                "rf_annual": "0.015",
                "report_id": report_id,
                "report_type": payload.type,
                "trigger": "manual",
            },
        )
        accepted = ReportAcceptedOut(
            report_id=report_id,
            job_id=job_id,
            links=JobLinks(
                self=f"{_JOBS_PREFIX}/{job_id}",
                events=f"{_JOBS_PREFIX}/{job_id}/events",
            ),
        )
        await state.idempotency.complete(
            session,
            user_id=user_id,
            endpoint=_ENDPOINT_REPORTS_CREATE,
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


@router.get("/reports", response_model=ReportListOut, operation_id="listReports")
async def list_reports_endpoint(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    report_type: Annotated[ReportType, Query(alias="type")],
    period: Annotated[str | None, Query(min_length=4, max_length=7)] = None,
    include_all: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=20)] = 2,
) -> ReportListOut:
    """API-040：报告列表（默认每 period 最新 2 份；`include_all` 需带 period）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    if include_all and period is None:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            errors=[FieldError("include_all", "invalid", "include_all=true 时必须指定 period")],
        )
    if period is not None:
        _validate_period(report_type, period)

    async with state.db.session(user_id=user_id, begin=True) as session:
        repo = ReportRepository(session)
        if include_all and period is not None:
            rows = await repo.list_all_for_period(user_id, report_type, period)
        else:
            rows = await repo.list_reports(
                user_id,
                report_type,
                period=period,
                per_period=limit,
                limit_periods=_MAX_PERIOD_GROUPS,
            )
        chat = ChatRepository(session)
        items: list[ReportListItemOut] = []
        for row in rows:
            status, _error = await _effective_report_state(
                state.queue,
                session,
                user_id,
                row["report_id"],
                row["status"],
                row["error"],
            )
            preview: str | None = None
            if status == "succeeded" and row["turn_id"]:
                message = await chat.assistant_message_for_turn(user_id, str(row["turn_id"]))
                if message is not None:
                    preview = str(message["content"])[:_PREVIEW_CHARS]
            items.append(
                ReportListItemOut(
                    report_id=row["report_id"],
                    type=row["type"],
                    period=row["period"],
                    trigger=row["trigger"],
                    status=status,
                    generated_at=row["created_at"],
                    data_as_of=row["data_as_of"],
                    preview=preview,
                )
            )
    return ReportListOut(items=items, next_cursor=None)


@router.get(
    "/reports/auto/status",
    response_model=ReportAutoStatusOut,
    operation_id="getReportAutoStatus",
)
async def get_report_auto_status_endpoint(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> ReportAutoStatusOut:
    """API-128：自动报告开关、下次预计触发、最近 tick 与 missed（Q2）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        setting = await UserSettingRepository(session).get_for_read(user_id)
        event_repo = ReportScheduleEventRepository(session)
        recent = await event_repo.list_recent(user_id, limit=1)
        missed = await event_repo.latest_missed(user_id)
    stored = {"report_auto_prefs": setting.report_auto_prefs} if setting is not None else {}
    now = state.clock.now()
    calendar = await load_calendar(state.market_data, now.astimezone(SHANGHAI).date())
    triggers = upcoming_triggers(
        now=now,
        calendar=calendar,
        grace_days=state.settings.auto_report_grace_days,
        trigger_time=parse_trigger_time(state.settings.auto_report_trigger_time),
    )
    return ReportAutoStatusOut(
        enabled=effective_report_auto(stored),
        next_triggers=[
            ReportAutoTriggerOut(
                type=item.report_type, period=item.period, trigger_at=item.trigger_at
            )
            for item in triggers
        ],
        last_tick_at=recent[0]["created_at"] if recent else None,
        last_missed=(
            ReportAutoMissedOut(
                type=missed["type"],
                period=missed["period"],
                reason=missed["reason"],
                created_at=missed["created_at"],
            )
            if missed is not None
            else None
        ),
    )


@router.get(
    "/reports/{report_id}",
    response_model=ReportDetailOut,
    operation_id="getReport",
)
async def get_report_endpoint(
    report_id: Annotated[str, Path(min_length=1, max_length=40)],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> ReportDetailOut:
    """API-041：报告详情（元数据 + Markdown 正文 + `turn_id`）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        row = await ReportRepository(session).get_for_user(user_id, report_id)
        if row is None:
            raise ApiError(ErrorCode.NOT_FOUND, detail=f"report {report_id} 不存在")
        status, error = await _effective_report_state(
            state.queue,
            session,
            user_id,
            report_id,
            row["status"],
            row["error"],
        )
        content: str | None = None
        if row["turn_id"]:
            message = await ChatRepository(session).assistant_message_for_turn(
                user_id, str(row["turn_id"])
            )
            if message is not None:
                content = str(message["content"])
        if content is None and status in {"pending", "running"}:
            raise ApiError(ErrorCode.REPORT_NOT_READY, detail="报告还在生成中，请稍后重试")
    return ReportDetailOut(
        report_id=row["report_id"],
        type=row["type"],
        period=row["period"],
        trigger=row["trigger"],
        status=status,
        skill_hash=row["skill_hash"],
        data_as_of=row["data_as_of"],
        generated_at=row["created_at"],
        content=content,
        turn_id=row["turn_id"],
        error=error,
    )


SSE_POLL_SECONDS = 1.0
SSE_KEEPALIVE_SECONDS = 15.0
_TERMINAL_STATUSES = (
    JobStatus.SUCCEEDED.value,
    JobStatus.FAILED.value,
    JobStatus.CANCELLED.value,
)


def _sse_frame(event: str, data: dict[str, Any], *, event_id: int | None = None) -> str:
    """与 chat SSE 同格式：`id` 可选、`event` 名称、单行 JSON `data`。"""
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.get("/reports/{report_id}/events", operation_id="streamReportEvents")
async def stream_report_events(
    report_id: Annotated[str, Path(min_length=1, max_length=40)],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    last_event_id_query: Annotated[str | None, Query(alias="Last-Event-ID")] = None,
) -> Response:
    """API-129：报告生成进度 SSE（`text/event-stream`）。

    与 `GET /jobs/{job_id}/events` 同源（读 `platform.job_event`），但按 `report_id`
    聚合报告相关事件；跨账号/无任务一律 404 且**不建立事件流**。续传游标以
    `Last-Event-ID` 头为准（兼容同名 query），非法值在建立流之前 400 `INVALID_CURSOR`。
    既有轮询接口（`GET /jobs/{job_id}`、`GET /reports/{report_id}`）保持不变。
    """
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    after_seq = parse_last_event_id(last_event_id, last_event_id_query)

    async with state.db.session(user_id=user_id, begin=True) as session:
        row = await ReportRepository(session).get_for_user(user_id, report_id)
        if row is None:
            raise ApiError(ErrorCode.NOT_FOUND, detail=f"report {report_id} 不存在")
        job = await state.queue.get_latest_for_report(session, user_id, report_id)

    meta = {
        "report_id": row["report_id"],
        "type": row["type"],
        "period": row["period"],
        # 读取时对齐终态任务：任务已失败/取消时 meta 不再报 pending。
        "status": (
            "failed"
            if row["status"] in {"pending", "running"}
            and job is not None
            and job.status in {JobStatus.FAILED.value, JobStatus.CANCELLED.value}
            else row["status"]
        ),
        "turn_id": row["turn_id"],
        "job_id": job.id if job is not None else None,
        "latest_message": None,
        "timeline_version": 1,
    }
    if job is None:
        # 有报告无任务：不建立长连接，直接 404（与 job SSE 的“先校验再流”一致）。
        raise ApiError(ErrorCode.NOT_FOUND, detail=f"report {report_id} 没有生成任务")

    return StreamingResponse(
        _report_event_stream(state, user_id, meta, job.id, job.status, after_seq),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # 反代不缓冲
        },
    )


def _follow_up_job_id(result_ref: str | None) -> str | None:
    """解析 `result_ref=/api/v1/jobs/{job_id}` 的后续 job id（与前端续订正则同口径）。"""
    if not result_ref:
        return None
    prefix = f"{_JOBS_PREFIX}/"
    if not result_ref.startswith(prefix):
        return None
    candidate = result_ref[len(prefix) :]
    if not candidate or any(ch in candidate for ch in "/?#"):
        return None
    return candidate


async def _report_event_stream(
    state: AppState,
    user_id: UUID,
    meta: dict[str, Any],
    job_id: str,
    initial_status: str,
    after_seq: int,
) -> AsyncIterator[str]:
    """轮询 job_event 转 SSE：`report`→step，终态→done/error，其余→progress。

    报告链路为 `rebuild_period`（前置数据构建）→ `report_generate`；前置 job
    成功且 `result_ref` 指向后续 job 时，同一条流自动切换并继续推送后续 job
    事件（切换时重置事件游标，避免不同 job 的 seq 混用）。
    """
    queue: JobQueue = state.queue
    report_id = str(meta["report_id"])
    period = meta["period"]
    last_seq = after_seq
    current_job_id = job_id
    last_keepalive = time.monotonic()
    status = initial_status
    latest_message: str | None = None

    yield _sse_frame("meta", dict(meta), event_id=0)

    while True:
        emitted_terminal = False
        job_status = status
        job_kind = "report_generate"
        next_job_id: str | None = None
        result: dict[str, Any] = {}
        error_code: str | None = None
        error_body: dict[str, Any] | None = None
        async with state.db.session(user_id=user_id, begin=True) as session:
            job = await queue.get_for_user(session, user_id, current_job_id)
            if job is None:
                yield _sse_frame(
                    "error",
                    {
                        "report_id": report_id,
                        "period": period,
                        "code": ErrorCode.NOT_FOUND.value,
                        "user_message": "报告生成任务不存在",
                        "latest_message": latest_message,
                    },
                )
                return
            job_kind = str(job.kind or "")
            if job_kind != "report_generate":
                next_job_id = _follow_up_job_id(job.result_ref)
            job_status = job.status
            status = job.status
            result = dict(job.result or {})
            error_code = job.error_code
            error_body = dict(job.error or {}) if job.error else None
            if job.message:
                latest_message = job.message
            events = await queue.events_since(session, current_job_id, after_seq=last_seq)
            for ev in events:
                last_seq = ev.seq
                payload = dict(ev.payload or {})
                at = ev.at.isoformat()
                if ev.type == "report":
                    if payload.get("message"):
                        latest_message = str(payload["message"])
                    yield _sse_frame(
                        "step",
                        {
                            "report_id": report_id,
                            "period": period,
                            "seq": ev.seq,
                            "kind": payload.get("kind"),
                            "phase": payload.get("phase"),
                            "payload": payload.get("payload") or {},
                            "message": payload.get("message"),
                            "latest_message": latest_message,
                            "status": job.status,
                            "at": at,
                        },
                        event_id=ev.seq,
                    )
                    continue
                if ev.type == JobStatus.SUCCEEDED.value:
                    if job_kind != "report_generate" and next_job_id is not None:
                        # 前置数据构建完成：不发 done，由外层切换到后续生成 job。
                        continue
                    emitted_terminal = True
                    yield _sse_frame(
                        "done",
                        _done_payload(
                            report_id=report_id,
                            period=period,
                            status=ev.type,
                            result=result,
                            latest_message=latest_message,
                            at=at,
                        ),
                        event_id=ev.seq,
                    )
                    continue
                if ev.type == JobStatus.CANCELLED.value:
                    emitted_terminal = True
                    yield _sse_frame(
                        "done",
                        _done_payload(
                            report_id=report_id,
                            period=period,
                            status=ev.type,
                            result=result,
                            latest_message=latest_message,
                            at=at,
                        ),
                        event_id=ev.seq,
                    )
                    continue
                if ev.type == JobStatus.FAILED.value:
                    emitted_terminal = True
                    yield _sse_frame(
                        "error",
                        _error_payload(
                            report_id=report_id,
                            period=period,
                            status=job.status,
                            error_code=error_code or payload.get("code"),
                            error_body=error_body,
                            latest_message=latest_message,
                            at=at,
                        ),
                        event_id=ev.seq,
                    )
                    continue
                if payload.get("message"):
                    latest_message = str(payload["message"])
                yield _sse_frame(
                    "progress",
                    {
                        "report_id": report_id,
                        "period": period,
                        "seq": ev.seq,
                        "progress": payload.get("progress", job.progress),
                        "stage": payload.get("stage", job.stage),
                        "message": payload.get("message"),
                        "latest_message": latest_message,
                        "status": job.status,
                        "at": at,
                    },
                    event_id=ev.seq,
                )

        if job_status in _TERMINAL_STATUSES:
            if job_status == JobStatus.SUCCEEDED.value and next_job_id is not None:
                # 前置重建成功 → 切到后续 report_generate job 继续推送同一事件流。
                build_done_message = "数据准备完成，开始生成报告"
                latest_message = build_done_message
                yield _sse_frame(
                    "progress",
                    {
                        "report_id": report_id,
                        "period": period,
                        "seq": last_seq,
                        "progress": 100,
                        "stage": "build_done",
                        "message": build_done_message,
                        "latest_message": latest_message,
                        "status": JobStatus.RUNNING.value,
                        "at": None,
                    },
                )
                current_job_id = next_job_id
                last_seq = 0
                status = JobStatus.PENDING.value
                continue
            if not emitted_terminal:
                # 重连落在终态之后：补发一次终态，保证客户端能收尾。
                if job_status == JobStatus.FAILED.value:
                    yield _sse_frame(
                        "error",
                        _error_payload(
                            report_id=report_id,
                            period=period,
                            status=job_status,
                            error_code=error_code,
                            error_body=error_body,
                            latest_message=latest_message,
                            at=None,
                        ),
                    )
                else:
                    yield _sse_frame(
                        "done",
                        _done_payload(
                            report_id=report_id,
                            period=period,
                            status=job_status,
                            result=result,
                            latest_message=latest_message,
                            at=None,
                        ),
                    )
            return
        if time.monotonic() - last_keepalive >= SSE_KEEPALIVE_SECONDS:
            yield ":keep-alive\n\n"
            last_keepalive = time.monotonic()
        await asyncio.sleep(SSE_POLL_SECONDS)


def _done_payload(
    *,
    report_id: str,
    period: str,
    status: str,
    result: dict[str, Any],
    latest_message: str | None,
    at: str | None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "report_id": report_id,
        "period": period,
        "status": status,
        "turn_id": result.get("turn_id"),
        "data_as_of": result.get("data_as_of"),
        "message": "报告生成完成" if status == JobStatus.SUCCEEDED.value else "报告生成已取消",
        "latest_message": latest_message,
    }
    if at is not None:
        data["at"] = at
    return data


def _error_payload(
    *,
    report_id: str,
    period: str,
    status: str,
    error_code: str | None,
    error_body: dict[str, Any] | None,
    latest_message: str | None,
    at: str | None,
) -> dict[str, Any]:
    body = error_body or {}
    code = error_code or str(body.get("code") or ErrorCode.INTERNAL_ERROR.value)
    detail = str(body.get("detail") or "") or None
    data: dict[str, Any] = {
        "report_id": report_id,
        "period": period,
        "status": status,
        "code": code,
        "user_message": "报告生成失败，请稍后重试",
        "what_to_do": "可重新发起生成；若持续失败请联系管理员",
        "retryable": True,
        "detail": detail,
        "error": detail,
        "message": "报告生成失败",
        "latest_message": latest_message,
    }
    if at is not None:
        data["at"] = at
    return data


__all__ = ["router"]
