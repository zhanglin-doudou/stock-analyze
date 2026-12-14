"""报告生成 / 列表 / 详情（API-039~041，2026-12-13 报告设计）。

* API-039 POST：校验 type/period → 写 `review.report(pending)`（模板快照）→ 入队
  `report_generate`（单飞 scope 含 trigger）→ 202 `report_id/job_id` + Location；同
  `Idempotency-Key` 重放同一 `report_id`。
* API-040 GET：按 period 倒序分组，默认每 period 最新 2 份；`include_all=true` 必须
  带 period（返回该期全量）。
* API-041 GET：薄元数据 + assistant 正文 + `turn_id`（前端据此拉 trace）；
  pending/running 且无正文 → 409 `REPORT_NOT_READY`；跨租户 404；admin 403。
* API-042（HTML/PDF 下载）已移除，本模块不实现。
"""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Path, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.errors import ApiError, ErrorCode, FieldError
from stock_core.preferences import effective_report_auto
from stock_platform.idempotency import IdempotencyStore
from stock_platform.ids import new_id
from stock_platform.report_templates import (
    ReportTemplate,
    load_default_template,
    report_templates_dir,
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
    ReportRepository,
    ReportScheduleEventRepository,
    ReportTemplateRepository,
)

from stock_api.deps import get_state, get_tenant
from stock_api.routing import StrictQueryRoute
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
    session: AsyncSession, user_id: UUID, report_type: ReportType, default: ReportTemplate
) -> tuple[str, str]:
    """生成时模板快照：用户副本优先，否则系统默认（`skill_content`/`skill_hash`）。"""
    row = await ReportTemplateRepository(session).get(user_id, report_type)
    if row is not None and not row["is_default"]:
        return str(row["content"]), str(row["skill_hash"])
    return default.content, default.skill_hash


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
    default = load_default_template(report_templates_dir(state.settings), payload.type)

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
        job_id, reused = await state.queue.enqueue(
            session,
            kind="report_generate",
            user_id=user_id,
            scope_key=f"{user_id}:report:{payload.type}:{payload.period}:manual",
            params={
                "report_id": report_id,
                "type": payload.type,
                "period": payload.period,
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
            preview: str | None = None
            if row["status"] == "succeeded" and row["turn_id"]:
                message = await chat.assistant_message_for_turn(user_id, str(row["turn_id"]))
                if message is not None:
                    preview = str(message["content"])[:_PREVIEW_CHARS]
            items.append(
                ReportListItemOut(
                    report_id=row["report_id"],
                    type=row["type"],
                    period=row["period"],
                    trigger=row["trigger"],
                    status=row["status"],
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
        content: str | None = None
        if row["turn_id"]:
            message = await ChatRepository(session).assistant_message_for_turn(
                user_id, str(row["turn_id"])
            )
            if message is not None:
                content = str(message["content"])
        if content is None and row["status"] in {"pending", "running"}:
            raise ApiError(ErrorCode.REPORT_NOT_READY, detail="报告还在生成中，请稍后重试")
    return ReportDetailOut(
        report_id=row["report_id"],
        type=row["type"],
        period=row["period"],
        trigger=row["trigger"],
        status=row["status"],
        skill_hash=row["skill_hash"],
        data_as_of=row["data_as_of"],
        generated_at=row["created_at"],
        content=content,
        turn_id=row["turn_id"],
        error=row["error"],
    )


__all__ = ["router"]
