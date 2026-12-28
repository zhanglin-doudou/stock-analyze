"""人物画像分享应用用例（API-168~171，2026-12-28）。

- 一用户一区间一活跃链接：已有活跃链接直接返回（created=False，API 层回 200）；
  新建返回 created=True（API 层回 201）。
- 仅允许分享该区间**精确匹配**的最新快照（不回退 covering 区间），无快照抛
  `PERSONA_NOT_READY`(409)。
- 匿名读取始终取该区间最新快照（`computed_at DESC, id DESC`），重建画像后自动更新。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.errors import ApiError, ErrorCode
from stock_platform.ids import PREFIX_PERSONA_SHARE, new_id
from stock_platform.security import generate_share_token

from stock_review.repositories.persona import PersonaRepository
from stock_review.repositories.persona_share import PersonaShareRepository


def _validate_period(period_start: date, period_end: date) -> None:
    if period_start > period_end:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail="period_start 不能晚于 period_end")


async def get_active_persona_share(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date,
    period_end: date,
    now: datetime,
) -> dict[str, Any] | None:
    _validate_period(period_start, period_end)
    return await PersonaShareRepository(session).get_active(
        user_id, period_start, period_end, now=now
    )


async def create_persona_share(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date,
    period_end: date,
    now: datetime,
) -> tuple[dict[str, Any], bool]:
    _validate_period(period_start, period_end)
    snapshot = await PersonaRepository(session).latest_for_period(
        user_id, period_start=period_start, period_end=period_end
    )
    if snapshot is None:
        raise ApiError(
            ErrorCode.PERSONA_NOT_READY,
            detail="所选区间还没有人物画像，暂不能分享",
        )

    repo = PersonaShareRepository(session)
    existing = await repo.get_active(user_id, period_start, period_end, now=now)
    if existing is not None:
        return existing, False

    raw, prefix, digest = generate_share_token()
    share_id = new_id(PREFIX_PERSONA_SHARE)
    try:
        # 并发双击：部分唯一索引兜底，冲突后回读已有活跃链接。
        async with session.begin_nested():
            row = await repo.create(
                share_id=share_id,
                user_id=user_id,
                period_start=period_start,
                period_end=period_end,
                token_hash=digest,
                token_plain=raw,
                token_prefix=prefix,
            )
    except IntegrityError:
        existing = await repo.get_active(user_id, period_start, period_end, now=now)
        if existing is None:  # pragma: no cover - 唯一索引只可能是活跃链接冲突
            raise ApiError(ErrorCode.INTERNAL_ERROR, detail="分享链接创建失败") from None
        return existing, False
    return row, True


async def revoke_persona_share(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    share_id: str,
    now: datetime,
) -> tuple[dict[str, Any], bool]:
    row, changed = await PersonaShareRepository(session).revoke(user_id, share_id, now=now)
    if row is None:
        raise ApiError(ErrorCode.NOT_FOUND, detail=f"persona share {share_id} 不存在")
    return row, changed


async def latest_persona_for_share(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date,
    period_end: date,
) -> dict[str, Any] | None:
    """匿名分享读取的精确区间最新快照（不回退 covering）。"""
    return await PersonaRepository(session).latest_for_period(
        user_id, period_start=period_start, period_end=period_end
    )


__all__ = [
    "create_persona_share",
    "get_active_persona_share",
    "latest_persona_for_share",
    "revoke_persona_share",
]
