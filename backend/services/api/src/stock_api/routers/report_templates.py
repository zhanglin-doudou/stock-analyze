"""报告模板（skill.md）端点：API-125 GET / API-126 PUT / API-127 revert（2026-12-13 报告设计）。

* GET：返回用户副本；未编辑时回退系统默认（`is_default=true`）。
* PUT：`If-Match: <skill_hash>` 乐观锁；过期 → 412 `REPORT_TEMPLATE_CONFLICT`；缺头/超长 → 422。
* POST revert：删除用户副本，恢复系统默认（幂等）。
* 模板正文上限 `REPORT_TEMPLATE_MAX_CHARS`；admin 读业务数据 → 403。
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Path, Request
from stock_contracts.errors import ApiError, ErrorCode
from stock_platform.report_templates import (
    ReportTemplate,
    compute_skill_hash,
    load_default_template,
    report_templates_dir,
)
from stock_platform.tenant import TenantContext
from stock_review.repositories.report import ReportTemplateRepository

from stock_api.deps import get_state, get_tenant
from stock_api.routing import StrictQueryRoute
from stock_api.schemas import ReportTemplateOut, ReportTemplatePutIn

router = APIRouter(tags=["reports"], route_class=StrictQueryRoute)

ReportType = Literal["monthly", "annual"]


def _clean_if_match(value: str | None) -> str | None:
    """`If-Match` 去弱校验前缀与引号；空值返回 None。"""
    if value is None:
        return None
    cleaned = value.strip()
    if cleaned.startswith("W/"):
        cleaned = cleaned[2:]
    cleaned = cleaned.strip('"').strip()
    return cleaned or None


def _default_template(request: Request, report_type: ReportType) -> ReportTemplate:
    state = get_state(request)
    return load_default_template(report_templates_dir(state.settings), report_type)


def _default_out(template: ReportTemplate, report_type: ReportType) -> ReportTemplateOut:
    return ReportTemplateOut(
        type=report_type,
        content=template.content,
        skill_hash=template.skill_hash,
        is_default=True,
        updated_at=None,
    )


@router.get(
    "/report-templates/{type}",
    response_model=ReportTemplateOut,
    operation_id="getReportTemplate",
)
async def get_report_template_endpoint(
    report_type: Annotated[ReportType, Path(alias="type")],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> ReportTemplateOut:
    """API-125：取当前生效模板（用户副本 or 系统默认）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    default = _default_template(request, report_type)
    async with state.db.session(user_id=user_id, begin=True) as session:
        row = await ReportTemplateRepository(session).get(user_id, report_type)
    if row is None or row["is_default"]:
        return _default_out(default, report_type)
    return ReportTemplateOut(
        type=report_type,
        content=row["content"],
        skill_hash=row["skill_hash"],
        is_default=False,
        updated_at=row["updated_at"],
    )


@router.put(
    "/report-templates/{type}",
    response_model=ReportTemplateOut,
    operation_id="putReportTemplate",
)
async def put_report_template_endpoint(
    report_type: Annotated[ReportType, Path(alias="type")],
    payload: ReportTemplatePutIn,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> ReportTemplateOut:
    """API-126：保存模板（`If-Match` 乐观锁；冲突 412，超长/缺头 422）。"""
    ctx.forbid_admin_trades()
    expected = _clean_if_match(if_match)
    if expected is None:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail="缺少 If-Match: <skill_hash>")
    if not payload.content.strip():
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail="模板内容不能为空")
    user_id = ctx.require_user()
    state = get_state(request)
    default = _default_template(request, report_type)
    async with state.db.session(user_id=user_id, begin=True) as session:
        repo = ReportTemplateRepository(session)
        row = await repo.get(user_id, report_type)
        current_hash = default.skill_hash if row is None or row["is_default"] else row["skill_hash"]
        if expected != current_hash:
            raise ApiError(
                ErrorCode.REPORT_TEMPLATE_CONFLICT,
                detail="模板已被修改，请刷新后重试",
            )
        saved = await repo.upsert(
            user_id=user_id,
            report_type=report_type,
            skill_hash=compute_skill_hash(payload.content),
            content=payload.content,
            is_default=False,
            updated_at=state.clock.now(),
        )
    return ReportTemplateOut(
        type=report_type,
        content=saved["content"],
        skill_hash=saved["skill_hash"],
        is_default=False,
        updated_at=saved["updated_at"],
    )


@router.post(
    "/report-templates/{type}/revert",
    response_model=ReportTemplateOut,
    operation_id="revertReportTemplate",
)
async def revert_report_template_endpoint(
    report_type: Annotated[ReportType, Path(alias="type")],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> ReportTemplateOut:
    """API-127：删除用户副本，恢复系统默认（幂等）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    default = _default_template(request, report_type)
    async with state.db.session(user_id=user_id, begin=True) as session:
        await ReportTemplateRepository(session).delete(user_id, report_type)
    return _default_out(default, report_type)


__all__ = ["router"]
