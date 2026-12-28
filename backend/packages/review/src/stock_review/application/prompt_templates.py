"""通用提示词模板应用服务（2026-12-28 人物画像重构设计 §4.3）。

- `get_prompt_template`：读用户副本，无行回退默认描述符（`is_default=True`）；
- `put_prompt_template`：`If-Match == 当前生效 content_hash` 后同事务 CAS upsert；
  冲突 412 `PROMPT_TEMPLATE_CONFLICT`，校验失败 422；
- `revert_prompt_template`：删除用户行（幂等），返回默认视图；
- 审计只记 `purpose/template_key/content_hash/length`，不含正文。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.errors import ApiError, ErrorCode, FieldError
from stock_contracts.prompts import compute_prompt_hash, validate_prompt_content
from stock_platform.audit import record
from stock_platform.prompt_templates import PromptTemplateDescriptor

from stock_review.repositories.report import PromptTemplateRepository


def clean_if_match(value: str | None) -> str | None:
    """`If-Match` 去弱校验前缀与引号；空值返回 None。"""
    if value is None:
        return None
    cleaned = value.strip()
    if cleaned.startswith("W/"):
        cleaned = cleaned[2:]
    cleaned = cleaned.strip('"').strip()
    return cleaned or None


def _view(
    descriptor: PromptTemplateDescriptor,
    row: dict[str, Any] | None,
) -> dict[str, Any]:
    if row is None:
        return {
            "purpose": descriptor.purpose,
            "template_key": descriptor.template_key,
            "content": descriptor.default_content,
            "default_content": descriptor.default_content,
            "content_hash": descriptor.content_hash,
            "is_default": True,
            "variables": list(descriptor.variables),
            "system_prompt": descriptor.system_prompt,
            "max_length": descriptor.max_length,
            "updated_at": None,
        }
    return {
        "purpose": descriptor.purpose,
        "template_key": descriptor.template_key,
        "content": str(row["content"]),
        "default_content": descriptor.default_content,
        "content_hash": str(row["content_hash"]),
        "is_default": False,
        "variables": list(descriptor.variables),
        "system_prompt": descriptor.system_prompt,
        "max_length": descriptor.max_length,
        "updated_at": row["updated_at"],
    }


async def get_prompt_template(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    descriptor: PromptTemplateDescriptor,
) -> dict[str, Any]:
    row = await PromptTemplateRepository(session).get(
        user_id, descriptor.purpose, descriptor.template_key
    )
    return _view(descriptor, row)


async def put_prompt_template(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    descriptor: PromptTemplateDescriptor,
    content: str,
    if_match: str | None,
    now: datetime,
    request_id: str | None = None,
) -> dict[str, Any]:
    expected = clean_if_match(if_match)
    if expected is None:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="缺少 If-Match: <content_hash>",
            errors=[FieldError("If-Match", "required", "缺少 If-Match")],
        )
    validate_prompt_content(descriptor.purpose, descriptor.template_key, content)

    repo = PromptTemplateRepository(session)
    row = await repo.get_for_update(user_id, descriptor.purpose, descriptor.template_key)
    current_hash = descriptor.content_hash if row is None else str(row["content_hash"])
    if expected != current_hash:
        raise ApiError(
            ErrorCode.PROMPT_TEMPLATE_CONFLICT,
            detail="模板已被修改，请刷新后重试",
        )
    new_hash = compute_prompt_hash(content)
    saved = await repo.upsert(
        user_id=user_id,
        purpose=descriptor.purpose,
        template_key=descriptor.template_key,
        content_hash=new_hash,
        content=content,
        updated_at=now,
    )
    await record(
        session,
        action="prompt_template.update",
        actor_id=user_id,
        target_type="prompt_template",
        target_id=f"{descriptor.purpose}/{descriptor.template_key}",
        meta={
            "purpose": descriptor.purpose,
            "template_key": descriptor.template_key,
            "content_hash": new_hash,
            "length": len(content),
        },
        request_id=request_id,
    )
    return _view(descriptor, saved)


async def revert_prompt_template(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    descriptor: PromptTemplateDescriptor,
    request_id: str | None = None,
) -> dict[str, Any]:
    await PromptTemplateRepository(session).delete(
        user_id, descriptor.purpose, descriptor.template_key
    )
    await record(
        session,
        action="prompt_template.revert",
        actor_id=user_id,
        target_type="prompt_template",
        target_id=f"{descriptor.purpose}/{descriptor.template_key}",
        meta={
            "purpose": descriptor.purpose,
            "template_key": descriptor.template_key,
            "content_hash": descriptor.content_hash,
            "length": len(descriptor.default_content),
        },
        request_id=request_id,
    )
    return _view(descriptor, None)


__all__ = [
    "clean_if_match",
    "get_prompt_template",
    "put_prompt_template",
    "revert_prompt_template",
]
