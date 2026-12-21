"""目录完整性守卫（纯函数，设计 v1.3 §4.2）+ 批量 upsert 分批回归。"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.dialects import postgresql
from stock_platform.benchmark_catalog import (
    InstrumentSnapshotRow,
    apply_catalog_snapshot,
    evaluate_guard,
)


def test_first_sync_passes() -> None:
    passed, status, _ = evaluate_guard(
        new_entity_count=100, previous_entity_count=0, tombstone_candidates=0
    )
    assert passed is True
    assert status == "first_sync"


def test_entity_drop_below_80pct_fails() -> None:
    passed, status, _ = evaluate_guard(
        new_entity_count=79, previous_entity_count=100, tombstone_candidates=0
    )
    assert passed is False
    assert status == "failed_entity_drop"


def test_entity_drop_at_80pct_passes() -> None:
    passed, status, _ = evaluate_guard(
        new_entity_count=80, previous_entity_count=100, tombstone_candidates=0
    )
    assert passed is True
    assert status == "ok"


def test_tombstone_spike_above_20pct_fails() -> None:
    passed, status, _ = evaluate_guard(
        new_entity_count=100, previous_entity_count=100, tombstone_candidates=21
    )
    assert passed is False
    assert status == "failed_tombstone_spike"


def test_tombstone_spike_at_20pct_passes() -> None:
    passed, _status, _ = evaluate_guard(
        new_entity_count=100, previous_entity_count=100, tombstone_candidates=20
    )
    assert passed is True


def test_guard_override_passes_and_marks_reason() -> None:
    passed, status, reason = evaluate_guard(
        new_entity_count=1,
        previous_entity_count=100,
        tombstone_candidates=90,
        guard_override=True,
    )
    assert passed is True
    assert status == "override"
    assert "guard_override" in reason


class _StubSession:
    """只记录 `execute` 收到的语句；目录为空、无同步状态。"""

    def __init__(self) -> None:
        self.statements: list[object] = []

    async def get(self, _model: object, _key: object) -> None:
        return None

    async def scalars(self, _stmt: object) -> list[object]:
        return []

    async def execute(self, stmt: object) -> None:
        self.statements.append(stmt)

    async def flush(self) -> None:
        return None


async def test_upsert_is_chunked_under_asyncpg_param_limit() -> None:
    # 回归：全量个股目录（5000+ 行）曾一次性 INSERT，超过 asyncpg 单语句 32767 参数上限。
    rows = [
        InstrumentSnapshotRow(
            instrument_id=f"stock:{index:06d}",
            kind="stock",
            code=f"{index:06d}",
            exchange="SH",
            name=f"标的{index}",
            return_basis="price",
            price_precision=2,
            bar_symbol=f"{index:06d}",
            vendor_api="eastmoney",
            vendor_symbol=f"{index:06d}",
        )
        for index in range(1200)
    ]
    session = _StubSession()
    result = await apply_catalog_snapshot(
        session,
        dataset_key="catalog_stock",
        rows=rows,
        now=datetime(2026, 12, 21, tzinfo=UTC),
    )
    assert result.status == "ok"
    upserts = [stmt for stmt in session.statements if stmt.table.name == "instrument"]  # type: ignore[attr-defined]
    assert len(upserts) == 3  # 1200 行 / 500 行一批
    for stmt in upserts:
        params = stmt.compile(dialect=postgresql.dialect()).params  # type: ignore[attr-defined]
        assert len(params) <= 32767
