"""T-CS-11 集成：上下文构建、失效命中、orphan 翻转与 trade_id 回填。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine
from stock_contracts.clock import FrozenClock
from stock_contracts.enums import JobStatus
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.ports import Bar
from stock_review.application.assets import build_assets
from stock_review.application.trade_context import (
    build_trade_context,
    build_trade_context_job,
)
from stock_review.models import TradeContext, TradeForwardReturn

pytestmark = [pytest.mark.integration]

CLOCK = FrozenClock("2026-06-30T17:00:00+08:00")
BASE_UPDATED_AT = datetime.fromisoformat("2026-06-01T00:00:00+08:00")
LATER_UPDATED_AT = datetime.fromisoformat("2026-07-01T00:00:00+08:00")

INSERT_TRADE_SQL = """
insert into ledger.trade (
    id, user_id, trade_date, security_code, security_name, summary, side,
    quantity_units, price_units, amount_units, commission_units, stamp_tax_units,
    other_fee_units, cash_balance_units, cash_balance_available, category,
    dedupe_key, occurrence_idx, source, version, line_no, updated_at
) values (
    :id, :user_id, :trade_date, :security_code, :security_name, :summary, :side,
    :quantity_units, :price_units, :amount_units, 0, 0,
    0, :cash_balance_units, :cash_balance_available, :category,
    :dedupe_key, 0, 'import', :version, :line_no, :updated_at
)
"""


def cents(value: str) -> int:
    from decimal import Decimal

    return int(Decimal(value) * Decimal(100))


def price(value: str) -> int:
    from decimal import Decimal

    return int(Decimal(value) * Decimal(10**6))


def shares(value: str) -> int:
    from decimal import Decimal

    return int(Decimal(value) * Decimal(10**4))


class _StubMarket:
    capabilities = SimpleNamespace(mode="replay")

    def __init__(self, bars: list[Bar], as_of: date) -> None:
        self.bars = bars
        self.as_of = as_of

    async def get_daily_bars(self, symbols: list[str], start: date, end: date) -> list[Bar]:
        effective_end = min(end, self.as_of)
        if effective_end < start:
            return []
        return [
            bar
            for bar in self.bars
            if bar.symbol in symbols and start <= bar.trade_date <= effective_end
        ]


def _business_days(start: date, end: date) -> list[date]:
    days: list[date] = []
    day = start
    while day <= end:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def _market() -> _StubMarket:
    days = _business_days(date(2025, 9, 1), date(2026, 6, 30))
    stock = [Bar("300001", day, price("10.00"), 0) for day in days]
    benchmark = [Bar("hs300_tr", day, price("4000.00"), 0) for day in days]
    return _StubMarket([*stock, *benchmark], as_of=date(2026, 6, 30))


async def _insert_user(engine: AsyncEngine) -> uuid.UUID:
    user_id = uuid.uuid4()
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into platform.user (id, email, password_hash, role, status) "
                "values (:id, :email, 'x', 'user', 'active')"
            ),
            {"id": user_id, "email": f"{user_id.hex[:12]}@example.com"},
        )
    return user_id


async def _seed_trade(
    engine: AsyncEngine,
    user_id: uuid.UUID,
    *,
    trade_date: date,
    code: str,
    category: str,
    side: str,
    quantity_units: int = 0,
    price_units: int = 0,
    amount_units: int = 0,
    cash_balance_units: int | None = None,
    line_no: int = 1,
    updated_at: datetime = BASE_UPDATED_AT,
    trade_id: str | None = None,
    dedupe_key: str | None = None,
) -> str:
    resolved_id = trade_id or f"trd_{uuid.uuid4().hex[:12]}"
    async with engine.begin() as conn:
        await conn.execute(
            text(INSERT_TRADE_SQL),
            {
                "id": resolved_id,
                "user_id": user_id,
                "trade_date": trade_date,
                "security_code": code,
                "security_name": code,
                "summary": category,
                "side": side,
                "quantity_units": quantity_units,
                "price_units": price_units,
                "amount_units": amount_units,
                "cash_balance_units": cash_balance_units,
                "cash_balance_available": cash_balance_units is not None,
                "category": category,
                "dedupe_key": dedupe_key or resolved_id,
                "version": 1,
                "line_no": line_no,
                "updated_at": updated_at,
            },
        )
    return resolved_id


async def _soft_delete(engine: AsyncEngine, trade_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "update ledger.trade set deleted_at = :at, version = version + 1, "
                "updated_at = :updated_at where id = :id"
            ),
            {"at": LATER_UPDATED_AT, "updated_at": LATER_UPDATED_AT, "id": trade_id},
        )


async def _restore(engine: AsyncEngine, trade_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "update ledger.trade set deleted_at = null, version = version + 1, "
                "updated_at = :updated_at where id = :id"
            ),
            {"updated_at": LATER_UPDATED_AT, "id": trade_id},
        )


async def _change_trade_id(engine: AsyncEngine, old_id: str, new_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "update ledger.trade set id = :new_id, version = version + 1, "
                "updated_at = :updated_at where id = :old_id"
            ),
            {"new_id": new_id, "old_id": old_id, "updated_at": LATER_UPDATED_AT},
        )


@pytest_asyncio.fixture
async def app_db(settings: Settings) -> AsyncIterator[Database]:
    db = Database(settings, role="app")
    try:
        yield db
    finally:
        await db.dispose()


async def _build(
    db: Database, user_id: uuid.UUID, market: _StubMarket, clock: FrozenClock = CLOCK
) -> None:
    async with db.tenant_tx(user_id) as session:
        await build_assets(
            session, user_id=user_id, clock=clock, market_data=cast(Any, market), mode="auto"
        )


async def _build_context(
    db: Database, user_id: uuid.UUID, market: _StubMarket, clock: FrozenClock = CLOCK
) -> Any:
    async with db.tenant_tx(user_id) as session:
        return await build_trade_context(
            session, user_id=user_id, clock=clock, market_data=cast(Any, market)
        )


async def _contexts(db: Database, user_id: uuid.UUID) -> list[TradeContext]:
    async with db.tenant_tx(user_id) as session:
        return list(await session.scalars(select(TradeContext).order_by(TradeContext.id)))


async def test_context_build_incremental_orphan_and_trade_id_backfill(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2025, 12, 31),
        code="CASH",
        category="other",
        side="buy",
        amount_units=0,
        cash_balance_units=cents("100000.00"),
        line_no=1,
        updated_at=datetime.fromisoformat("2026-05-01T00:00:00+08:00"),
    )
    buy_id = await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 3, 2),
        code="300001",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("10.00"),
        amount_units=-cents("1000.00"),
        cash_balance_units=cents("99000.00"),
        line_no=2,
        updated_at=datetime.fromisoformat("2026-05-15T00:00:00+08:00"),
        dedupe_key="dk-buy",
    )
    market = _market()
    await _build(app_db, user_id, market)

    summary = await _build_context(app_db, user_id, market)
    assert summary.computed == 1
    assert summary.kept == 0
    rows = await _contexts(app_db, user_id)
    assert len(rows) == 1
    row = rows[0]
    assert row.trade_id == buy_id
    assert row.trade_version == 1
    assert row.status != "orphan"
    assert row.weight_mv_total_after_units is not None
    assert row.position_after_units == shares("100")
    assert row.industry_status_after == "missing"
    assert {"field": "industry_status_after", "code": "SECTOR_SYMBOL_NOT_MAPPED"} in row.missing

    repeat = await _build_context(app_db, user_id, market)
    assert repeat.computed == 0
    assert repeat.kept == 1

    # forward 缓存刷新（pending/missing → ok）应触发重算，而不是只按 bars 指纹命中。
    async with app_db.tenant_tx(user_id) as session:
        session.add(
            TradeForwardReturn(
                id="fwd_ctx_5",
                user_id=user_id,
                trade_dedupe_key="dk-buy",
                trade_id=buy_id,
                side="buy",
                d0=date(2026, 3, 2),
                horizon=5,
                status="ok",
                base_shifted=False,
                data_as_of=date(2026, 6, 30),
                calendar_basis="benchmark",
                benchmark_id="hs300_tr",
                definition_version="1.2",
                trade_version=1,
                ret_b2_units=1_000_000,
                max_close_units=None,
                bars_fingerprint="x",
                computed_at=CLOCK.now(),
            )
        )
        await session.flush()
    refreshed = await _build_context(app_db, user_id, market)
    assert refreshed.computed == 1
    assert (await _contexts(app_db, user_id))[0].post_buy_5_units == 1_000_000

    await _soft_delete(owner_engine, buy_id)
    await _build(app_db, user_id, market)
    orphaned = await _build_context(app_db, user_id, market)
    assert orphaned.orphaned >= 1
    assert (await _contexts(app_db, user_id))[0].status == "orphan"

    await _restore(owner_engine, buy_id)
    await _build(app_db, user_id, market)
    restored = await _build_context(app_db, user_id, market)
    assert restored.computed == 1
    assert (await _contexts(app_db, user_id))[0].status != "orphan"

    new_id = f"trd_{uuid.uuid4().hex[:12]}"
    await _change_trade_id(owner_engine, buy_id, new_id)
    await _build(app_db, user_id, market)
    backfilled = await _build_context(app_db, user_id, market)
    assert backfilled.computed == 1
    assert (await _contexts(app_db, user_id))[0].trade_id == new_id


async def test_context_not_orphaned_when_deleted_row_shares_dedupe_key(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    """整表重导入：软删行与 live 行同 dedupe_key 时，新算出的上下文不得被置 orphan。"""
    user_id = await _insert_user(owner_engine)
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2025, 12, 31),
        code="CASH",
        category="other",
        side="buy",
        amount_units=0,
        cash_balance_units=cents("100000.00"),
        line_no=1,
        updated_at=datetime.fromisoformat("2026-05-01T00:00:00+08:00"),
    )
    old_id = await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 3, 2),
        code="300001",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("10.00"),
        amount_units=-cents("1000.00"),
        cash_balance_units=cents("99000.00"),
        line_no=2,
        updated_at=datetime.fromisoformat("2026-05-15T00:00:00+08:00"),
        dedupe_key="dk-buy",
    )
    market = _market()
    await _build(app_db, user_id, market)

    # 模拟重新导入：旧行软删，新行沿用同一 dedupe_key（新 trade_id）。
    await _soft_delete(owner_engine, old_id)
    new_id = f"trd_{uuid.uuid4().hex[:12]}"
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 3, 2),
        code="300001",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("10.00"),
        amount_units=-cents("1000.00"),
        cash_balance_units=cents("99000.00"),
        line_no=2,
        updated_at=LATER_UPDATED_AT,
        trade_id=new_id,
        dedupe_key="dk-buy",
    )
    await _build(app_db, user_id, market)

    summary = await _build_context(app_db, user_id, market)
    assert summary.computed == 1, summary
    rows = await _contexts(app_db, user_id)
    assert len(rows) == 1
    assert rows[0].trade_id == new_id
    assert rows[0].status != "orphan"


async def test_context_lock_blocks_concurrent_builder(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2025, 12, 31),
        code="CASH",
        category="other",
        side="buy",
        amount_units=0,
        cash_balance_units=cents("100000.00"),
        line_no=1,
    )
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 3, 2),
        code="300001",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("10.00"),
        amount_units=-cents("1000.00"),
        line_no=2,
        dedupe_key="dk-buy-2",
    )
    market = _market()
    await _build(app_db, user_id, market)

    from stock_contracts.errors import ApiError, ErrorCode

    async with owner_engine.connect() as conn, conn.begin():
        await conn.execute(
            text("select pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"{user_id}:trade_context"},
        )
        async with app_db.tenant_tx(user_id) as session:
            with pytest.raises(ApiError) as exc:
                await build_trade_context(
                    session, user_id=user_id, clock=CLOCK, market_data=cast(Any, market)
                )
            assert exc.value.code is ErrorCode.JOB_ALREADY_RUNNING


class _FakeQueue:
    def __init__(self) -> None:
        self.progress_calls: list[tuple[int, str]] = []
        self.finished: tuple[JobStatus, dict[str, Any] | None] | None = None

    async def progress_committed(
        self, user_id: Any, job_id: str, *, percent: int, stage: str, message: str | None
    ) -> None:
        self.progress_calls.append((percent, stage))

    async def is_cancel_requested(self, session: Any, job_id: str) -> bool:
        return False

    async def finish(
        self,
        session: Any,
        job_id: str,
        *,
        status: JobStatus,
        result: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        self.finished = (status, result)


async def test_build_trade_context_job_result_keys_and_progress(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2025, 12, 31),
        code="CASH",
        category="other",
        side="buy",
        amount_units=0,
        cash_balance_units=cents("100000.00"),
        line_no=1,
    )
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 3, 2),
        code="300001",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("10.00"),
        amount_units=-cents("1000.00"),
        line_no=2,
        dedupe_key="dk-job",
    )
    market = _market()
    await _build(app_db, user_id, market)

    queue = _FakeQueue()
    job = {"id": "job_context_1", "user_id": str(user_id), "params": {"scope": "auto"}}
    async with app_db.tenant_tx(user_id) as session:
        result = await build_trade_context_job(queue, session, job, CLOCK, cast(Any, market))
    assert queue.finished is not None
    status, payload = queue.finished
    assert status is JobStatus.SUCCEEDED
    assert payload is not None
    assert set(payload) == {
        "computed",
        "kept",
        "orphaned",
        "rows_total",
        "status",
        "data_as_of",
        "sector_as_of",
    }
    assert payload["computed"] == 1
    assert result["job_id"] == "job_context_1"
    percents = [percent for percent, _ in queue.progress_calls]
    assert percents == sorted(percents)
    assert [stage for _, stage in queue.progress_calls] == [
        "recomputing",
        "writing",
        "finalizing",
    ]
