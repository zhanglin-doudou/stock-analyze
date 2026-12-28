"""人物画像仓储（P1，迁移 0037）：快照持久化与画像取数。

约定：
- 所有方法显式收 `user_id`（多租户第一道防线；RLS 第二道）。
- 时间由调用方注入（`now`），仓储不取 wall-clock。
- 读路径只读 P0/P1 本地表，不联网。
- `sample` 内下划线键（历史标量/百分位）仅内部使用，API 层按白名单裁剪。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import and_, extract, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from stock_review.models import (
    PersonaSnapshot,
    PortfolioExposureDaily,
    Round,
    TradeContext,
    TradeFlag,
)


def _snapshot_dict(row: PersonaSnapshot) -> dict[str, Any]:
    return {
        "persona_id": row.id,
        "user_id": row.user_id,
        "period_start": row.period_start,
        "period_end": row.period_end,
        "status": row.status,
        "engine_version": row.engine_version,
        "features_version": row.features_version,
        "inputs_hash": row.inputs_hash,
        "sample": row.sample,
        "dimensions": row.dimensions,
        "tags": row.tags,
        "comparison": row.comparison,
        "missing": row.missing,
        "computed_at": row.computed_at,
        "llm_comment_status": row.llm_comment_status,
        "llm_comment_text": row.llm_comment_text,
        "llm_comment_reason_code": row.llm_comment_reason_code,
        "llm_comment_prompt_hash": row.llm_comment_prompt_hash,
        "llm_comment_prompt_version": row.llm_comment_prompt_version,
        "llm_comment_provider": row.llm_comment_provider,
        "llm_comment_model": row.llm_comment_model,
        "llm_comment_generated_at": row.llm_comment_generated_at,
    }


class PersonaRepository:
    """`review.persona_snapshot` 读写 + 画像维度所需的 P0/P1 只读查询。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ── snapshot ───────────────────────────────────────────
    async def get_exact(
        self,
        user_id: uuid.UUID,
        *,
        period_start: date,
        period_end: date,
        engine_version: str,
        inputs_hash: str,
    ) -> dict[str, Any] | None:
        row = await self.session.scalar(
            select(PersonaSnapshot).where(
                PersonaSnapshot.user_id == user_id,
                PersonaSnapshot.period_start == period_start,
                PersonaSnapshot.period_end == period_end,
                PersonaSnapshot.engine_version == engine_version,
                PersonaSnapshot.inputs_hash == inputs_hash,
            )
        )
        return _snapshot_dict(row) if row is not None else None

    async def latest_for_period(
        self, user_id: uuid.UUID, *, period_start: date, period_end: date
    ) -> dict[str, Any] | None:
        row = await self.session.scalar(
            select(PersonaSnapshot)
            .where(
                PersonaSnapshot.user_id == user_id,
                PersonaSnapshot.period_start == period_start,
                PersonaSnapshot.period_end == period_end,
            )
            .order_by(PersonaSnapshot.computed_at.desc(), PersonaSnapshot.id.desc())
            .limit(1)
        )
        return _snapshot_dict(row) if row is not None else None

    async def latest_covering(
        self, user_id: uuid.UUID, *, period_start: date, period_end: date
    ) -> dict[str, Any] | None:
        row = await self.session.scalar(
            select(PersonaSnapshot)
            .where(
                PersonaSnapshot.user_id == user_id,
                PersonaSnapshot.period_start <= period_start,
                PersonaSnapshot.period_end >= period_end,
            )
            .order_by(PersonaSnapshot.computed_at.desc(), PersonaSnapshot.id.desc())
            .limit(1)
        )
        return _snapshot_dict(row) if row is not None else None

    async def latest(self, user_id: uuid.UUID) -> dict[str, Any] | None:
        row = await self.session.scalar(
            select(PersonaSnapshot)
            .where(PersonaSnapshot.user_id == user_id)
            .order_by(PersonaSnapshot.computed_at.desc(), PersonaSnapshot.id.desc())
            .limit(1)
        )
        return _snapshot_dict(row) if row is not None else None

    async def list_history(
        self,
        user_id: uuid.UUID,
        *,
        limit: int,
        cursor: tuple[datetime, uuid.UUID] | None,
        year: int | None = None,
        dedupe: bool = False,
    ) -> list[dict[str, Any]]:
        """历史快照列表（`computed_at` 倒序 + 游标）。

        - `year`：按 `period_end` 年份过滤；
        - `dedupe=True`：同 `(period_start, period_end)` 仅取 `computed_at` 最新一条
          （并列取 `id` 最大），由 SQL 完成；
        - 无新参数时 SQL 与旧行为一致。
        """
        if dedupe:
            ranked = select(
                PersonaSnapshot,
                func.row_number()
                .over(
                    partition_by=(PersonaSnapshot.period_start, PersonaSnapshot.period_end),
                    order_by=(PersonaSnapshot.computed_at.desc(), PersonaSnapshot.id.desc()),
                )
                .label("rn"),
            ).where(PersonaSnapshot.user_id == user_id)
            if year is not None:
                ranked = ranked.where(extract("year", PersonaSnapshot.period_end) == year)
            subq = ranked.subquery()
            snap = aliased(PersonaSnapshot, subq)
            stmt = select(snap).where(subq.c.rn == 1)
            if cursor is not None:
                computed_at, persona_id = cursor
                stmt = stmt.where(
                    or_(
                        snap.computed_at < computed_at,
                        and_(
                            snap.computed_at == computed_at,
                            snap.id < persona_id,
                        ),
                    )
                )
            stmt = stmt.order_by(snap.computed_at.desc(), snap.id.desc()).limit(limit + 1)
        else:
            stmt = select(PersonaSnapshot).where(PersonaSnapshot.user_id == user_id)
            if year is not None:
                stmt = stmt.where(extract("year", PersonaSnapshot.period_end) == year)
            if cursor is not None:
                computed_at, persona_id = cursor
                stmt = stmt.where(
                    or_(
                        PersonaSnapshot.computed_at < computed_at,
                        and_(
                            PersonaSnapshot.computed_at == computed_at,
                            PersonaSnapshot.id < persona_id,
                        ),
                    )
                )
            stmt = stmt.order_by(
                PersonaSnapshot.computed_at.desc(), PersonaSnapshot.id.desc()
            ).limit(limit + 1)
        rows = (await self.session.scalars(stmt)).all()
        return [_snapshot_dict(row) for row in rows]

    async def prior_samples(
        self,
        user_id: uuid.UUID,
        *,
        period_start: date,
        period_end: date,
        exclude_id: uuid.UUID | None,
    ) -> list[dict[str, Any]]:
        """同期历史快照的 `sample`（用于本人百分位内部计算）。"""
        stmt = select(PersonaSnapshot.sample).where(
            PersonaSnapshot.user_id == user_id,
            PersonaSnapshot.period_start == period_start,
            PersonaSnapshot.period_end == period_end,
        )
        if exclude_id is not None:
            stmt = stmt.where(PersonaSnapshot.id != exclude_id)
        stmt = stmt.order_by(PersonaSnapshot.computed_at.desc())
        return [dict(row) for row in (await self.session.scalars(stmt)).all()]

    async def upsert_snapshot(self, **fields: Any) -> dict[str, Any]:
        """同 (user, period, engine, inputs_hash) 幂等：命中更新，否则插入。"""
        existing = await self.get_exact(
            fields["user_id"],
            period_start=fields["period_start"],
            period_end=fields["period_end"],
            engine_version=fields["engine_version"],
            inputs_hash=fields["inputs_hash"],
        )
        if existing is not None:
            row = await self.session.get(PersonaSnapshot, existing["persona_id"])
            assert row is not None
            for key, value in fields.items():
                if key in {
                    "user_id",
                    "period_start",
                    "period_end",
                    "engine_version",
                    "inputs_hash",
                }:
                    continue
                setattr(row, key, value)
            await self.session.flush()
            return _snapshot_dict(row)
        row = PersonaSnapshot(id=uuid.uuid4(), **fields)
        self.session.add(row)
        await self.session.flush()
        return _snapshot_dict(row)

    # ── 维度取数（只读 P0/P1 本地表）────────────────────────
    async def latest_exposure_date(
        self, user_id: uuid.UUID, *, date_from: date, date_to: date
    ) -> date | None:
        """期间内已构建 exposure 的最后一个交易日（画像覆盖判定上界）。"""
        return await self.session.scalar(
            select(func.max(PortfolioExposureDaily.trade_date)).where(
                PortfolioExposureDaily.user_id == user_id,
                PortfolioExposureDaily.trade_date >= date_from,
                PortfolioExposureDaily.trade_date <= date_to,
            )
        )

    async def load_exposures(
        self, user_id: uuid.UUID, *, date_from: date, date_to: date
    ) -> list[PortfolioExposureDaily]:
        stmt = (
            select(PortfolioExposureDaily)
            .where(
                PortfolioExposureDaily.user_id == user_id,
                PortfolioExposureDaily.trade_date >= date_from,
                PortfolioExposureDaily.trade_date <= date_to,
                PortfolioExposureDaily.status != "blocked",
            )
            .order_by(PortfolioExposureDaily.trade_date.asc())
        )
        return list(await self.session.scalars(stmt))

    async def load_entries(
        self, user_id: uuid.UUID, *, date_from: date, date_to: date
    ) -> list[TradeContext]:
        stmt = (
            select(TradeContext)
            .where(
                TradeContext.user_id == user_id,
                TradeContext.side == "buy",
                TradeContext.trade_date >= date_from,
                TradeContext.trade_date <= date_to,
                TradeContext.status.notin_(("blocked", "orphan")),
            )
            .order_by(TradeContext.trade_date.asc(), TradeContext.id.asc())
        )
        return list(await self.session.scalars(stmt))

    async def load_exits(
        self, user_id: uuid.UUID, *, date_from: date, date_to: date
    ) -> list[TradeContext]:
        stmt = (
            select(TradeContext)
            .where(
                TradeContext.user_id == user_id,
                TradeContext.side == "sell",
                TradeContext.trade_date >= date_from,
                TradeContext.trade_date <= date_to,
                TradeContext.status.notin_(("blocked", "orphan")),
            )
            .order_by(TradeContext.trade_date.asc(), TradeContext.id.asc())
        )
        return list(await self.session.scalars(stmt))

    async def load_rounds(
        self, user_id: uuid.UUID, *, date_from: date, date_to: date
    ) -> list[Round]:
        stmt = (
            select(Round)
            .where(
                Round.user_id == user_id,
                Round.status == "closed",
                Round.data_error.is_(False),
                Round.close_date >= date_from,
                Round.close_date <= date_to,
            )
            .order_by(Round.close_date.asc(), Round.id.asc())
        )
        return list(await self.session.scalars(stmt))

    async def load_flag_hits(
        self, user_id: uuid.UUID, *, date_from: date, date_to: date
    ) -> list[str]:
        stmt = (
            select(TradeFlag.flag_code)
            .where(
                TradeFlag.user_id == user_id,
                TradeFlag.status == "hit",
                TradeFlag.trade_date >= date_from,
                TradeFlag.trade_date <= date_to,
            )
            .order_by(TradeFlag.trade_date.asc())
        )
        return list(await self.session.scalars(stmt))


__all__ = ["PersonaRepository"]
