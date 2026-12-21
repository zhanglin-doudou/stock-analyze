"""证券目录同步：upsert + 缺席计数 + tombstone + 完整性守卫（设计 v1.3 §4.2/§4.3）。

* legacy/seed 行（`source='legacy'`）**永不**参与缺席计数、永不被 tombstone；
* 缺席计数只作用于同一 `dataset_key`（按 kind 区分）且 `source='akshare'` 的行；
* 先做快照完整性守卫（80% 实体守卫 + 20% 墓碑尖峰），失败整批放弃、保留旧目录；
* 状态机：`ok` / `stale`（失败但旧快照可用）/ `failed`（失败且无旧快照）/ `catalog_missing`。

写路径只供 CLI `sync-instruments`；读路径见 `InstrumentRepository`。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from stock_platform.market_models import Instrument, InstrumentSyncState
from stock_platform.repositories.instruments import InstrumentRepository

#: dataset_key → kind（缺席计数只在本 kind 内进行）。
DATASET_KIND: dict[str, str] = {
    "catalog_index": "index",
    "catalog_etf": "etf",
    "catalog_stock": "stock",
}

_ENTITY_DROP_RATIO = 0.80
_TOMBSTONE_SPIKE_RATIO = 0.20
#: 单条 INSERT 的行数上限：asyncpg 单语句参数上限 32767，upsert 每行 21 个参数，
#: 全量个股目录（5000+ 行）一次性写入会超限，必须分批。
_UPSERT_CHUNK = 500


@dataclass(slots=True)
class InstrumentSnapshotRow:
    """目录快照的一行（来自 akshare 目录接口）。"""

    instrument_id: str
    kind: str
    code: str
    exchange: str
    name: str
    return_basis: str
    price_precision: int
    bar_symbol: str
    vendor_api: str
    vendor_symbol: str
    benchmark_eligible: bool = False
    listed_on: date | None = None


@dataclass(slots=True)
class CatalogApplyResult:
    dataset_key: str
    status: str
    guard_status: str
    guard_reason: str
    entity_count: int
    previous_entity_count: int
    tombstone_count: int = 0
    missing_but_active_count: int = 0
    inserted: int = 0
    updated: int = 0


@dataclass(slots=True)
class CatalogHealth:
    """目录整体健康度（供搜索/设置判定 catalog_missing / catalog_stale）。"""

    synced: bool
    stale: bool
    status_by_dataset: dict[str, str] = field(default_factory=dict)

    @property
    def status(self) -> str:
        if not self.synced:
            return "catalog_missing"
        if self.stale:
            return "catalog_stale"
        return "ok"


def evaluate_guard(
    *,
    new_entity_count: int,
    previous_entity_count: int,
    tombstone_candidates: int,
    guard_override: bool = False,
) -> tuple[bool, str, str]:
    """快照完整性守卫（纯函数）。返回 `(passed, guard_status, reason)`。"""
    if guard_override:
        return True, "override", "guard_override=true"
    if previous_entity_count <= 0:
        return True, "first_sync", ""
    if new_entity_count < int(previous_entity_count * _ENTITY_DROP_RATIO):
        return (
            False,
            "failed_entity_drop",
            f"新目录实体 {new_entity_count} < 上一快照 {previous_entity_count} 的 80%",
        )
    if tombstone_candidates > int(previous_entity_count * _TOMBSTONE_SPIKE_RATIO):
        return (
            False,
            "failed_tombstone_spike",
            f"本次拟墓碑 {tombstone_candidates} > 上一快照 {previous_entity_count} 的 20%",
        )
    return True, "ok", ""


def _checksum(rows: list[InstrumentSnapshotRow]) -> str:
    payload = "|".join(sorted(row.instrument_id for row in rows))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def catalog_health(session: AsyncSession) -> CatalogHealth:
    """读取全部 dataset 的同步状态；无任何成功快照 → `synced=False`。"""
    rows = list(await session.scalars(select(InstrumentSyncState)))
    status_by_dataset = {row.dataset_key: row.status for row in rows}
    synced = any(row.status in {"ok", "stale"} for row in rows)
    stale = any(row.status == "stale" for row in rows)
    return CatalogHealth(synced=synced, stale=stale, status_by_dataset=status_by_dataset)


async def apply_catalog_snapshot(
    session: AsyncSession,
    *,
    dataset_key: str,
    rows: list[InstrumentSnapshotRow],
    now: datetime,
    source: str = "akshare",
    catalog_version: str = "",
    guard_override: bool = False,
    guard_override_reason: str | None = None,
) -> CatalogApplyResult:
    """整批应用一份目录快照（先守卫后写入；失败保留旧目录）。"""
    kind = DATASET_KIND.get(dataset_key)
    if kind is None:
        raise ValueError(f"未知 dataset_key: {dataset_key}")
    repo = InstrumentRepository(session)
    previous_state = await repo.get_sync_state(dataset_key)
    previous_count = previous_state.entity_count if previous_state is not None else 0

    existing_rows = list(
        await session.scalars(
            select(Instrument).where(Instrument.kind == kind).where(Instrument.source == "akshare")
        )
    )
    incoming_ids = {row.instrument_id for row in rows}
    tombstone_candidates = 0
    missing_but_active = 0
    for existing in existing_rows:
        if existing.instrument_id in incoming_ids:
            continue
        if not existing.is_active:
            continue
        if existing.miss_count + 1 >= 2:
            tombstone_candidates += 1
        else:
            missing_but_active += 1

    passed, guard_status, guard_reason = evaluate_guard(
        new_entity_count=len(rows),
        previous_entity_count=previous_count,
        tombstone_candidates=tombstone_candidates,
        guard_override=guard_override,
    )
    if not passed:
        result = CatalogApplyResult(
            dataset_key=dataset_key,
            status="stale" if previous_count > 0 else "failed",
            guard_status=guard_status,
            guard_reason=guard_reason,
            entity_count=previous_count,
            previous_entity_count=previous_count,
        )
        await _upsert_sync_state(
            session,
            dataset_key=dataset_key,
            status=result.status,
            now=now,
            entity_count=previous_count,
            previous_entity_count=previous_count,
            tombstone_count=0,
            missing_but_active_count=missing_but_active,
            guard_status=guard_status,
            guard_reason=guard_reason,
            guard_override=guard_override,
            guard_override_reason=guard_override_reason,
            source=source,
            checksum=_checksum(rows),
        )
        return result

    # ── upsert（命中行复活：is_active=true、miss_count=0、清墓碑）────────────
    if rows:
        for chunk_start in range(0, len(rows), _UPSERT_CHUNK):
            values = [
                {
                    "instrument_id": row.instrument_id,
                    "kind": row.kind,
                    "code": row.code,
                    "exchange": row.exchange,
                    "name": row.name,
                    "return_basis": row.return_basis,
                    "price_precision": row.price_precision,
                    "bar_symbol": row.bar_symbol,
                    "vendor_api": row.vendor_api,
                    "vendor_symbol": row.vendor_symbol,
                    "is_active": True,
                    "is_searchable": True,
                    "benchmark_eligible": row.benchmark_eligible,
                    "listed_on": row.listed_on,
                    "delisted_on": None,
                    "last_seen_at": now,
                    "miss_count": 0,
                    "first_miss_at": None,
                    "tombstoned_at": None,
                    "source": source,
                    "catalog_version": catalog_version,
                    "pulled_at": now,
                }
                for row in rows[chunk_start : chunk_start + _UPSERT_CHUNK]
            ]
            stmt = pg_insert(Instrument).values(values)
            stmt = stmt.on_conflict_do_update(
                index_elements=["instrument_id"],
                set_={
                    "kind": stmt.excluded.kind,
                    "code": stmt.excluded.code,
                    "exchange": stmt.excluded.exchange,
                    "name": stmt.excluded.name,
                    "return_basis": stmt.excluded.return_basis,
                    "price_precision": stmt.excluded.price_precision,
                    "bar_symbol": stmt.excluded.bar_symbol,
                    "vendor_api": stmt.excluded.vendor_api,
                    "vendor_symbol": stmt.excluded.vendor_symbol,
                    "is_active": True,
                    "is_searchable": True,
                    "benchmark_eligible": stmt.excluded.benchmark_eligible,
                    "delisted_on": None,
                    "last_seen_at": now,
                    "miss_count": 0,
                    "first_miss_at": None,
                    "tombstoned_at": None,
                    "source": source,
                    "catalog_version": catalog_version,
                    "pulled_at": now,
                    "updated_at": now,
                },
            )
            await session.execute(stmt)

    # ── 缺席计数 + 连续 2 次墓碑 ────────────────────────────────────────
    tombstone_count = 0
    for existing in existing_rows:
        if existing.instrument_id in incoming_ids or not existing.is_active:
            continue
        existing.miss_count = existing.miss_count + 1
        if existing.first_miss_at is None:
            existing.first_miss_at = now
        if existing.miss_count >= 2:
            existing.is_active = False
            existing.delisted_on = existing.first_miss_at.date()
            existing.tombstoned_at = now
            tombstone_count += 1
        existing.pulled_at = now
    await session.flush()

    await _upsert_sync_state(
        session,
        dataset_key=dataset_key,
        status="ok",
        now=now,
        entity_count=len(rows),
        previous_entity_count=previous_count,
        tombstone_count=tombstone_count,
        missing_but_active_count=missing_but_active,
        guard_status="override" if guard_override else "ok",
        guard_reason=guard_override_reason or "",
        guard_override=guard_override,
        guard_override_reason=guard_override_reason,
        source=source,
        checksum=_checksum(rows),
    )
    return CatalogApplyResult(
        dataset_key=dataset_key,
        status="ok",
        guard_status="override" if guard_override else "ok",
        guard_reason=guard_override_reason or "",
        entity_count=len(rows),
        previous_entity_count=previous_count,
        tombstone_count=tombstone_count,
        missing_but_active_count=missing_but_active,
        inserted=len(rows),
    )


async def _upsert_sync_state(
    session: AsyncSession,
    *,
    dataset_key: str,
    status: str,
    now: datetime,
    entity_count: int,
    previous_entity_count: int,
    tombstone_count: int,
    missing_but_active_count: int,
    guard_status: str,
    guard_reason: str,
    guard_override: bool,
    guard_override_reason: str | None,
    source: str,
    checksum: str,
) -> None:
    stmt = pg_insert(InstrumentSyncState).values(
        dataset_key=dataset_key,
        status=status,
        as_of=now.date(),
        entity_count=entity_count,
        previous_entity_count=previous_entity_count,
        tombstone_count=tombstone_count,
        missing_but_active_count=missing_but_active_count,
        guard_status=guard_status,
        guard_reason=guard_reason[:256],
        guard_override=guard_override,
        guard_override_reason=(guard_override_reason or None),
        source=source,
        checksum=checksum,
        pulled_at=now,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["dataset_key"],
        set_={
            "status": stmt.excluded.status,
            "as_of": stmt.excluded.as_of,
            "entity_count": stmt.excluded.entity_count,
            "previous_entity_count": stmt.excluded.previous_entity_count,
            "tombstone_count": stmt.excluded.tombstone_count,
            "missing_but_active_count": stmt.excluded.missing_but_active_count,
            "guard_status": stmt.excluded.guard_status,
            "guard_reason": stmt.excluded.guard_reason,
            "guard_override": stmt.excluded.guard_override,
            "guard_override_reason": stmt.excluded.guard_override_reason,
            "source": stmt.excluded.source,
            "checksum": stmt.excluded.checksum,
            "pulled_at": stmt.excluded.pulled_at,
        },
    )
    await session.execute(stmt)


__all__ = [
    "DATASET_KIND",
    "CatalogApplyResult",
    "CatalogHealth",
    "InstrumentSnapshotRow",
    "apply_catalog_snapshot",
    "catalog_health",
    "evaluate_guard",
]
