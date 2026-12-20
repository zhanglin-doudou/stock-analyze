"""目录同步集成：upsert / 80% 守卫 / 连续 2 次墓碑 / legacy 豁免（设计 v1.3 §4.2）。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from stock_platform.benchmark_catalog import InstrumentSnapshotRow, apply_catalog_snapshot
from stock_platform.market_models import Instrument, InstrumentSyncState

pytestmark = pytest.mark.asyncio


def _rows(prefix: str, count: int) -> list[InstrumentSnapshotRow]:
    return [
        InstrumentSnapshotRow(
            instrument_id=f"{prefix}:{index:05d}",
            kind="index",
            code=f"{index:06d}",
            exchange="SH",
            name=f"测试指数{index}",
            return_basis="price",
            price_precision=2,
            bar_symbol=f"idx:{index:06d}",
            vendor_api="akshare_index",
            vendor_symbol=f"{index:06d}",
        )
        for index in range(count)
    ]


async def _cleanup(engine: AsyncEngine, prefix: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(delete(Instrument).where(Instrument.instrument_id.like(f"{prefix}:%")))
        await conn.execute(
            delete(InstrumentSyncState).where(InstrumentSyncState.dataset_key == "catalog_index")
        )


async def test_catalog_guard_tombstone_and_legacy_exemption(owner_engine: AsyncEngine) -> None:
    prefix = "idx9"
    session_factory = async_sessionmaker(owner_engine, expire_on_commit=False)
    now = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
    try:
        async with session_factory() as session:
            first = await apply_catalog_snapshot(
                session, dataset_key="catalog_index", rows=_rows(prefix, 10), now=now
            )
            await session.commit()
        assert first.status == "ok"
        assert first.entity_count == 10

        # 80% 实体守卫：7 < 8 → 失败保留旧目录，状态 stale。
        async with session_factory() as session:
            shrunk = await apply_catalog_snapshot(
                session, dataset_key="catalog_index", rows=_rows(prefix, 7), now=now
            )
            await session.commit()
        assert shrunk.status == "stale"
        assert shrunk.guard_status == "failed_entity_drop"
        async with session_factory() as session:
            active = list(
                await session.scalars(
                    select(Instrument.instrument_id)
                    .where(Instrument.instrument_id.like(f"{prefix}:%"))
                    .where(Instrument.is_active.is_(True))
                )
            )
        assert len(active) == 10  # 旧目录未被删

        # 第 2、3 次缺 1 只 → 连续两次 miss 后墓碑。
        for _ in range(2):
            async with session_factory() as session:
                await apply_catalog_snapshot(
                    session,
                    dataset_key="catalog_index",
                    rows=_rows(prefix, 9),
                    now=now,
                )
                await session.commit()
        async with session_factory() as session:
            missing = await session.get(Instrument, f"{prefix}:00009")
            assert missing is not None
            assert missing.is_active is False
            assert missing.miss_count >= 2
            assert missing.tombstoned_at is not None
            # legacy 别名永不参与墓碑。
            legacy = await session.get(Instrument, "hs300_tr")
            assert legacy is not None
            assert legacy.source == "legacy"
            assert legacy.is_active is True
    finally:
        await _cleanup(owner_engine, prefix)
