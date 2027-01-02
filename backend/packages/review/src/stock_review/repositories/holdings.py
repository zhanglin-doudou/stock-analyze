"""逐日持仓 / 组合暴露 / 逐笔持仓快照仓储（认知策略 P0，T-CS-01）。

约定（与 `repositories/assets.py` 一致）：
- 所有方法显式收 `user_id`（多租户第一道防线；RLS 第二道）。
- **事务由调用方持有**：本类不 commit / rollback；四表与 state 同属 `build_assets` 事务。
- 写入用区间删除 + 批量插入，天然幂等；主键确定性由调用方生成。
- 读路径不写库、不联网。

design: `docs/architecture/2026-12-18-cognitive-strategy-data-design.md` §5.1/附录 A。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date

from sqlalchemy import delete, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement
from stock_contracts.constants import CURSOR_MAX_LIMIT
from stock_contracts.errors import ApiError, ErrorCode
from stock_platform.batching import chunked
from stock_platform.cursor import decode_cursor, encode_cursor

from stock_review.models import HoldingDaily, PortfolioExposureDaily, TradePositionSnapshot


def _date_cursor(
    column_date: InstrumentedAttribute[date],
    column_id: InstrumentedAttribute[str],
    cursor: str,
) -> ColumnElement[bool]:
    """`(trade_date, id)` 倒序游标条件（损坏游标 → 400 `INVALID_CURSOR`）。"""
    payload = decode_cursor(cursor)
    try:
        cursor_date = date.fromisoformat(payload["d"])
        cursor_id = payload["i"]
    except (KeyError, ValueError) as exc:
        raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标字段缺失") from exc
    return or_(
        column_date < cursor_date,
        (column_date == cursor_date) & (column_id < cursor_id),
    )


class HoldingDailyRepository:
    """`review.holding_daily`：用户 × 交易日 × 非零持仓。"""

    __slots__ = ("_session",)

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def delete_range(self, user_id: uuid.UUID, date_from: date, date_to: date) -> int:
        result = await self._session.execute(
            delete(HoldingDaily).where(
                HoldingDaily.user_id == user_id,
                HoldingDaily.trade_date >= date_from,
                HoldingDaily.trade_date <= date_to,
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def delete_all(self, user_id: uuid.UUID) -> int:
        result = await self._session.execute(
            delete(HoldingDaily).where(HoldingDaily.user_id == user_id)
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def insert_rows(self, rows: Sequence[dict[str, object]]) -> None:
        if not rows:
            return
        await self._session.execute(insert(HoldingDaily), list(rows))
        await self._session.flush()

    async def get(
        self, user_id: uuid.UUID, *, trade_date: date, security_code: str
    ) -> HoldingDaily | None:
        stmt = select(HoldingDaily).where(
            HoldingDaily.user_id == user_id,
            HoldingDaily.trade_date == trade_date,
            HoldingDaily.security_code == security_code,
        )
        return await self._session.scalar(stmt)

    async def load_for_date(self, user_id: uuid.UUID, *, trade_date: date) -> list[HoldingDaily]:
        stmt = (
            select(HoldingDaily)
            .where(HoldingDaily.user_id == user_id, HoldingDaily.trade_date == trade_date)
            .order_by(HoldingDaily.security_code.asc())
        )
        return list(await self._session.scalars(stmt))

    async def load_range(
        self,
        user_id: uuid.UUID,
        *,
        date_from: date,
        date_to: date,
        security_code: str | None = None,
        industry_code: str | None = None,
        status: str | None = None,
    ) -> list[HoldingDaily]:
        """当前页日期范围内的持仓行（API-131 items；按日期 + 证券稳定排序）。

        日期驱动来自 `portfolio_exposure_daily`，本查询只补 items，不参与分页。
        """
        stmt = select(HoldingDaily).where(
            HoldingDaily.user_id == user_id,
            HoldingDaily.trade_date >= date_from,
            HoldingDaily.trade_date <= date_to,
        )
        if security_code is not None:
            stmt = stmt.where(HoldingDaily.security_code == security_code)
        if industry_code is not None:
            stmt = stmt.where(HoldingDaily.industry_code == industry_code)
        if status is not None:
            stmt = stmt.where(HoldingDaily.status == status)
        stmt = stmt.order_by(HoldingDaily.trade_date.asc(), HoldingDaily.security_code.asc())
        return list(await self._session.scalars(stmt))

    async def load_all_for_user(
        self, user_id: uuid.UUID, *, batch_size: int = 5000
    ) -> list[HoldingDaily]:
        """行业刷新用：按 (trade_date,id) 稳定序分批载入全部持仓行。"""
        rows: list[HoldingDaily] = []
        last_date: date | None = None
        last_id: str | None = None
        while True:
            stmt = select(HoldingDaily).where(HoldingDaily.user_id == user_id)
            if last_date is not None and last_id is not None:
                stmt = stmt.where(
                    (HoldingDaily.trade_date > last_date)
                    | ((HoldingDaily.trade_date == last_date) & (HoldingDaily.id > last_id))
                )
            stmt = stmt.order_by(HoldingDaily.trade_date.asc(), HoldingDaily.id.asc())
            batch = list(await self._session.scalars(stmt.limit(batch_size)))
            rows.extend(batch)
            if len(batch) < batch_size:
                return rows
            last_date, last_id = batch[-1].trade_date, batch[-1].id

    async def update_industry(
        self,
        user_id: uuid.UUID,
        *,
        row_id: str,
        values: dict[str, object],
    ) -> None:
        """仅更新行业派生列（API-134 sector 刷新，不重放交易/不改金额）。"""
        await self._session.execute(
            update(HoldingDaily)
            .where(HoldingDaily.user_id == user_id, HoldingDaily.id == row_id)
            .values(**values)
        )

    async def page(
        self,
        user_id: uuid.UUID,
        *,
        date_from: date | None,
        date_to: date | None,
        security_code: str | None,
        status: str | None,
        limit: int,
        cursor: str | None,
    ) -> tuple[list[HoldingDaily], str | None]:
        """倒序分页；`has_more` 用 limit+1，不返回 count。"""
        capped = max(1, min(limit, CURSOR_MAX_LIMIT))
        stmt = select(HoldingDaily).where(HoldingDaily.user_id == user_id)
        if date_from is not None:
            stmt = stmt.where(HoldingDaily.trade_date >= date_from)
        if date_to is not None:
            stmt = stmt.where(HoldingDaily.trade_date <= date_to)
        if security_code is not None:
            stmt = stmt.where(HoldingDaily.security_code == security_code)
        if status is not None:
            stmt = stmt.where(HoldingDaily.status == status)
        if cursor is not None:
            stmt = stmt.where(_date_cursor(HoldingDaily.trade_date, HoldingDaily.id, cursor))
        stmt = stmt.order_by(HoldingDaily.trade_date.desc(), HoldingDaily.id.desc())
        rows = list(await self._session.scalars(stmt.limit(capped + 1)))
        has_more = len(rows) > capped
        rows = rows[:capped]
        next_cursor = (
            encode_cursor({"d": rows[-1].trade_date.isoformat(), "i": rows[-1].id})
            if has_more and rows
            else None
        )
        return rows, next_cursor

    async def count(self, user_id: uuid.UUID) -> int:
        return int(
            await self._session.scalar(
                select(func.count())
                .select_from(HoldingDaily)
                .where(HoldingDaily.user_id == user_id)
            )
            or 0
        )


class PortfolioExposureRepository:
    """`review.portfolio_exposure_daily`：用户 × 交易日（镜像 asset 日期集合）。"""

    __slots__ = ("_session",)

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def delete_range(self, user_id: uuid.UUID, date_from: date, date_to: date) -> int:
        result = await self._session.execute(
            delete(PortfolioExposureDaily).where(
                PortfolioExposureDaily.user_id == user_id,
                PortfolioExposureDaily.trade_date >= date_from,
                PortfolioExposureDaily.trade_date <= date_to,
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def delete_all(self, user_id: uuid.UUID) -> int:
        result = await self._session.execute(
            delete(PortfolioExposureDaily).where(PortfolioExposureDaily.user_id == user_id)
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def insert_rows(self, rows: Sequence[dict[str, object]]) -> None:
        if not rows:
            return
        await self._session.execute(insert(PortfolioExposureDaily), list(rows))
        await self._session.flush()

    async def get(self, user_id: uuid.UUID, *, trade_date: date) -> PortfolioExposureDaily | None:
        stmt = select(PortfolioExposureDaily).where(
            PortfolioExposureDaily.user_id == user_id,
            PortfolioExposureDaily.trade_date == trade_date,
        )
        return await self._session.scalar(stmt)

    async def latest(
        self, user_id: uuid.UUID, *, on_or_before: date
    ) -> PortfolioExposureDaily | None:
        """`trade_date <= on_or_before` 的最近一条（`weight_before` 取数口径）。"""
        stmt = (
            select(PortfolioExposureDaily)
            .where(
                PortfolioExposureDaily.user_id == user_id,
                PortfolioExposureDaily.trade_date <= on_or_before,
            )
            .order_by(PortfolioExposureDaily.trade_date.desc())
            .limit(1)
        )
        return await self._session.scalar(stmt)

    async def load_range(
        self, user_id: uuid.UUID, *, date_from: date, date_to: date
    ) -> list[PortfolioExposureDaily]:
        """行业刷新用：载入日期闭区间内的暴露行（按日期升序）。"""
        stmt = (
            select(PortfolioExposureDaily)
            .where(
                PortfolioExposureDaily.user_id == user_id,
                PortfolioExposureDaily.trade_date >= date_from,
                PortfolioExposureDaily.trade_date <= date_to,
            )
            .order_by(PortfolioExposureDaily.trade_date.asc())
        )
        return list(await self._session.scalars(stmt))

    async def update_industry(
        self,
        user_id: uuid.UUID,
        *,
        trade_date: date,
        values: dict[str, object],
    ) -> None:
        """仅更新行业派生聚合（不触碰现金/市值/成本等金额列）。"""
        await self._session.execute(
            update(PortfolioExposureDaily)
            .where(
                PortfolioExposureDaily.user_id == user_id,
                PortfolioExposureDaily.trade_date == trade_date,
            )
            .values(**values)
        )

    async def page(
        self,
        user_id: uuid.UUID,
        *,
        date_from: date | None,
        date_to: date | None,
        limit: int,
        cursor: str | None,
    ) -> tuple[list[PortfolioExposureDaily], str | None]:
        capped = max(1, min(limit, CURSOR_MAX_LIMIT))
        stmt = select(PortfolioExposureDaily).where(PortfolioExposureDaily.user_id == user_id)
        if date_from is not None:
            stmt = stmt.where(PortfolioExposureDaily.trade_date >= date_from)
        if date_to is not None:
            stmt = stmt.where(PortfolioExposureDaily.trade_date <= date_to)
        if cursor is not None:
            stmt = stmt.where(
                _date_cursor(PortfolioExposureDaily.trade_date, PortfolioExposureDaily.id, cursor)
            )
        stmt = stmt.order_by(
            PortfolioExposureDaily.trade_date.desc(), PortfolioExposureDaily.id.desc()
        )
        rows = list(await self._session.scalars(stmt.limit(capped + 1)))
        has_more = len(rows) > capped
        rows = rows[:capped]
        next_cursor = (
            encode_cursor({"d": rows[-1].trade_date.isoformat(), "i": rows[-1].id})
            if has_more and rows
            else None
        )
        return rows, next_cursor

    async def count(self, user_id: uuid.UUID) -> int:
        return int(
            await self._session.scalar(
                select(func.count())
                .select_from(PortfolioExposureDaily)
                .where(PortfolioExposureDaily.user_id == user_id)
            )
            or 0
        )


class TradePositionSnapshotRepository:
    """`review.trade_position_snapshot`：逐笔 before/after（资产重放副产物）。"""

    __slots__ = ("_session",)

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def delete_range(self, user_id: uuid.UUID, date_from: date, date_to: date) -> int:
        result = await self._session.execute(
            delete(TradePositionSnapshot).where(
                TradePositionSnapshot.user_id == user_id,
                TradePositionSnapshot.trade_date >= date_from,
                TradePositionSnapshot.trade_date <= date_to,
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def delete_all(self, user_id: uuid.UUID) -> int:
        result = await self._session.execute(
            delete(TradePositionSnapshot).where(TradePositionSnapshot.user_id == user_id)
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def insert_rows(self, rows: Sequence[dict[str, object]]) -> None:
        if not rows:
            return
        await self._session.execute(insert(TradePositionSnapshot), list(rows))
        await self._session.flush()

    async def load_for_trade(
        self, user_id: uuid.UUID, *, trade_id: str
    ) -> list[TradePositionSnapshot]:
        stmt = (
            select(TradePositionSnapshot)
            .where(
                TradePositionSnapshot.user_id == user_id,
                TradePositionSnapshot.trade_id == trade_id,
            )
            .order_by(TradePositionSnapshot.rebuilt_at.desc())
        )
        return list(await self._session.scalars(stmt))

    async def load_rows(
        self,
        user_id: uuid.UUID,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        statuses: Sequence[str] | None = None,
    ) -> list[TradePositionSnapshot]:
        """按日期/状态载入快照（上下文构建只读消费，按交易日 + id 稳定排序）。"""
        stmt = select(TradePositionSnapshot).where(TradePositionSnapshot.user_id == user_id)
        if date_from is not None:
            stmt = stmt.where(TradePositionSnapshot.trade_date >= date_from)
        if date_to is not None:
            stmt = stmt.where(TradePositionSnapshot.trade_date <= date_to)
        if statuses is not None:
            stmt = stmt.where(TradePositionSnapshot.status.in_(tuple(statuses)))
        stmt = stmt.order_by(TradePositionSnapshot.trade_date.asc(), TradePositionSnapshot.id.asc())
        return list(await self._session.scalars(stmt))

    async def load_orphans(
        self,
        user_id: uuid.UUID,
        *,
        date_from: date | None,
        date_to: date | None,
    ) -> list[dict[str, object]]:
        """窗口内既有 orphan 行（重放前保存，重放后原样保留，不参与 delete+insert）。

        返回可直接回插的列字典（排除 DB 维护的 `created_at/updated_at`）。
        """
        return await self._load_snapshot_dicts(
            user_id, date_from=date_from, date_to=date_to, status="orphan"
        )

    async def load_by_dedupe_keys(
        self,
        user_id: uuid.UUID,
        *,
        dedupe_keys: Sequence[str],
        date_from: date | None,
        date_to: date | None,
    ) -> list[dict[str, object]]:
        """按 dedupe_key 载入窗口内快照行（软删前保存原值，重放后置 orphan 回插）。"""
        return await self._load_snapshot_dicts(
            user_id,
            date_from=date_from,
            date_to=date_to,
            dedupe_keys=dedupe_keys,
        )

    async def _load_snapshot_dicts(
        self,
        user_id: uuid.UUID,
        *,
        date_from: date | None,
        date_to: date | None,
        status: str | None = None,
        dedupe_keys: Sequence[str] | None = None,
    ) -> list[dict[str, object]]:
        columns = [
            column.name
            for column in TradePositionSnapshot.__table__.columns
            if column.name not in {"created_at", "updated_at"}
        ]
        batches: list[Sequence[str] | None]
        if dedupe_keys is None:
            batches = [None]
        else:
            if not dedupe_keys:
                return []
            batches = list(chunked(dedupe_keys))
        out: list[dict[str, object]] = []
        for batch in batches:
            stmt = select(TradePositionSnapshot).where(TradePositionSnapshot.user_id == user_id)
            if status is not None:
                stmt = stmt.where(TradePositionSnapshot.status == status)
            if batch is not None:
                stmt = stmt.where(TradePositionSnapshot.trade_dedupe_key.in_(batch))
            if date_from is not None:
                stmt = stmt.where(TradePositionSnapshot.trade_date >= date_from)
            if date_to is not None:
                stmt = stmt.where(TradePositionSnapshot.trade_date <= date_to)
            rows = list(await self._session.scalars(stmt))
            out.extend({name: getattr(row, name) for name in columns} for row in rows)
        return out

    async def mark_orphans(
        self,
        user_id: uuid.UUID,
        *,
        dedupe_keys: Sequence[str],
        date_from: date | None,
        date_to: date | None,
    ) -> int:
        """把窗口内软删/撤销流水的快照置 `orphan`（不删除、不重放）。"""
        if not dedupe_keys:
            return 0
        updated = 0
        for batch in chunked(dedupe_keys):
            stmt = update(TradePositionSnapshot).where(
                TradePositionSnapshot.user_id == user_id,
                TradePositionSnapshot.trade_dedupe_key.in_(batch),
            )
            if date_from is not None:
                stmt = stmt.where(TradePositionSnapshot.trade_date >= date_from)
            if date_to is not None:
                stmt = stmt.where(TradePositionSnapshot.trade_date <= date_to)
            result = await self._session.execute(stmt.values(status="orphan"))
            updated += int(getattr(result, "rowcount", 0) or 0)
        return updated

    async def count(self, user_id: uuid.UUID) -> int:
        return int(
            await self._session.scalar(
                select(func.count())
                .select_from(TradePositionSnapshot)
                .where(TradePositionSnapshot.user_id == user_id)
            )
            or 0
        )


__all__ = [
    "HoldingDailyRepository",
    "PortfolioExposureRepository",
    "TradePositionSnapshotRepository",
]
