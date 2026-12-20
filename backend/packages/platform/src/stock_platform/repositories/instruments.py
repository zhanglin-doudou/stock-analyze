"""证券目录仓储（`market.instrument` / `market.instrument_sync_state`）。

**显式例外**：`market.*` 是跨用户公共缓存（无 RLS、无 `user_id`），因此本仓储的
公共查询**不收 `user_id`**（与 `SectorRepository` 同一约定）。写路径只供 CLI
`sync-instruments` 使用；API 读路径只调用 `get`/`search_candidates` 等只读方法。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from stock_platform.market_models import Instrument, InstrumentSyncState

#: 搜索有界候选上限（应用层再精排，避免大结果集与 collation 差异）。
SEARCH_CANDIDATE_LIMIT = 200


class InstrumentRepository:
    """`market.instrument` 公共查询（不接收 user_id）。"""

    __slots__ = ("_session",)

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, instrument_id: str) -> Instrument | None:
        return await self._session.scalar(
            select(Instrument).where(Instrument.instrument_id == instrument_id)
        )

    async def get_many(self, instrument_ids: Iterable[str]) -> list[Instrument]:
        ids = sorted({item for item in instrument_ids if item})
        if not ids:
            return []
        rows = await self._session.scalars(
            select(Instrument).where(Instrument.instrument_id.in_(ids))
        )
        return list(rows)

    async def search_candidates(
        self, query: str, *, kinds: Sequence[str] | None = None
    ) -> list[Instrument]:
        """按代码/名称做**有界**候选查询（≤200），排序由应用层完成。"""
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        lowered = escaped.lower()
        conditions = [
            func.lower(Instrument.code) == lowered,
            func.lower(Instrument.name) == lowered,
            func.lower(Instrument.code).like(f"{lowered}%", escape="\\"),
            func.lower(Instrument.name).like(f"%{lowered}%", escape="\\"),
        ]
        stmt = (
            select(Instrument)
            .where(Instrument.is_searchable.is_(True))
            .where(or_(*conditions))
            .order_by(Instrument.instrument_id)
            .limit(SEARCH_CANDIDATE_LIMIT)
        )
        if kinds:
            stmt = stmt.where(Instrument.kind.in_(tuple(kinds)))
        rows = await self._session.scalars(stmt)
        return list(rows)

    async def active_ids_by_kind(self, kind: str) -> list[str]:
        rows = await self._session.scalars(
            select(Instrument.instrument_id)
            .where(Instrument.kind == kind)
            .where(Instrument.is_active.is_(True))
            .where(Instrument.source == "akshare")
            .order_by(Instrument.instrument_id)
        )
        return list(rows)

    async def get_sync_state(self, dataset_key: str) -> InstrumentSyncState | None:
        return await self._session.get(InstrumentSyncState, dataset_key)

    async def distinct_user_benchmark_ids(self) -> list[str]:
        """全部用户 distinct benchmark_id（跨租户；CLI 用 owner 连接调用）。"""
        from stock_platform.models import UserSetting

        rows = await self._session.scalars(select(UserSetting.benchmark_id).distinct())
        return sorted({item for item in rows if item})


__all__ = ["SEARCH_CANDIDATE_LIMIT", "InstrumentRepository"]
