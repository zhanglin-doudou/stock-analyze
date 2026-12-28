"""通用提示词模板端点：API-125 GET / API-126 PUT / API-127 revert（2026-12-28 通用化）。

* 路径 `/prompt-templates/{purpose}/{template_key}`：
  合法组合 `report/monthly`、`report/annual`、`persona/comment`（其余 422）；
* PUT：`If-Match: <content_hash>` 乐观锁；过期 → 412 `PROMPT_TEMPLATE_CONFLICT`；
* POST revert：删除用户副本，恢复系统默认（幂等）；
* 审计只记 hash/长度，不含正文；admin 读业务数据 → 403。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from stock_contracts.errors import ApiError, ErrorCode
from stock_platform.obs import current_request_id
from stock_platform.prompt_templates import (
    PromptTemplateDescriptor,
    prompt_template_descriptor,
    prompt_templates_dir,
)
from stock_platform.tenant import TenantContext
from stock_review.application.prompt_templates import (
    get_prompt_template,
    put_prompt_template,
    revert_prompt_template,
)

from stock_api.deps import get_state, get_tenant
from stock_api.routing import StrictQueryRoute
from stock_api.schemas import PromptTemplateOut, PromptTemplatePutIn

router = APIRouter(tags=["reports"], route_class=StrictQueryRoute)


def _descriptor(request: Request, purpose: str, template_key: str) -> PromptTemplateDescriptor:
    state = get_state(request)
    return prompt_template_descriptor(
        directory=prompt_templates_dir(state.settings),
        purpose=purpose,
        template_key=template_key,
    )


@router.get(
    "/prompt-templates/{purpose}/{template_key}",
    response_model=PromptTemplateOut,
    operation_id="getPromptTemplate",
)
async def get_prompt_template_endpoint(
    purpose: str,
    template_key: str,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> PromptTemplateOut:
    """API-125：取当前生效提示词模板（用户副本 or 系统默认）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    descriptor = _descriptor(request, purpose, template_key)
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        view = await get_prompt_template(session, user_id=user_id, descriptor=descriptor)
    return PromptTemplateOut.model_validate(view)


@router.put(
    "/prompt-templates/{purpose}/{template_key}",
    response_model=PromptTemplateOut,
    operation_id="putPromptTemplate",
)
async def put_prompt_template_endpoint(
    purpose: str,
    template_key: str,
    payload: PromptTemplatePutIn,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> PromptTemplateOut:
    """API-126：保存提示词模板（`If-Match` 乐观锁；冲突 412，校验/缺头 422）。"""
    ctx.forbid_admin_trades()
    if if_match is None or not if_match.strip():
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail="缺少 If-Match: <content_hash>")
    user_id = ctx.require_user()
    descriptor = _descriptor(request, purpose, template_key)
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        view = await put_prompt_template(
            session,
            user_id=user_id,
            descriptor=descriptor,
            content=payload.content,
            if_match=if_match,
            now=state.clock.now(),
            request_id=current_request_id(),
        )
    return PromptTemplateOut.model_validate(view)


@router.post(
    "/prompt-templates/{purpose}/{template_key}/revert",
    response_model=PromptTemplateOut,
    operation_id="revertPromptTemplate",
)
async def revert_prompt_template_endpoint(
    purpose: str,
    template_key: str,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> PromptTemplateOut:
    """API-127：删除用户副本，恢复系统默认（幂等）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    descriptor = _descriptor(request, purpose, template_key)
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        view = await revert_prompt_template(
            session,
            user_id=user_id,
            descriptor=descriptor,
            request_id=current_request_id(),
        )
    return PromptTemplateOut.model_validate(view)


__all__ = ["router"]
