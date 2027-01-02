"""逐笔入场/退出上下文仓储（认知策略 P0，T-CS-01/T-CS-11 骨架）。

约定：
- 所有方法显式收 `user_id`；事务由调用方持有。
- 幂等键 `(user_id, trade_dedupe_key, definition_version, scenario_hash)`：
  重导换 `trade_id` 后仍按 dedupe_key 覆盖，不丢上下文。
- 失效删除按 `holding_definition_version/holdings_built_through/data_as_of/sector_as_of/
  bars_fingerprint/scenario_hash` 判断由调用方决定；本层只提供按 key 删除原语。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.constants import CURSOR_MAX_LIMIT
from stock_contracts.errors import ApiError, ErrorCode
from stock_platform.batching import chunked
from stock_platform.cursor import decode_cursor, encode_cursor

from stock_review.models import TradeContext

#: 单条 INSERT 的行数上限（67 列 × 400 = 26800 参数，低于 asyncpg 32767 上限）。
_UPSERT_BATCH_SIZE = 400


class TradeContextRepository:
    """`review.trade_context` 读写；按 dedupe_key 批量 upsert。"""

    __slots__ = ("_session",)

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def upsert_rows(self, rows: Sequence[dict[str, object]]) -> None:
        """按唯一键 upsert（同批重跑幂等；`id` 由调用方确定性生成）。

        分块执行：单语句参数数受 asyncpg 32767 限制，必须按 `_UPSERT_BATCH_SIZE` 切批。
        """
        if not rows:
            return
        key_columns = {
            "id",
            "user_id",
            "trade_dedupe_key",
            "definition_version",
            "scenario_hash",
            "created_at",
        }
        for start in range(0, len(rows), _UPSERT_BATCH_SIZE):
            statement = pg_insert(TradeContext).values(
                list(rows[start : start + _UPSERT_BATCH_SIZE])
            )
            statement = statement.on_conflict_do_update(
                constraint="uq_trade_context_user_dedupe_scenario",
                set_={
                    column.name: statement.excluded[column.name]
                    for column in TradeContext.__table__.columns
                    if column.name not in key_columns
                },
            )
            await self._session.execute(statement)
        await self._session.flush()

    async def delete_by_dedupe_keys(
        self,
        user_id: uuid.UUID,
        *,
        definition_version: str,
        scenario_hash: str,
        dedupe_keys: Sequence[str],
    ) -> int:
        if not dedupe_keys:
            return 0
        deleted = 0
        for batch in chunked(dedupe_keys):
            result = await self._session.execute(
                delete(TradeContext).where(
                    TradeContext.user_id == user_id,
                    TradeContext.definition_version == definition_version,
                    TradeContext.scenario_hash == scenario_hash,
                    TradeContext.trade_dedupe_key.in_(batch),
                )
            )
            deleted += int(getattr(result, "rowcount", 0) or 0)
        return deleted

    async def delete_all(self, user_id: uuid.UUID) -> int:
        result = await self._session.execute(
            delete(TradeContext).where(TradeContext.user_id == user_id)
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def mark_orphans(
        self,
        user_id: uuid.UUID,
        *,
        dedupe_keys: Sequence[str],
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> int:
        """软删/撤销流水的上下文置 `orphan`（最高优先级；恢复时重算翻转）。"""
        if not dedupe_keys:
            return 0
        updated = 0
        for batch in chunked(dedupe_keys):
            stmt = update(TradeContext).where(
                TradeContext.user_id == user_id,
                TradeContext.trade_dedupe_key.in_(batch),
            )
            if date_from is not None:
                stmt = stmt.where(TradeContext.trade_date >= date_from)
            if date_to is not None:
                stmt = stmt.where(TradeContext.trade_date <= date_to)
            result = await self._session.execute(stmt.values(status="orphan"))
            updated += int(getattr(result, "rowcount", 0) or 0)
        return updated

    async def get(
        self,
        user_id: uuid.UUID,
        *,
        trade_dedupe_key: str,
        definition_version: str,
        scenario_hash: str,
    ) -> TradeContext | None:
        stmt = select(TradeContext).where(
            TradeContext.user_id == user_id,
            TradeContext.trade_dedupe_key == trade_dedupe_key,
            TradeContext.definition_version == definition_version,
            TradeContext.scenario_hash == scenario_hash,
        )
        return await self._session.scalar(stmt)

    async def load_for_trade(self, user_id: uuid.UUID, *, trade_id: str) -> list[TradeContext]:
        stmt = (
            select(TradeContext)
            .where(TradeContext.user_id == user_id, TradeContext.trade_id == trade_id)
            .order_by(TradeContext.computed_at.desc())
        )
        return list(await self._session.scalars(stmt))

    async def load_for_scenario(
        self,
        user_id: uuid.UUID,
        *,
        definition_version: str,
        scenario_hash: str,
    ) -> list[TradeContext]:
        """载入当前口径/场景的全部上下文（增量判定与 trade_id 回填用）。"""
        stmt = select(TradeContext).where(
            TradeContext.user_id == user_id,
            TradeContext.definition_version == definition_version,
            TradeContext.scenario_hash == scenario_hash,
        )
        return list(await self._session.scalars(stmt))

    async def page(
        self,
        user_id: uuid.UUID,
        *,
        date_from: date | None,
        date_to: date | None,
        security_code: str | None,
        side: str | None,
        scenario_hash: str | None,
        status: str | None = None,
        limit: int,
        cursor: str | None,
    ) -> tuple[list[TradeContext], str | None]:
        """`(trade_date, id)` 倒序分页；`has_more` 用 limit+1。"""
        capped = max(1, min(limit, CURSOR_MAX_LIMIT))
        stmt = select(TradeContext).where(TradeContext.user_id == user_id)
        if date_from is not None:
            stmt = stmt.where(TradeContext.trade_date >= date_from)
        if date_to is not None:
            stmt = stmt.where(TradeContext.trade_date <= date_to)
        if security_code is not None:
            stmt = stmt.where(TradeContext.security_code == security_code)
        if side is not None:
            stmt = stmt.where(TradeContext.side == side)
        if scenario_hash is not None:
            stmt = stmt.where(TradeContext.scenario_hash == scenario_hash)
        if status is None:
            stmt = stmt.where(TradeContext.status != "orphan")
        else:
            stmt = stmt.where(TradeContext.status == status)
        if cursor is not None:
            payload = decode_cursor(cursor)
            try:
                cursor_date = date.fromisoformat(payload["d"])
                cursor_id = payload["i"]
            except (KeyError, ValueError) as exc:
                raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标字段缺失") from exc
            stmt = stmt.where(
                (TradeContext.trade_date < cursor_date)
                | ((TradeContext.trade_date == cursor_date) & (TradeContext.id < cursor_id))
            )
        stmt = stmt.order_by(TradeContext.trade_date.desc(), TradeContext.id.desc())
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
                .select_from(TradeContext)
                .where(TradeContext.user_id == user_id)
            )
            or 0
        )


__all__ = ["TradeContextRepository"]
