"""报告分享仓储（2026-12-18）。

约定：
- owner 侧操作（create / get_active / revoke）显式收 `user_id`（多租户第一道防线）。
- `get_by_token_hash` 是**唯一**无 `user_id` 的查询：匿名读入口，token 即能力凭证；
  该表不开 RLS（与 `platform.api_token` 同先例），因此查询必须只按 64 位 sha256
  精确匹配，禁止任何模糊/范围条件。
- 时间一律由调用方注入（`ReportShareRepository` 不取 wall-clock）。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import case, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from stock_review.models import ReportShare


def _share_dict(row: ReportShare) -> dict[str, Any]:
    return {
        "share_id": row.share_id,
        "report_id": row.report_id,
        "user_id": str(row.user_id),
        "token_hash": row.token_hash,
        "token_plain": row.token_plain,
        "token_prefix": row.token_prefix,
        "content_snapshot": row.content_snapshot,
        "type": row.type,
        "period": row.period,
        "data_as_of": row.data_as_of,
        "generated_at": row.generated_at,
        "created_at": row.created_at,
        "revoked_at": row.revoked_at,
        "expires_at": row.expires_at,
        "access_count": int(row.access_count),
        "last_accessed_at": row.last_accessed_at,
    }


class ReportShareRepository:
    """`review.report_share` 读写 + 一活跃链接约束。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        share_id: str,
        user_id: uuid.UUID,
        report_id: str,
        token_hash: str,
        token_plain: str,
        token_prefix: str,
        content_snapshot: str,
        report_type: str,
        period: str,
        data_as_of: date | None,
        generated_at: datetime,
        expires_at: datetime | None = None,
    ) -> dict[str, Any]:
        row = ReportShare(
            share_id=share_id,
            user_id=user_id,
            report_id=report_id,
            token_hash=token_hash,
            token_plain=token_plain,
            token_prefix=token_prefix,
            content_snapshot=content_snapshot,
            type=report_type,
            period=period,
            data_as_of=data_as_of,
            generated_at=generated_at,
            expires_at=expires_at,
        )
        self.session.add(row)
        await self.session.flush()
        return _share_dict(row)

    async def get_active(
        self, user_id: uuid.UUID, report_id: str, *, now: datetime
    ) -> dict[str, Any] | None:
        """该报告当前活跃链接（未撤销、未过期）；一活跃约束保证至多一行。"""
        row = await self.session.scalar(
            select(ReportShare).where(
                ReportShare.user_id == user_id,
                ReportShare.report_id == report_id,
                ReportShare.revoked_at.is_(None),
                or_(ReportShare.expires_at.is_(None), ReportShare.expires_at > now),
            )
        )
        return None if row is None else _share_dict(row)

    async def get_by_token_hash(self, token_hash: str) -> dict[str, Any] | None:
        """匿名读入口：仅按 sha256 精确匹配（无 user_id，能力表例外，见模块 docstring）。"""
        row = await self.session.scalar(
            select(ReportShare).where(ReportShare.token_hash == token_hash)
        )
        return None if row is None else _share_dict(row)

    async def revoke(
        self, user_id: uuid.UUID, share_id: str, *, now: datetime
    ) -> tuple[dict[str, Any] | None, bool]:
        """置 `revoked_at`；返回（行, 是否本次真正撤销）。

        重复撤销不改时间、返回 `changed=False`（调用方可据此跳过重复审计）；
        无此 share 或非本人 → `(None, False)`。
        """
        stmt = (
            update(ReportShare)
            .where(
                ReportShare.user_id == user_id,
                ReportShare.share_id == share_id,
                ReportShare.revoked_at.is_(None),
            )
            .values(revoked_at=now)
            .returning(ReportShare)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        if row is not None:
            return _share_dict(row), True
        # 已撤销/已过期仍算“存在”：仅做归属校验，保证 DELETE 幂等 204。
        exists = await self.session.scalar(
            select(ReportShare).where(
                ReportShare.user_id == user_id,
                ReportShare.share_id == share_id,
            )
        )
        return (None, False) if exists is None else (_share_dict(exists), False)

    async def touch_access(
        self, share_id: str, *, now: datetime, refresh_after_seconds: int = 3600
    ) -> None:
        """匿名访问计数：`access_count` 每次 +1，`last_accessed_at` 按小时节流刷新。

        单条 UPDATE（避免读路径上先查后写）；best-effort，调用方吞掉异常即可。
        """
        cutoff = now - timedelta(seconds=refresh_after_seconds)
        await self.session.execute(
            update(ReportShare)
            .where(ReportShare.share_id == share_id)
            .values(
                access_count=ReportShare.access_count + 1,
                last_accessed_at=case(
                    (
                        or_(
                            ReportShare.last_accessed_at.is_(None),
                            ReportShare.last_accessed_at < cutoff,
                        ),
                        now,
                    ),
                    else_=ReportShare.last_accessed_at,
                ),
            )
        )


__all__ = ["ReportShareRepository"]
