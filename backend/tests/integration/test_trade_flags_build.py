"""账单级旗标按月构建集成测试：持仓推演 + 幂等 + 命中/边界状态。"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from stock_contracts.clock import FrozenClock
from stock_ledger.repositories.trades import TradeRepository
from stock_platform.ports import Bar, MarketCapabilities, Quote
from stock_review.metrics.context import parse_period_label
from stock_review.models import TradeFlag
from stock_review.trade_flags import build_trade_flags_for_user, load_trade_flags

pytestmark = [pytest.mark.integration]

CLOCK = FrozenClock("2026-10-06T12:00:00+08:00")
SYMBOL = "600000"
BENCH = "hs300_tr"
CALENDAR = tuple(date(2026, 8, 20) + timedelta(days=i) for i in range(48))

INSERT_TRADE_SQL = """
insert into ledger.trade (
    id, user_id, trade_date, security_code, security_name, summary, side,
    quantity_units, price_units, amount_units, commission_units, stamp_tax_units,
    other_fee_units, cash_balance_units, cash_balance_available, category,
    dedupe_key, occurrence_idx, source, version, line_no
) values (
    :id, :user_id, :trade_date, :security_code, '测试股', '', :side,
    :quantity_units, :price_units, :amount_units, 0, 0,
    0, null, false, :category,
    :dedupe_key, 0, 'import', 1, :line_no
)
"""


class FakeMarket:
    """回放行情桩：固定收盘价，覆盖全窗口。"""

    capabilities = MarketCapabilities(mode="replay", symbols=(SYMBOL, BENCH))

    def __init__(self, close_units: int) -> None:
        self._close = close_units

    @property
    def as_of(self) -> date:
        return CALENDAR[-1]

    @property
    def provenance(self) -> str:
        return "test"

    async def get_daily_bars(self, symbols: Sequence[str], start: date, end: date) -> Sequence[Bar]:
        return [
            Bar(symbol=symbol, trade_date=day, close_units=self._close, return_units=0)
            for symbol in symbols
            for day in CALENDAR
            if start <= day <= end
        ]

    async def get_latest_quotes(self, symbols: Sequence[str]) -> Sequence[Quote]:
        return ()

    async def get_benchmark_bars(
        self, bar_symbols: Sequence[str], start: date, end: date
    ) -> Sequence[Bar]:
        return await self.get_daily_bars(bar_symbols, start, end)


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
    side: str,
    quantity_units: int,
    amount_units: int,
    line_no: int,
    category: str = "trade",
) -> str:
    trade_id = f"trd_{uuid.uuid4().hex[:12]}"
    async with engine.begin() as conn:
        await conn.execute(
            text(INSERT_TRADE_SQL),
            {
                "id": trade_id,
                "user_id": user_id,
                "trade_date": trade_date,
                "security_code": SYMBOL,
                "side": side,
                "quantity_units": quantity_units,
                "price_units": 10_000_000,
                "amount_units": amount_units,
                "category": category,
                "dedupe_key": f"{trade_id}:1",
                "line_no": line_no,
            },
        )
    return trade_id


async def _build(session: AsyncSession, user_id: uuid.UUID, dry_run: bool = False):
    period = parse_period_label("2026-09", today=CLOCK.today())
    return await build_trade_flags_for_user(
        session,
        user_id,
        period=period,
        market_data=FakeMarket(close_units=10_000_000),
        clock=CLOCK,
        dry_run=dry_run,
    )


@pytest.mark.asyncio
async def test_build_is_idempotent_and_hits_expected_flags(owner_engine: AsyncEngine) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 9, 10),
        side="buy",
        quantity_units=1000,
        amount_units=100,
        line_no=1,
    )
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 9, 11),
        side="buy",
        quantity_units=1000,
        amount_units=100,
        line_no=2,
    )
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 9, 15),
        side="sell",
        quantity_units=2000,
        amount_units=220,
        line_no=3,
    )

    async with AsyncSession(owner_engine) as session:
        first = await _build(session, user_id)
        await session.commit()
    assert first.trades == 3
    assert first.rows == 8 + 8 + 12  # 买入 8 项（首次建仓 + 加仓三态 + 趋势四态）、卖出 12 项

    async with AsyncSession(owner_engine) as session:
        rows = list(await session.scalars(select(TradeFlag).where(TradeFlag.user_id == user_id)))
    assert len(rows) == first.rows
    hits = {(row.trade_date, row.flag_code) for row in rows if row.status == "hit"}
    assert (date(2026, 9, 10), "first_entry") in hits
    assert (date(2026, 9, 11), "addon_average") in hits
    assert (date(2026, 9, 15), "full_exit") in hits
    assert (date(2026, 9, 15), "full_exit_profit") in hits
    assert all(
        row.status == "not_applicable"
        for row in rows
        if row.trade_date == date(2026, 9, 10) and row.flag_code.startswith("addon_")
    )

    async with AsyncSession(owner_engine) as session:
        second = await _build(session, user_id)
        await session.commit()
    assert second.rows == first.rows
    async with AsyncSession(owner_engine) as session:
        again = list(await session.scalars(select(TradeFlag).where(TradeFlag.user_id == user_id)))
    assert len(again) == first.rows

    async with AsyncSession(owner_engine) as session:
        flagged = await load_trade_flags(
            session, user_id, [rows[0].trade_dedupe_key], flags_hash=rows[0].flags_hash
        )
    assert flagged


@pytest.mark.asyncio
async def test_trade_repository_aggregate_sums_full_range(owner_engine: AsyncEngine) -> None:
    """全区间汇总不受分页影响：笔数 + 买卖金额（buy 取绝对值、net 带符号）。"""
    user_id = await _insert_user(owner_engine)
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 9, 10),
        side="buy",
        quantity_units=1000,
        amount_units=-100,
        line_no=1,
    )
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 9, 11),
        side="buy",
        quantity_units=1000,
        amount_units=-120,
        line_no=2,
    )
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 9, 15),
        side="sell",
        quantity_units=2000,
        amount_units=220,
        line_no=3,
    )
    async with AsyncSession(owner_engine) as session:
        aggregate = await TradeRepository(session).aggregate(
            user_id, date_from=date(2026, 9, 1), date_to=date(2026, 9, 30)
        )
    assert aggregate.count == 3
    assert aggregate.buy_count == 2
    assert aggregate.sell_count == 1
    assert aggregate.buy_amount_units == 220
    assert aggregate.sell_amount_units == 220
    assert aggregate.net_amount_units == 0


@pytest.mark.asyncio
async def test_flag_hit_counts_respects_period_category_and_hash(
    owner_engine: AsyncEngine,
) -> None:
    """抄底计数：按区间 + category=buy（含 new_stock）+ 当前 flags_hash 统计 hit。"""
    from stock_review.trade_flags import load_flag_config, trade_flag_hit_counts

    user_id = await _insert_user(owner_engine)
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 9, 10),
        side="buy",
        quantity_units=1000,
        amount_units=100,
        line_no=1,
        category="buy",
    )
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 9, 11),
        side="buy",
        quantity_units=1000,
        amount_units=100,
        line_no=2,
        category="buy",
    )
    async with AsyncSession(owner_engine) as session:
        await _build(session, user_id)
        await session.commit()

    async with AsyncSession(owner_engine) as session:
        _config, flags_hash = await load_flag_config(session, user_id)
        counts, keys = await trade_flag_hit_counts(
            session,
            user_id,
            flags=("first_entry", "addon_average", "instant_bottom"),
            date_from=date(2026, 9, 1),
            date_to=date(2026, 9, 30),
            flags_hash=flags_hash,
            categories=("buy",),
        )
        # instant_bottom 两笔都命中；同一账单可命中多个旗标，分别计数。
        assert counts == {"first_entry": 1, "addon_average": 1, "instant_bottom": 2}
        assert len(keys) == 2

        sell_counts, sell_keys = await trade_flag_hit_counts(
            session,
            user_id,
            flags=("first_entry",),
            date_from=date(2026, 9, 1),
            date_to=date(2026, 9, 30),
            flags_hash=flags_hash,
            categories=("sell",),
        )
        assert sell_counts == {"first_entry": 0}
        assert sell_keys == set()

        out_of_range, out_keys = await trade_flag_hit_counts(
            session,
            user_id,
            flags=("first_entry",),
            date_from=date(2026, 8, 1),
            date_to=date(2026, 8, 31),
            flags_hash=flags_hash,
        )
        assert out_of_range == {"first_entry": 0}
        assert out_keys == set()


@pytest.mark.asyncio
async def test_build_records_flags_hash_and_filters_by_current_config(
    owner_engine: AsyncEngine,
) -> None:
    """默认构建落 `DEFAULT_FLAGS_HASH`；改阈值重建后旧指纹行被覆盖，旧 hash 读不到。"""
    from stock_contracts.preferences import DEFAULT_FLAGS_HASH
    from stock_core.preferences import flags_hash
    from stock_core.trade_flags import TradeFlagConfig
    from stock_review.trade_flags import has_stale_flags

    user_id = await _insert_user(owner_engine)
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 9, 10),
        side="buy",
        quantity_units=1000,
        amount_units=100,
        line_no=1,
    )
    async with AsyncSession(owner_engine) as session:
        await _build(session, user_id)
        await session.commit()

    async with AsyncSession(owner_engine) as session:
        rows = list(await session.scalars(select(TradeFlag).where(TradeFlag.user_id == user_id)))
        key = rows[0].trade_dedupe_key
    assert {row.flags_hash for row in rows} == {DEFAULT_FLAGS_HASH}

    async with AsyncSession(owner_engine) as session:
        assert await load_trade_flags(session, user_id, [key], flags_hash=DEFAULT_FLAGS_HASH)
        assert await load_trade_flags(session, user_id, [key], flags_hash="0" * 16) == {}
        assert not await has_stale_flags(session, user_id, [key], flags_hash=DEFAULT_FLAGS_HASH)
        assert await has_stale_flags(session, user_id, [key], flags_hash="0" * 16)

    custom = TradeFlagConfig(chase_margin_bps=200, window_trading_days=3)
    custom_hash = flags_hash(custom.as_columns())
    async with AsyncSession(owner_engine) as session:
        result = await build_trade_flags_for_user(
            session,
            user_id,
            period=parse_period_label("2026-09", today=CLOCK.today()),
            market_data=FakeMarket(close_units=10_000_000),
            clock=CLOCK,
            config=custom,
        )
        await session.commit()
    assert custom_hash != DEFAULT_FLAGS_HASH
    assert result.rows > 0

    async with AsyncSession(owner_engine) as session:
        rows = list(await session.scalars(select(TradeFlag).where(TradeFlag.user_id == user_id)))
        assert {row.flags_hash for row in rows} == {custom_hash}
        assert await load_trade_flags(session, user_id, [key], flags_hash=custom_hash)
        assert await load_trade_flags(session, user_id, [key], flags_hash=DEFAULT_FLAGS_HASH) == {}
        assert await has_stale_flags(session, user_id, [key], flags_hash=DEFAULT_FLAGS_HASH)


@pytest.mark.asyncio
async def test_dry_run_writes_nothing(owner_engine: AsyncEngine) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 9, 10),
        side="buy",
        quantity_units=1000,
        amount_units=100,
        line_no=1,
    )
    async with AsyncSession(owner_engine) as session:
        result = await _build(session, user_id, dry_run=True)
        await session.commit()
    assert result.dry_run is True
    assert result.rows > 0
    async with AsyncSession(owner_engine) as session:
        rows = list(await session.scalars(select(TradeFlag).where(TradeFlag.user_id == user_id)))
    assert rows == []
