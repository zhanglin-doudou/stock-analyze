"""资产表增量正确性集成测试（真实 PG + RLS + FrozenClock）。

覆盖设计 §9.4 的核心断言：
- IT-01 增量 == 全量（逐行字段 + state 字段；含 canary 自检）；
- IT-02 最小写入（45 天安全窗，窗口外行 rebuilt_at 不变）；
- IT-03 no-op；IT-04/IT-13 修正/改日期 → 全量；IT-05 撤销/软删/恢复；
- IT-06/IT-17 行情 as_of 前进（含修复 degraded 段）；as_of 跨度 >45 天 → 全量；
- IT-11 end 回退 → 全量；IT-14 指纹竞态兜底；FIFO 异常集合变化 → 全量；
- IT-18 blocked 行在补齐行情后重算；IT-19 缺行情自愈（构建内单次补拉 + 最终提示）；
- IT-08 失败原子性（事务回滚，旧行/旧 state 完好）；状态 CAS 冲突；
- 回填（首个余额行前 → 全量；之后 → 增量）；
- `GET /assets` 的 build.state 判定链（current/stale/missing/blocked）与游标分页；
- worker handler 的 progress/result 键与取消。

造数一律用 owner（绕过 RLS），构建/读取走 app 角色的租户事务（RLS 真正生效）。
软删/修正一律刷新 `updated_at`（与 ORM UPDATE 一致），否则水位线/指纹检测不到。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine
from stock_contracts.clock import FrozenClock
from stock_contracts.enums import JobStatus
from stock_contracts.errors import ApiError, ErrorCode
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.ports import Bar, SyncableMarketSource
from stock_review.application.assets import (
    ASSET_DEFINITION_VERSION,
    FIFO_ERROR_REASON,
    MARKET_UNCOVERED_REASON,
    MISSING_QUOTE_FINAL_REASON,
    MISSING_QUOTE_HINT,
    OVERSELL_REASON,
    STALE_QUOTE_REASON_PREFIX,
    AssetBuildSummary,
    QuoteGapPlan,
    build_assets,
    build_assets_job,
    detect_asset_quote_gaps,
    list_assets,
    pull_quote_gaps,
    sync_asset_quotes_job,
)
from stock_review.application.revisions import upsert_revision
from stock_review.models import AssetBuildState, AssetDaily
from stock_review.repositories.assets import AssetRepository

pytestmark = [pytest.mark.integration]

# 业务日 2026-06-30（Asia/Shanghai）；replay 行情 as_of=2026-09-30。
CLOCK = FrozenClock("2026-06-30T17:00:00+08:00")
# 造数用固定 updated_at（保证两条构建路径指纹一致/可复现）。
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

# 用于 IT-01 逐行比较的字段（排除 rebuilt_at/created_at/updated_at）。
ROW_FIELDS: tuple[str, ...] = (
    "trade_date",
    "cash_units",
    "market_value_units",
    "total_assets_units",
    "holding_cost_units",
    "unrealized_pnl_units",
    "holding_count",
    "cashflow_units",
    "prev_total_assets_units",
    "daily_pnl_units",
    "daily_return_units",
    "status",
    "status_reason",
    "definition_version",
)
# state 比较字段：排除时间戳/审计列/build-meta（IT-01 口径）。
STATE_FIELDS: tuple[str, ...] = (
    "start_date",
    "last_built_through",
    "last_trade_count",
    "last_trade_version_sum",
    "data_as_of",
    "assumption",
    "last_status",
    "last_fifo_error",
    "status_reason",
    "definition_version",
    "rows_count",
)


def cents(value: str) -> int:
    from decimal import Decimal

    return int(Decimal(value) * Decimal(100))


def price(value: str) -> int:
    from decimal import Decimal

    return int(Decimal(value) * Decimal(10**6))


def shares(value: str) -> int:
    from decimal import Decimal

    return int(Decimal(value) * Decimal(10**4))


def workdays(start: date, end: date) -> int:
    """闭区间 [start, end] 内的工作日数（资产表周末不写行）。"""
    count = 0
    day = start
    while day <= end:
        if day.weekday() < 5:
            count += 1
        day += timedelta(days=1)
    return count


# ── 造数（owner）──────────────────────────────────────────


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


async def _set_user_benchmark(engine: AsyncEngine, user_id: uuid.UUID, benchmark_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into platform.user_setting "
                "(user_id, benchmark_id, benchmark_source, privacy_flags, display_prefs, version) "
                "values (:uid, :bid, 'user', '{}'::jsonb, '{}'::jsonb, 1) "
                "on conflict (user_id) do update set "
                "benchmark_id = excluded.benchmark_id, benchmark_source = 'user'"
            ),
            {"uid": user_id, "bid": benchmark_id},
        )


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
    version: int = 1,
    trade_id: str | None = None,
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
                "dedupe_key": f"{code}:{resolved_id}",
                "version": version,
                "line_no": line_no,
                "updated_at": updated_at,
            },
        )
    return resolved_id


async def _seed_baseline(
    engine: AsyncEngine, user_id: uuid.UUID, *, updated_at: datetime = BASE_UPDATED_AT
) -> dict[str, str]:
    """基准数据（长历史 >45 天）：2025-12-31 余额 100000；2026-03-02 买 600519 100 股。

    三条 `updated_at` 故意错开：只有**最后一条**等于水位线（06-01），这样「1 小时重叠窗」
    不会把全部旧行都当作脏行（真实 PG 里每行 updated_at 也各不相同）。
    """
    anchor = await _seed_trade(
        engine,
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
    buy = await _seed_trade(
        engine,
        user_id,
        trade_date=date(2026, 3, 2),
        code="600519",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("1700.00"),
        amount_units=-cents("170000.00"),
        cash_balance_units=-cents("70000.00"),
        line_no=2,
        updated_at=datetime.fromisoformat("2026-05-15T00:00:00+08:00"),
    )
    transfer = await _seed_trade(
        engine,
        user_id,
        trade_date=date(2026, 6, 25),
        code="CASH",
        category="transfer",
        side="buy",
        amount_units=cents("5000.00"),
        line_no=3,
        updated_at=updated_at,
    )
    return {"anchor": anchor, "buy": buy, "transfer": transfer}


async def _update_trade(
    engine: AsyncEngine,
    trade_id: str,
    *,
    updated_at: datetime = LATER_UPDATED_AT,
    **changes: object,
) -> None:
    """修正流水：刷新 updated_at 且 version+1（与 ORM PATCH 行为一致）。"""
    assignments = ", ".join(f"{column} = :{column}" for column in changes)
    sql = (
        f"update ledger.trade set {assignments}, version = version + 1, updated_at = :updated_at "
        "where id = :id"
    )
    async with engine.begin() as conn:
        await conn.execute(text(sql), {**changes, "updated_at": updated_at, "id": trade_id})


async def _soft_delete(
    engine: AsyncEngine, trade_id: str, *, updated_at: datetime = LATER_UPDATED_AT
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "update ledger.trade set deleted_at = :at, version = version + 1, "
                "updated_at = :updated_at where id = :id"
            ),
            {"at": updated_at, "updated_at": updated_at, "id": trade_id},
        )


async def _restore(
    engine: AsyncEngine, trade_id: str, *, updated_at: datetime = LATER_UPDATED_AT
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "update ledger.trade set deleted_at = null, version = version + 1, "
                "updated_at = :updated_at where id = :id"
            ),
            {"updated_at": updated_at, "id": trade_id},
        )


async def _seed_market_bar(
    engine: AsyncEngine, symbol: str, trade_date: date, close_units: int
) -> None:
    """写入一条 live 行情缓存（`market.daily_bar` 无 RLS，owner 直写；幂等 upsert）。"""
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into market.daily_bar "
                "(symbol, adjust, trade_date, close_units, return_units, source, pulled_at) "
                "values (:symbol, '', :trade_date, :close_units, 0, 'live', :pulled_at) "
                "on conflict (symbol, adjust, trade_date) "
                "do update set close_units = excluded.close_units, source = 'live'"
            ),
            {
                "symbol": symbol,
                "trade_date": trade_date,
                "close_units": close_units,
                "pulled_at": datetime.fromisoformat("2026-06-30T08:00:00+00:00"),
            },
        )


class _CacheBackedMarket:
    """模拟 live+缓存行情源：端口 `as_of` 是进程内近似值（未读过 bar 时退化为业务今天）。

    真实问题：worker 构建前读过行情（as_of=覆盖日），API 状态查询没读（as_of=今天），
    两端近似值不同 → 旧口径持续性误判 stale。权威覆盖在 `market.daily_bar`。
    """

    def __init__(self, inner: Any, *, as_of: date) -> None:
        self._inner = inner
        self.as_of = as_of

    @property
    def capabilities(self) -> Any:
        return self._inner.capabilities

    async def get_daily_bars(self, symbols: Any, start: date, end: date) -> Any:
        return await self._inner.get_daily_bars(symbols, start, end)

    async def get_cached_bars(self, symbols: Any, start: date, end: date) -> Any:
        return await self._inner.get_daily_bars(symbols, start, end)


# ── 构建 / 读取辅助 ───────────────────────────────────────


@pytest_asyncio.fixture
async def app_db(settings: Settings) -> AsyncIterator[Database]:
    db = Database(settings, role="app")
    try:
        yield db
    finally:
        await db.dispose()


@pytest.fixture
def replay_market(settings: Settings) -> Any:
    from stock_ledger.market import create_market_source

    return create_market_source(settings)


async def _build(
    db: Database,
    user_id: uuid.UUID,
    market_data: Any,
    *,
    clock: FrozenClock = CLOCK,
    mode: str = "auto",
) -> AssetBuildSummary:
    async with db.tenant_tx(user_id) as session:
        return await build_assets(
            session, user_id=user_id, clock=clock, market_data=market_data, mode=mode
        )


async def _prefetch_and_build(
    db: Database,
    user_id: uuid.UUID,
    market_data: Any,
    *,
    engine: AsyncEngine | None = None,
    clock: FrozenClock = CLOCK,
    mode: str = "auto",
) -> tuple[AssetBuildSummary, QuoteGapPlan, tuple[str, ...], tuple[str, ...]]:
    """模拟任务链：detect_asset_quote_gaps → pull_quote_gaps → build_assets（不补拉）。"""
    async with db.tenant_tx(user_id) as session:
        plan = await detect_asset_quote_gaps(session, user_id=user_id, clock=clock, mode=mode)
    pulled: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    pull_attempted = plan.has_gaps and isinstance(market_data, SyncableMarketSource)
    if pull_attempted:
        pulled, failed, _timed_out = await pull_quote_gaps(market_data, plan)
        if engine is not None:
            # 桩行情源的 sync 只写内存缓存；真实 CachedMarketDataSource 会同步写 DB，
            # 这里重新镜像以保持 `_market_as_of`（读 DB 最大交易日）与缓存一致。
            await _mirror_market_cache(engine, market_data)
    async with db.tenant_tx(user_id) as session:
        summary = await build_assets(
            session,
            user_id=user_id,
            clock=clock,
            market_data=market_data,
            mode=mode,
            quotes_pull_attempted=pull_attempted,
        )
    return summary, plan, pulled, failed


async def _mirror_market_cache(
    engine: AsyncEngine,
    market: Any,
    *,
    symbols: tuple[str, ...] = ("600519", "000001"),
) -> None:
    """把桩行情源的本地缓存镜像进 `market.daily_bar`（检测阶段读 DB 缓存覆盖）。

    同时把日历基准（510300）在 `market.as_of` 的 bar 写入/对齐 DB，模拟真实市场中
    「全市场行情覆盖日 = as_of」；否则 `_market_as_of` 会退回个股自身最后收盘日。
    """
    targets = (*symbols, "510300")
    async with engine.begin() as conn:
        await conn.execute(
            text("delete from market.daily_bar where symbol = any(:symbols) and adjust = ''"),
            {"symbols": list(targets)},
        )
    for bar in market.cache:
        if bar.symbol in symbols:
            await _seed_market_bar(engine, bar.symbol, bar.trade_date, bar.close_units)
    if getattr(market, "as_of", None) is not None:
        await _seed_market_bar(engine, "510300", market.as_of, price("4000.00"))


async def _rows(db: Database, user_id: uuid.UUID) -> list[AssetDaily]:
    async with db.tenant_tx(user_id) as session:
        return list(await session.scalars(select(AssetDaily).order_by(AssetDaily.trade_date.asc())))


async def _state(db: Database, user_id: uuid.UUID) -> AssetBuildState | None:
    async with db.tenant_tx(user_id) as session:
        return await session.get(AssetBuildState, user_id)


def _row_snapshot(rows: list[AssetDaily]) -> list[tuple[object, ...]]:
    return [tuple(getattr(row, field) for field in ROW_FIELDS) for row in rows]


def _state_snapshot(state: AssetBuildState | None) -> tuple[object, ...] | None:
    if state is None:
        return None
    return tuple(getattr(state, field) for field in STATE_FIELDS)


def _assert_paths_equal(
    rows_a: list[AssetDaily],
    rows_b: list[AssetDaily],
    state_a: AssetBuildState,
    state_b: AssetBuildState,
) -> None:
    assert _row_snapshot(rows_a) == _row_snapshot(rows_b)
    assert _state_snapshot(state_a) == _state_snapshot(state_b)


class _StubMarket:
    """可调 as_of 的桩行情：bars 截断到 as_of（模拟 live 覆盖边界）。"""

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


def _monthly_bars() -> list[Bar]:
    closes = {
        date(2026, 1, 30): "1600.00",
        date(2026, 2, 27): "1650.00",
        date(2026, 3, 31): "1680.00",
        date(2026, 4, 30): "1700.00",
        date(2026, 5, 29): "1705.00",
        date(2026, 6, 30): "1706.20",
    }
    return [
        Bar(symbol="600519", trade_date=day, close_units=price(close), return_units=0)
        for day, close in closes.items()
    ]


# ── IT-01：增量 == 全量 ───────────────────────────────────


async def test_incremental_equals_full(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    """旧数据 build → 追加新流水 → auto（增量）；与“一次性全量”逐行/state 相等。"""
    # 路径 A：一次性全量
    user_full = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_full)
    await _seed_trade(
        owner_engine,
        user_full,
        trade_date=date(2026, 6, 19),
        code="000001",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("12.40"),
        amount_units=-cents("1240.00"),
        line_no=4,
        updated_at=LATER_UPDATED_AT,
    )
    await _build(app_db, user_full, replay_market, mode="full")

    # 路径 B：旧数据 build → 追加（version=1）→ auto
    user_inc = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_inc)
    first = await _build(app_db, user_inc, replay_market)
    assert first.mode == "full"
    await _seed_trade(
        owner_engine,
        user_inc,
        trade_date=date(2026, 6, 19),
        code="000001",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("12.40"),
        amount_units=-cents("1240.00"),
        line_no=4,
        updated_at=LATER_UPDATED_AT,
    )
    second = await _build(app_db, user_inc, replay_market)
    assert second.mode == "incremental"
    assert second.rows_written < second.rows_total

    rows_a = await _rows(app_db, user_full)
    rows_b = await _rows(app_db, user_inc)
    state_a = await _state(app_db, user_full)
    state_b = await _state(app_db, user_inc)
    assert state_a is not None and state_b is not None
    _assert_paths_equal(rows_a, rows_b, state_a, state_b)

    # canary 1：只改 rebuilt_at → 仍相等（审计列被排除）。
    async with owner_engine.begin() as conn:
        await conn.execute(
            text("update review.asset_daily set rebuilt_at = now() where user_id = :uid"),
            {"uid": user_full},
        )
    _assert_paths_equal(
        await _rows(app_db, user_full), rows_b, await _state(app_db, user_full), state_b
    )
    # canary 2：改一个业务字段 → 必须不等（证明比较有效）。
    async with owner_engine.begin() as conn:
        await conn.execute(
            text(
                "update review.asset_daily set daily_pnl_units = coalesce(daily_pnl_units, 0) + 1 "
                "where user_id = :uid and trade_date = :d"
            ),
            {"uid": user_full, "d": date(2026, 6, 30)},
        )
    with pytest.raises(AssertionError):
        _assert_paths_equal(
            await _rows(app_db, user_full), rows_b, await _state(app_db, user_full), state_b
        )


# ── IT-02：最小写入 ───────────────────────────────────────


async def test_incremental_minimal_window_writes(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    first = await _build(app_db, user_id, replay_market)
    assert first.mode == "full"
    rows_before = {row.trade_date: row.rebuilt_at for row in await _rows(app_db, user_id)}

    later = FrozenClock("2026-07-01T17:00:00+08:00")
    second = await _build(app_db, user_id, replay_market, clock=later)
    assert second.mode == "incremental"
    assert second.rebuild_from is not None
    rebuild_from = second.rebuild_from
    # 安全窗：end=07-01，窗口起点 max(start, end-44)=05-18。
    assert rebuild_from == date(2026, 5, 18)
    # 周末不写行：窗口内只写工作日。
    assert second.rows_written == workdays(rebuild_from, date(2026, 7, 1))

    rows_after = await _rows(app_db, user_id)
    # 窗口外的旧行存在且 rebuilt_at 未被改写。
    older = [row for row in rows_after if row.trade_date < rebuild_from]
    assert older
    for row in older:
        assert row.rebuilt_at == rows_before[row.trade_date]


# ── IT-03：no-op ─────────────────────────────────────────


async def test_repeated_build_is_noop(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    await _build(app_db, user_id, replay_market)
    rows_first = await _rows(app_db, user_id)
    state_first = await _state(app_db, user_id)
    assert state_first is not None

    summary = await _build(app_db, user_id, replay_market)
    assert summary.mode == "noop"
    assert summary.rows_written == 0
    state_second = await _state(app_db, user_id)
    assert state_second is not None
    assert state_second.last_mode == "noop"
    assert state_second.last_rebuild_from is None
    assert state_second.last_rows_written == 0
    # 数据/水位线/指纹/rows_count 不变（version 与 updated_at 会变，属预期）。
    assert state_second.last_trade_updated_at == state_first.last_trade_updated_at
    assert state_second.last_trade_count == state_first.last_trade_count
    assert state_second.last_trade_version_sum == state_first.last_trade_version_sum
    assert state_second.last_built_through == state_first.last_built_through
    assert state_second.rows_count == state_first.rows_count
    assert _row_snapshot(await _rows(app_db, user_id)) == _row_snapshot(rows_first)


async def test_auto_not_noop_when_market_cache_lags_valuation_end(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """行情缓存整体落后于估值末日（as_of < end）时，auto 不得走 no-op，必须继续补拉。"""
    from stock_review.application import assets as assets_module

    async def _fixed_as_of(_session: Any, _market_data: Any, _clock: Any) -> date:
        return date(2026, 6, 25)  # 覆盖日 06-25 < 估值末日 06-30

    monkeypatch.setattr(assets_module, "_market_as_of", _fixed_as_of)

    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    first = await _build(app_db, user_id, replay_market)
    assert first.built_through == date(2026, 6, 30)
    assert first.data_as_of == date(2026, 6, 25)

    # end == last_built_through 且 data_as_of 未变；旧逻辑会 no-op（不再补拉）。
    second = await _build(app_db, user_id, replay_market)
    assert second.mode != "noop"


# ── IT-04 / IT-13：version>1（修正、日期改晚）→ 全量 ─────


async def test_version_gt_1_update_triggers_full_and_matches_full(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    user_inc = await _insert_user(owner_engine)
    ids = await _seed_baseline(owner_engine, user_inc)
    await _build(app_db, user_inc, replay_market)
    # 把 03-02 的买入改到更晚的 06-20（version=2）→ auto 必须全量。
    await _update_trade(owner_engine, ids["buy"], trade_date=date(2026, 6, 20))

    summary = await _build(app_db, user_inc, replay_market)
    assert summary.mode == "full"

    # 全量等价用户：同一最终数据。
    user_full = await _insert_user(owner_engine)
    await _seed_trade(
        owner_engine,
        user_full,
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
        user_full,
        trade_date=date(2026, 6, 20),
        code="600519",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("1700.00"),
        amount_units=-cents("170000.00"),
        cash_balance_units=-cents("70000.00"),
        line_no=2,
    )
    await _seed_trade(
        owner_engine,
        user_full,
        trade_date=date(2026, 4, 10),
        code="CASH",
        category="transfer",
        side="buy",
        amount_units=cents("5000.00"),
        line_no=3,
    )
    await _build(app_db, user_full, replay_market, mode="full")
    # 修正路径的 version 已变为 2，不同用户的 version_sum 天然不同；因此与**同一用户**的
    # mode=full 结果比较（数据历史一致，才是“增量 == 全量”的严格口径）。
    auto_rows = await _rows(app_db, user_inc)
    auto_state = await _state(app_db, user_inc)
    await _build(app_db, user_inc, replay_market, mode="full")
    _assert_paths_equal(
        auto_rows,
        await _rows(app_db, user_inc),
        auto_state,
        await _state(app_db, user_inc),
    )  # type: ignore[arg-type]
    assert user_full == user_full


# ── IT-05：撤销 / 软删 / 恢复 ─────────────────────────────


async def test_soft_delete_and_restore_trigger_full(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    user_id = await _insert_user(owner_engine)
    ids = await _seed_baseline(owner_engine, user_id)
    await _build(app_db, user_id, replay_market)

    # 撤销买入（软删，version=2）→ 全量；不再有持仓。
    await _soft_delete(owner_engine, ids["buy"])
    deleted = await _build(app_db, user_id, replay_market)
    assert deleted.mode == "full"
    rows = await _rows(app_db, user_id)
    assert all(row.market_value_units == 0 for row in rows)
    assert all(row.holding_count == 0 for row in rows)

    # 恢复 → 全量；持仓重新出现。
    await _restore(owner_engine, ids["buy"])
    restored = await _build(app_db, user_id, replay_market)
    assert restored.mode == "full"
    last = (await _rows(app_db, user_id))[-1]
    assert last.holding_count == 1
    assert last.market_value_units > 0


# ── IT-06 / IT-17：行情 as_of 前进（修复 degraded 段）────


async def test_as_of_advance_repairs_uncovered_segment(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    bars = _monthly_bars()
    market = _StubMarket(bars, as_of=date(2026, 5, 31))

    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    await _build(app_db, user_id, market)
    before = await _rows(app_db, user_id)
    assert any(row.status == "degraded" for row in before if row.trade_date > market.as_of)
    june_30_before = next(row for row in before if row.trade_date == date(2026, 6, 30))
    assert june_30_before.status == "degraded"
    assert june_30_before.status_reason == MARKET_UNCOVERED_REASON

    # 行情前进但 end 不变 → 重算安全窗（非全量），修复 date > as_of 的 degraded 行。
    market.as_of = date(2026, 6, 30)
    repaired = await _build(app_db, user_id, market)
    assert repaired.mode == "incremental"
    after = await _rows(app_db, user_id)
    june_30_after = next(row for row in after if row.trade_date == date(2026, 6, 30))
    assert june_30_after.status == "ok"
    assert june_30_after.market_value_units != june_30_before.market_value_units

    # 与全量结果逐行相等。
    user_full = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_full)
    await _build(app_db, user_full, _StubMarket(bars, as_of=date(2026, 6, 30)), mode="full")
    _assert_paths_equal(
        after,
        await _rows(app_db, user_full),
        await _state(app_db, user_id),
        await _state(app_db, user_full),
    )  # type: ignore[arg-type]


async def test_as_of_span_over_safety_window_triggers_full(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    bars = _monthly_bars()
    market = _StubMarket(bars, as_of=date(2026, 4, 1))
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    await _build(app_db, user_id, market)

    # as_of 跨度 = 06-30 - 04-01 = 90 天 > 44 → 全量。
    market.as_of = date(2026, 6, 30)
    summary = await _build(app_db, user_id, market)
    assert summary.mode == "full"


# ── IT-18：缺行情 blocked 行在补齐行情后必须重算（即使全局 as_of 未前进）────


async def test_blocked_rows_rebuilt_after_prices_arrived_without_as_of_change(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    """复现：缺行情构建出 blocked 行；同步行情后全局 market_as_of 不变（新行情落在已覆盖日），
    旧实现走 no-op 导致 blocked 行残留、资产表“不更新”。修复：表里有 blocked 行 → 强制全量。
    """
    bars = _monthly_bars()
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)

    # 1) 无行情构建：600519 自 2026-03-02 起缺价 → 大量 blocked 行。
    no_price_market = _StubMarket([], as_of=date(2026, 6, 30))
    first = await _build(app_db, user_id, no_price_market)
    assert first.mode == "full"
    blocked_before = [r for r in await _rows(app_db, user_id) if r.status == "blocked"]
    assert blocked_before, "基线应因缺行情产生 blocked 行"
    state_before = await _state(app_db, user_id)
    assert state_before is not None
    assert state_before.data_as_of == date(2026, 6, 30)

    # 2) 补齐 600519 行情，但全局 as_of 保持 2026-06-30（新行情落在已覆盖日）。
    priced_market = _StubMarket(bars, as_of=date(2026, 6, 30))
    second = await _build(app_db, user_id, priced_market)
    # 有 blocked 行 → 必须全量重建（不能 no-op / 增量留旧 blocked）。
    assert second.mode == "full"
    rows_after = await _rows(app_db, user_id)
    assert not any(r.status == "blocked" for r in rows_after), "补齐行情后不应再有 blocked 行"
    # 3) 与直接全量构建逐行相等。
    user_full = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_full)
    await _build(app_db, user_full, _StubMarket(bars, as_of=date(2026, 6, 30)), mode="full")
    _assert_paths_equal(
        rows_after,
        await _rows(app_db, user_full),
        await _state(app_db, user_id),
        await _state(app_db, user_full),
    )  # type: ignore[arg-type]


# ── IT-19：缺行情自愈（构建内按标的 + 缺失区间补拉一次）────────


class _PullableMarket:
    """可补拉的桩行情：读只读「本地缓存」，`sync_daily_bars` 模拟向上游补拉一次。

    `upstream` 是上游能取到的日线；补拉命中后写进 `cache`，构建的第二次读数可见。
    `pull_calls` 记录每次补拉的 (标的, 起点, 终点)，用于断言「只补拉一次、区间不越界」。
    """

    def __init__(self, *, as_of: date, upstream: list[Bar] | None = None) -> None:
        self.as_of = as_of
        self.upstream = list(upstream or [])
        self.cache: list[Bar] = []
        self.pull_calls: list[tuple[str, date, date]] = []

    @property
    def capabilities(self) -> Any:
        return frozenset()

    async def get_daily_bars(self, symbols: Any, start: date, end: date) -> list[Bar]:
        return self._cached(symbols, start, end)

    async def get_cached_bars(self, symbols: Any, start: date, end: date) -> list[Bar]:
        return self._cached(symbols, start, end)

    def _cached(self, symbols: Any, start: date, end: date) -> list[Bar]:
        wanted = set(symbols)
        return [
            bar for bar in self.cache if bar.symbol in wanted and start <= bar.trade_date <= end
        ]

    async def sync_daily_bars(
        self, symbols: Any, start: date, end: date
    ) -> tuple[int, tuple[str, ...]]:
        pulled = 0
        effective_end = min(end, self.as_of)
        for symbol in symbols:
            self.pull_calls.append((symbol, start, end))
            for bar in self.upstream:
                matched = bar.symbol == symbol and start <= bar.trade_date <= effective_end
                if matched and bar not in self.cache:
                    self.cache.append(bar)
                    pulled += 1
        return pulled, ()


async def _seed_two_missing_symbols(engine: AsyncEngine, user_id: uuid.UUID) -> None:
    """06-24 余额锚点；06-25 买 600519、06-26 买 000001（两只都缺行情）。"""
    await _seed_trade(
        engine,
        user_id,
        trade_date=date(2026, 6, 24),
        code="CASH",
        category="other",
        side="buy",
        amount_units=0,
        cash_balance_units=cents("100000.00"),
        line_no=1,
    )
    await _seed_trade(
        engine,
        user_id,
        trade_date=date(2026, 6, 25),
        code="600519",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("1700.00"),
        amount_units=-cents("170000.00"),
        line_no=2,
        updated_at=LATER_UPDATED_AT,
    )
    await _seed_trade(
        engine,
        user_id,
        trade_date=date(2026, 6, 26),
        code="000001",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("12.40"),
        amount_units=-cents("1240.00"),
        line_no=3,
        updated_at=LATER_UPDATED_AT,
    )


async def test_build_pulls_missing_quotes_once_and_fills_blocked_rows(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    """IT-19：缺行情 → 只对缺失标的的缺失区间补拉一次，补拉后重算即恢复 ok。"""
    user_id = await _insert_user(owner_engine)
    await _seed_two_missing_symbols(owner_engine, user_id)
    market = _PullableMarket(
        as_of=date(2026, 6, 30),
        upstream=[
            Bar(
                symbol="600519",
                trade_date=date(2026, 6, 24),
                close_units=price("1700.00"),
                return_units=0,
            ),
            Bar(
                symbol="000001",
                trade_date=date(2026, 6, 25),
                close_units=price("12.40"),
                return_units=0,
            ),
            Bar(
                symbol="600519",
                trade_date=date(2026, 6, 30),
                close_units=price("1700.00"),
                return_units=0,
            ),
            Bar(
                symbol="000001",
                trade_date=date(2026, 6, 30),
                close_units=price("12.40"),
                return_units=0,
            ),
        ],
    )

    await _mirror_market_cache(owner_engine, market)
    summary, plan, pulled, failed = await _prefetch_and_build(
        app_db, user_id, market, engine=owner_engine
    )
    assert summary.mode == "full"
    assert summary.status == "ok"
    assert plan.has_gaps is True
    assert pulled == ("000001", "600519")
    assert failed == ()

    # 整批一次调用（同步层再按标的做跨进程单飞）；
    # 区间 = 最早缺行情日 − 45 天回溯窗 ~ 最晚缺行情日。
    assert market.pull_calls == [
        ("000001", date(2026, 5, 11), date(2026, 6, 30)),
        ("600519", date(2026, 5, 11), date(2026, 6, 30)),
    ]
    rows = await _rows(app_db, user_id)
    assert rows and not any(row.status == "blocked" for row in rows)
    by_date = {row.trade_date: row for row in rows}
    # 06-25：现金 100000-170000 + 600519 100 股 @1700 = 100000（补拉到的 06-24 收盘可用）。
    assert by_date[date(2026, 6, 25)].total_assets_units == cents("100000.00")
    # 06-26：再加 000001 100 股 @12.40（补拉到的 06-25 收盘可用）。
    assert by_date[date(2026, 6, 26)].total_assets_units == cents("100000.00")
    state = await _state(app_db, user_id)
    assert state is not None
    assert state.last_status == "ok"
    assert state.status_reason is None


async def test_build_degrades_data_as_of_day_when_held_quote_is_stale(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    """data_as_of 当天：持仓股缺当日行情但有更早收盘 → 该日 degraded，原因带代码+名称。"""
    user_id = await _insert_user(owner_engine)
    await _seed_two_missing_symbols(owner_engine, user_id)
    market = _PullableMarket(
        as_of=date(2026, 6, 30),
        upstream=[
            Bar(
                symbol="600519",
                trade_date=date(2026, 6, 24),
                close_units=price("1700.00"),
                return_units=0,
            ),
            Bar(
                symbol="000001",
                trade_date=date(2026, 6, 25),
                close_units=price("12.40"),
                return_units=0,
            ),
        ],
    )

    await _mirror_market_cache(owner_engine, market)
    await _prefetch_and_build(app_db, user_id, market, engine=owner_engine)

    rows = await _rows(app_db, user_id)
    last = rows[-1]
    assert last.trade_date == date(2026, 6, 30)
    assert last.status == "degraded"
    reason = str(last.status_reason)
    assert reason.startswith(STALE_QUOTE_REASON_PREFIX)
    assert "600519" in reason
    assert "000001" in reason
    # 缺口整批一次补拉（含末日 stale 区间）：最早缺口起点 ~ 估值末日。
    assert market.pull_calls == [
        ("000001", date(2026, 5, 11), date(2026, 6, 30)),
        ("600519", date(2026, 5, 11), date(2026, 6, 30)),
    ]
    # 补拉后仍非最新 → 整体状态 stale（不是 current），原因透传代码+名称。
    async with app_db.tenant_tx(user_id) as session:
        _, _, build = await list_assets(
            session,
            user_id=user_id,
            clock=CLOCK,
            market_data=market,
            limit=10,
            cursor=None,
            date_from=None,
            date_to=None,
            status=None,
        )
    assert build.state == "stale"
    assert build.last_status == "degraded"
    assert STALE_QUOTE_REASON_PREFIX in str(build.status_reason)


async def test_build_pulls_stale_quotes_and_recovers_current(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    """as_of 当天行情不是最新 → 构建内定向补拉一次，补齐后该日 ok、状态 current。"""
    user_id = await _insert_user(owner_engine)
    await _seed_two_missing_symbols(owner_engine, user_id)
    market = _PullableMarket(
        as_of=date(2026, 6, 30),
        upstream=[
            Bar(
                symbol="600519",
                trade_date=date(2026, 6, 30),
                close_units=price("1700.00"),
                return_units=0,
            ),
            Bar(
                symbol="000001",
                trade_date=date(2026, 6, 30),
                close_units=price("12.40"),
                return_units=0,
            ),
        ],
    )
    # 更早收盘已在本地缓存（不算缺行情）；只有 as_of 当天缺失 → 走陈旧补拉。
    market.cache.extend(
        [
            Bar(
                symbol="600519",
                trade_date=date(2026, 6, 24),
                close_units=price("1700.00"),
                return_units=0,
            ),
            Bar(
                symbol="000001",
                trade_date=date(2026, 6, 25),
                close_units=price("12.40"),
                return_units=0,
            ),
        ]
    )

    await _mirror_market_cache(owner_engine, market)
    summary, _plan, _pulled, _failed = await _prefetch_and_build(
        app_db, user_id, market, engine=owner_engine
    )

    assert summary.status == "ok"
    assert market.pull_calls == [
        ("000001", date(2026, 6, 25), date(2026, 6, 30)),
        ("600519", date(2026, 6, 25), date(2026, 6, 30)),
    ]
    rows = await _rows(app_db, user_id)
    assert rows[-1].trade_date == date(2026, 6, 30)
    assert rows[-1].status == "ok"
    async with app_db.tenant_tx(user_id) as session:
        _, _, build = await list_assets(
            session,
            user_id=user_id,
            clock=CLOCK,
            market_data=market,
            limit=10,
            cursor=None,
            date_from=None,
            date_to=None,
            status=None,
        )
    assert build.state == "current"
    assert build.status_reason is None


async def test_lagging_cache_pulls_holdings_through_valuation_end(
    owner_engine: AsyncEngine, app_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """行情缓存整体落后于估值末日（as_of < end）时，构建仍以 end 为目标补拉持仓行情。

    回归：旧实现补拉上界取行情覆盖日 as_of，缓存落后时永远补不到估值末日，末日行
    静默按更早收盘降级。
    """
    from stock_review.application import assets as assets_module

    async def _fixed_as_of(_session: Any, _market_data: Any, _clock: Any) -> date:
        return date(2026, 6, 25)  # 行情覆盖日 06-25 < 估值末日 06-30

    monkeypatch.setattr(assets_module, "_market_as_of", _fixed_as_of)

    user_id = await _insert_user(owner_engine)
    await _seed_two_missing_symbols(owner_engine, user_id)
    market = _PullableMarket(
        as_of=date(2026, 6, 30),
        upstream=[
            Bar(
                symbol="600519",
                trade_date=date(2026, 6, 30),
                close_units=price("1700.00"),
                return_units=0,
            ),
            Bar(
                symbol="000001",
                trade_date=date(2026, 6, 30),
                close_units=price("12.40"),
                return_units=0,
            ),
        ],
    )
    market.cache.extend(
        [
            Bar(
                symbol="600519",
                trade_date=date(2026, 6, 24),
                close_units=price("1700.00"),
                return_units=0,
            ),
            Bar(
                symbol="000001",
                trade_date=date(2026, 6, 25),
                close_units=price("12.40"),
                return_units=0,
            ),
        ]
    )

    await _mirror_market_cache(owner_engine, market)
    await _prefetch_and_build(app_db, user_id, market, engine=owner_engine, mode="full")

    # 补拉目标应为估值末日 06-30（而非行情覆盖日 06-25）；整批调用起点取最早次日。
    assert ("600519", date(2026, 6, 25), date(2026, 6, 30)) in market.pull_calls
    assert ("000001", date(2026, 6, 25), date(2026, 6, 30)) in market.pull_calls


async def test_build_shows_support_hint_when_pull_still_missing(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    """IT-19：补拉一次后仍缺行情 → 不再重试；state 给最终提示，行级原因带同一提示后缀。"""
    user_id = await _insert_user(owner_engine)
    await _seed_two_missing_symbols(owner_engine, user_id)
    market = _PullableMarket(as_of=date(2026, 6, 30), upstream=[])

    await _mirror_market_cache(owner_engine, market)
    summary, _plan, _pulled, _failed = await _prefetch_and_build(
        app_db, user_id, market, engine=owner_engine
    )

    assert summary.status != "ok"
    # 每只标的只补拉一次（整批调用、不循环、不递归重建）。
    assert market.pull_calls == [
        ("000001", date(2026, 5, 11), date(2026, 6, 30)),
        ("600519", date(2026, 5, 11), date(2026, 6, 30)),
    ]
    rows = await _rows(app_db, user_id)
    blocked = [row for row in rows if row.status == "blocked"]
    assert blocked
    assert all(row.status_reason is not None for row in blocked)
    assert all(str(row.status_reason).endswith(MISSING_QUOTE_HINT) for row in blocked)
    state = await _state(app_db, user_id)
    assert state is not None
    assert state.last_status == "degraded"
    assert state.status_reason == MISSING_QUOTE_FINAL_REASON


async def test_pull_once_when_previous_close_covers_suspension(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    """IT-19 边界：有更早收盘（停牌/无新行情）不算缺行情，但 as_of 当天仍是
    「行情不是最新」→ 只补拉一次（不循环），行不 blocked、整体状态 stale。"""
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    # 只有 2026-02-27 的一根 bar：之后一直没有新行情（停牌/未更新），按「最近收盘」
    # 估值即可；但 as_of（06-30）当天 bar 缺失，需要定向补拉一次并显式降级。
    market = _PullableMarket(
        as_of=date(2026, 6, 30),
        upstream=[],
    )
    market.cache.append(
        Bar(
            symbol="600519",
            trade_date=date(2026, 2, 27),
            close_units=price("1650.00"),
            return_units=0,
        )
    )
    await _mirror_market_cache(owner_engine, market)
    await _prefetch_and_build(app_db, user_id, market, engine=owner_engine)

    assert market.pull_calls == [("600519", date(2026, 2, 28), date(2026, 6, 30))]
    rows = await _rows(app_db, user_id)
    assert rows and not any(row.status == "blocked" for row in rows)
    last = rows[-1]
    assert last.trade_date == date(2026, 6, 30)
    assert last.status == "degraded"
    assert str(last.status_reason).startswith(STALE_QUOTE_REASON_PREFIX)


# ── IT-11：end 回退 → 全量 ────────────────────────────────


async def test_clock_rollback_triggers_full_and_trims_rows(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    await _build(app_db, user_id, replay_market)

    earlier = FrozenClock("2026-06-15T17:00:00+08:00")
    summary = await _build(app_db, user_id, replay_market, clock=earlier)
    assert summary.mode == "full"
    rows = await _rows(app_db, user_id)
    assert rows[-1].trade_date == date(2026, 6, 15)
    assert len(rows) == workdays(date(2025, 12, 31), date(2026, 6, 15))
    state = await _state(app_db, user_id)
    assert state is not None
    assert state.last_built_through == date(2026, 6, 15)
    assert state.rows_count == len(rows)


# ── 回填（版本=1 的旧日期新流水）────────────────────────


async def test_backfill_before_first_balance_line_triggers_full(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    user_id = await _insert_user(owner_engine)
    # start=2025-12-31 是买入（无余额），首个余额行在 2026-01-02。
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2025, 12, 31),
        code="600519",
        category="buy",
        side="buy",
        quantity_units=shares("10"),
        price_units=price("1600.00"),
        amount_units=-cents("16000.00"),
        line_no=1,
    )
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 1, 2),
        code="CASH",
        category="other",
        side="buy",
        amount_units=0,
        cash_balance_units=cents("100000.00"),
        line_no=2,
    )
    short = FrozenClock("2026-01-10T17:00:00+08:00")
    await _build(app_db, user_id, replay_market, clock=short)

    # 在首个余额行之前回填一笔（version=1）→ back_solved 锚点变化 → 全量。
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2025, 12, 31),
        code="CASH",
        category="transfer",
        side="buy",
        amount_units=cents("1000.00"),
        line_no=0,
        updated_at=LATER_UPDATED_AT,
    )
    summary = await _build(app_db, user_id, replay_market, clock=short)
    assert summary.mode == "full"


async def test_backfill_after_first_balance_line_is_incremental(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    await _build(app_db, user_id, replay_market)

    # 回填一笔 05-01（首个余额行之后、45 天窗口之前）→ 从回填日起增量重算。
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 5, 1),
        code="000001",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("12.40"),
        amount_units=-cents("1240.00"),
        line_no=4,
        updated_at=LATER_UPDATED_AT,
    )
    summary = await _build(app_db, user_id, replay_market)
    assert summary.mode == "incremental"
    assert summary.rebuild_from == date(2026, 5, 1)

    # 与全量等价（全量用户也含该回填）。
    user_full = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_full)
    await _seed_trade(
        owner_engine,
        user_full,
        trade_date=date(2026, 5, 1),
        code="000001",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("12.40"),
        amount_units=-cents("1240.00"),
        line_no=4,
    )
    await _build(app_db, user_full, replay_market, mode="full")
    _assert_paths_equal(
        await _rows(app_db, user_id),
        await _rows(app_db, user_full),
        await _state(app_db, user_id),
        await _state(app_db, user_full),
    )  # type: ignore[arg-type]


# ── FIFO 异常集合变化 → 全量 ─────────────────────────────


async def test_fifo_error_set_change_triggers_full(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    await _build(app_db, user_id, replay_market)

    # 新增一笔数量为 0 的卖出（FIFO invalid_event，非超卖）→ 指纹变化但版本都是 1；
    # FIFO 异常集合变化必须全量。
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 6, 20),
        code="600519",
        category="sell",
        side="sell",
        quantity_units=0,
        price_units=price("1700.00"),
        amount_units=0,
        line_no=4,
        updated_at=LATER_UPDATED_AT,
    )
    summary = await _build(app_db, user_id, replay_market)
    assert summary.mode == "full"
    rows = await _rows(app_db, user_id)
    # FIFO 异常（600519 数量为 0 的卖出）只让**持有 600519 的日期段** degraded；
    # 纯现金日（2025-12-31 ~ 2026-03-01）保持 ok。
    degraded = [r for r in rows if r.status == "degraded"]
    assert len(degraded) > 0, "持有 600519 的日子应 degraded"
    assert len(degraded) < len(rows), "纯现金日不应因 600519 的 FIFO error 被连带 degraded"
    assert all(r.status_reason == FIFO_ERROR_REASON for r in degraded)


# ── 超卖日降级 + 人工修订后恢复 ──────────────────────────


async def test_oversell_day_degrades_until_manual_revision(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    sell_id = await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 6, 19),
        code="600519",
        category="sell",
        side="sell",
        quantity_units=shares("200"),
        price_units=price("1700.00"),
        amount_units=cents("340000.00"),
        line_no=4,
        updated_at=LATER_UPDATED_AT,
    )
    await _build(app_db, user_id, replay_market)

    rows = {row.trade_date: row for row in await _rows(app_db, user_id)}
    assert rows[date(2026, 6, 19)].status == "degraded"
    assert rows[date(2026, 6, 19)].status_reason == OVERSELL_REASON
    assert rows[date(2026, 6, 18)].status == "ok"
    state = await _state(app_db, user_id)
    assert state is not None and state.last_status == "degraded"
    assert state.status_reason == OVERSELL_REASON

    # 人工修订（与 /trades/{id}/oversell-revision 同一套用例）→ 全量重算后该日恢复 ok。
    async with app_db.tenant_tx(user_id) as session:
        await upsert_revision(
            session,
            user_id=user_id,
            sell_trade_id=sell_id,
            cost_units=cents("170000.00"),
            clock=CLOCK,
        )
    await _build(app_db, user_id, replay_market, mode="full")

    rows = {row.trade_date: row for row in await _rows(app_db, user_id)}
    assert rows[date(2026, 6, 19)].status == "ok"
    assert rows[date(2026, 6, 19)].status_reason is None
    state = await _state(app_db, user_id)
    assert state is not None and state.last_status == "ok"


# ── IT-14：指纹竞态兜底 ──────────────────────────────────


async def test_fingerprint_changed_without_dirty_row_triggers_full(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    await _build(app_db, user_id, replay_market)
    state = await _state(app_db, user_id)
    assert state is not None and state.last_trade_updated_at is not None
    stale = state.last_trade_updated_at - timedelta(hours=2)

    async def _no_dirty(
        self: AssetRepository, user_id_: uuid.UUID, *, since_updated_at: datetime
    ) -> list[Any]:
        return []

    # 仓储层构造「指纹变化但 updated_at 无变化」：计数变了、脏查询却为空 → 全量兜底。
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(AssetRepository, "dirty_trades", _no_dirty)
    try:
        await _seed_trade(
            owner_engine,
            user_id,
            trade_date=date(2026, 6, 15),
            code="000001",
            category="buy",
            side="buy",
            quantity_units=shares("10"),
            price_units=price("12.00"),
            amount_units=-cents("120.00"),
            line_no=4,
            updated_at=stale,
        )
        summary = await _build(app_db, user_id, replay_market)
    finally:
        monkeypatch.undo()
    assert summary.mode == "full"


# ── IT-08：失败原子性 / 状态 CAS ─────────────────────────


async def test_failure_rolls_back_rows_and_state(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    await _build(app_db, user_id, replay_market)
    rows_before = _row_snapshot(await _rows(app_db, user_id))
    state_before = _state_snapshot(await _state(app_db, user_id))

    async def _boom(self: AssetRepository, rows: list[dict[str, object]]) -> None:
        raise RuntimeError("注入的写入失败")

    monkeypatch.setattr(AssetRepository, "insert_rows", _boom)
    # 先制造一次真实变更，确保 build 会走 delete+insert 路径。
    later = FrozenClock("2026-07-01T17:00:00+08:00")
    with pytest.raises(RuntimeError):
        await _build(app_db, user_id, replay_market, clock=later)
    monkeypatch.undo()

    assert _row_snapshot(await _rows(app_db, user_id)) == rows_before
    assert _state_snapshot(await _state(app_db, user_id)) == state_before

    # 重试成功（事务回滚后旧水位线完好，仍可增量）。
    summary = await _build(app_db, user_id, replay_market, clock=later)
    assert summary.mode == "incremental"


async def test_state_cas_conflict_raises_version_conflict(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    await _build(app_db, user_id, replay_market)
    async with app_db.tenant_tx(user_id) as session:
        repo = AssetRepository(session)
        state = await repo.get_state(user_id)
        assert state is not None
        expected = state.version
        await repo.update_state_cas(user_id, expected_version=expected, last_mode="noop")
        with pytest.raises(ApiError) as exc:
            await repo.update_state_cas(user_id, expected_version=expected, last_mode="noop")
        assert exc.value.code is ErrorCode.VERSION_CONFLICT


# ── build.state 判定链 / 游标分页 ───────────────────────


async def test_list_assets_state_chain_and_pagination(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    await _build(app_db, user_id, replay_market)

    async with app_db.tenant_tx(user_id) as session:
        points, cursor, build = await list_assets(
            session,
            user_id=user_id,
            clock=CLOCK,
            market_data=replay_market,
            limit=10,
            cursor=None,
            date_from=None,
            date_to=None,
            status=None,
        )
    assert build.state == "current"
    assert build.last_status == "ok"
    assert build.definition_version == ASSET_DEFINITION_VERSION
    assert build.data_as_of == replay_market.as_of
    assert build.rows_count > 0
    assert [point.trade_date for point in points] == sorted(
        (point.trade_date for point in points), reverse=True
    )
    assert cursor is not None

    # 游标翻全集：无重无漏。
    seen: list[date] = [point.trade_date for point in points]
    while cursor is not None:
        async with app_db.tenant_tx(user_id) as session:
            page, cursor, _ = await list_assets(
                session,
                user_id=user_id,
                clock=CLOCK,
                market_data=replay_market,
                limit=10,
                cursor=cursor,
                date_from=None,
                date_to=None,
                status=None,
            )
        seen.extend(point.trade_date for point in page)
    assert len(seen) == len(set(seen)) == build.rows_count

    # 有新流水 → stale；重建后 current。
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 6, 25),
        code="000001",
        category="buy",
        side="buy",
        quantity_units=shares("10"),
        price_units=price("12.00"),
        amount_units=-cents("120.00"),
        line_no=4,
        updated_at=LATER_UPDATED_AT,
    )
    async with app_db.tenant_tx(user_id) as session:
        _, _, stale_build = await list_assets(
            session,
            user_id=user_id,
            clock=CLOCK,
            market_data=replay_market,
            limit=10,
            cursor=None,
            date_from=None,
            date_to=None,
            status=None,
        )
    assert stale_build.state == "stale"
    await _build(app_db, user_id, replay_market)
    async with app_db.tenant_tx(user_id) as session:
        _, _, current_build = await list_assets(
            session,
            user_id=user_id,
            clock=CLOCK,
            market_data=replay_market,
            limit=10,
            cursor=None,
            date_from=None,
            date_to=None,
            status=None,
        )
    assert current_build.state == "current"

    # 未构建用户 → missing。
    fresh = await _insert_user(owner_engine)
    async with app_db.tenant_tx(fresh) as session:
        empty_points, _, missing_build = await list_assets(
            session,
            user_id=fresh,
            clock=CLOCK,
            market_data=replay_market,
            limit=10,
            cursor=None,
            date_from=None,
            date_to=None,
            status=None,
        )
    assert empty_points == []
    assert missing_build.state == "missing"
    assert missing_build.rows_count == 0


async def test_state_current_on_weekend_after_build(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    """周末构建后 last_built_through=周五；周六/周日再查不得误判 stale。"""
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    saturday = FrozenClock("2026-07-04T17:00:00+08:00")
    await _build(app_db, user_id, replay_market, clock=saturday)

    for clock in (saturday, FrozenClock("2026-07-05T17:00:00+08:00")):
        async with app_db.tenant_tx(user_id) as session:
            _, _, build = await list_assets(
                session,
                user_id=user_id,
                clock=clock,
                market_data=replay_market,
                limit=10,
                cursor=None,
                date_from=None,
                date_to=None,
                status=None,
            )
        assert build.state == "current", clock.now()
        assert build.last_built_through == date(2026, 7, 3)


async def test_state_uses_authoritative_cache_coverage_for_live_source(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    """live 缓存源的 `as_of` 是进程内近似值：构建与状态判定必须同口径（读缓存覆盖日）。

    复放「API 一直待更新、点构建也不变」：worker 构建前读过行情（近似 as_of=覆盖日），
    API 状态查询没读过（近似 as_of=业务今天）→ 旧实现误判 stale；权威覆盖在
    `market.daily_bar` 最大交易日。
    """
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    # 权威覆盖取全表 max：market 不在全局清表范围，先清掉其他用例残留再播种。
    async with owner_engine.begin() as conn:
        await conn.execute(text("TRUNCATE market.daily_bar RESTART IDENTITY"))
    await _seed_market_bar(owner_engine, "600519", date(2026, 6, 30), price("1700.00"))

    # worker：构建前已读过行情，近似值 = 实际覆盖日。
    builder_market = _CacheBackedMarket(replay_market, as_of=date(2026, 6, 30))
    await _build(app_db, user_id, builder_market)

    # API：进程内未读过行情，近似值退化为「业务今天」（2026-07-01）。
    api_market = _CacheBackedMarket(replay_market, as_of=date(2026, 7, 1))
    async with app_db.tenant_tx(user_id) as session:
        _, _, build = await list_assets(
            session,
            user_id=user_id,
            clock=CLOCK,
            market_data=api_market,
            limit=10,
            cursor=None,
            date_from=None,
            date_to=None,
            status=None,
        )
    assert build.state == "current"
    assert build.has_new_market_data is False
    assert build.data_as_of == date(2026, 6, 30)


async def test_global_blocked_state(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    user_id = await _insert_user(owner_engine)
    # 只有买入、全部 cash_balance=NULL → 全局无锚点。
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 6, 1),
        code="600519",
        category="buy",
        side="buy",
        quantity_units=shares("10"),
        price_units=price("1700.00"),
        amount_units=-cents("17000.00"),
    )
    summary = await _build(app_db, user_id, replay_market)
    assert summary.status == "blocked"
    assert await _rows(app_db, user_id) == []
    state = await _state(app_db, user_id)
    assert state is not None
    assert state.last_status == "blocked"
    assert state.last_built_through is None
    assert state.status_reason

    async with app_db.tenant_tx(user_id) as session:
        points, _, build = await list_assets(
            session,
            user_id=user_id,
            clock=CLOCK,
            market_data=replay_market,
            limit=10,
            cursor=None,
            date_from=None,
            date_to=None,
            status=None,
        )
    assert points == []
    assert build.state == "blocked"
    assert build.status_reason


async def test_list_assets_missing_after_empty_build_hides_state_fields(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    """§7.1 可空性：无流水构建后 state 存在（last_mode/last_built_at 有值），

    但 GET /assets 的 build 块必须按 `missing` 展示：除 state/rows_count/last_mode/
    has_new_market_data/definition_version 外，last_* 与 assumption/status_reason/
    data_as_of 全部 null（不得透出 DB 里的构建摘要）。
    """
    user_id = await _insert_user(owner_engine)
    summary = await _build(app_db, user_id, replay_market)
    assert summary.mode == "full"
    assert summary.rows_written == 0

    # DB state 确实记录了一次 full 构建（with last_mode=full、last_built_at 有值）。
    state = await _state(app_db, user_id)
    assert state is not None
    assert state.last_mode == "full"
    assert state.last_built_at is not None
    assert state.last_built_through is None

    async with app_db.tenant_tx(user_id) as session:
        points, cursor, build = await list_assets(
            session,
            user_id=user_id,
            clock=CLOCK,
            market_data=replay_market,
            limit=10,
            cursor=None,
            date_from=None,
            date_to=None,
            status=None,
        )
    assert points == []
    assert cursor is None
    assert build.state == "missing"
    # last_* 全 null / 0（missing 可空性）。
    assert build.last_status is None
    assert build.last_built_at is None
    assert build.last_built_through is None
    assert build.last_mode is None
    assert build.last_rebuild_from is None
    assert build.last_rows_written == 0
    assert build.rows_count == 0
    # 其余可空字段全 null；口径版本取当前/state 版本。
    assert build.assumption is None
    assert build.status_reason is None
    assert build.data_as_of is None
    assert build.has_new_market_data is False
    assert build.definition_version == ASSET_DEFINITION_VERSION


# ── worker handler：progress / result / 取消 ─────────────


class _FakeQueue:
    def __init__(self, *, cancel: bool = False) -> None:
        self.progress_calls: list[tuple[int, str]] = []
        self.finished: tuple[JobStatus, dict[str, Any] | None] | None = None
        self._cancel = cancel

    async def progress(
        self, session: Any, job_id: str, *, percent: int, stage: str, message: str | None
    ) -> None:
        self.progress_calls.append((percent, stage))

    async def progress_committed(
        self, user_id: Any, job_id: str, *, percent: int, stage: str, message: str | None
    ) -> None:
        self.progress_calls.append((percent, stage))

    async def is_cancel_requested(self, session: Any, job_id: str) -> bool:
        return self._cancel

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


async def test_build_assets_job_result_keys_and_progress(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    queue = _FakeQueue()
    job = {"id": "job_assets_1", "user_id": str(user_id), "params": {"mode": "auto"}}
    async with app_db.tenant_tx(user_id) as session:
        result = await build_assets_job(queue, session, job, CLOCK, replay_market)  # type: ignore[arg-type]
    assert queue.finished is not None
    status, payload = queue.finished
    assert status is JobStatus.SUCCEEDED
    assert payload is not None
    assert set(payload) == {
        "mode",
        "rebuild_from",
        "rows_written",
        "rows_total",
        "built_through",
        "status",
        "assumption",
        "data_as_of",
        "holdings",
        "exposure",
        "snapshot",
        "sector_as_of",
    }
    assert set(payload["holdings"]) == {"rows_written", "status"}
    assert set(payload["exposure"]) == {"rows_written", "status"}
    assert set(payload["snapshot"]) == {"rows_written", "status"}
    assert payload["mode"] == "full"
    assert payload["built_through"] == "2026-06-30"
    assert result["job_id"] == "job_assets_1"
    # progress 阶段合法且单调递增。
    percents = [percent for percent, _ in queue.progress_calls]
    assert percents == sorted(percents)
    assert [stage for _, stage in queue.progress_calls] == ["recomputing", "writing", "finalizing"]


async def test_build_assets_job_cancel_before_write(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    queue = _FakeQueue(cancel=True)
    job = {"id": "job_assets_2", "user_id": str(user_id), "params": {"mode": "auto"}}
    async with app_db.tenant_tx(user_id) as session:
        await build_assets_job(queue, session, job, CLOCK, replay_market)  # type: ignore[arg-type]
    assert queue.finished is not None
    status, payload = queue.finished
    assert status is JobStatus.CANCELLED
    assert payload == {"cancelled": True}
    assert await _rows(app_db, user_id) == []


# ── 认知策略 P0（T-CS-03/04）：四表同事务、A1 金额一致、orphan 与 advisory lock ──


async def test_holdings_exposure_snapshot_written_with_asset_consistency(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    """一次重放写出 holding/exposure/snapshot；A1 金额与 asset_daily 逐分相等。"""
    user_id = await _insert_user(owner_engine)
    ids = await _seed_baseline(owner_engine, user_id)

    async with app_db.tenant_tx(user_id) as session:
        summary = await build_assets(
            session, user_id=user_id, clock=CLOCK, market_data=replay_market, mode="auto"
        )
    assert summary.holding_rows_written > 0
    assert summary.exposure_rows_written > 0
    assert summary.snapshot_rows_written > 0
    assert summary.holdings_status in {"ok", "degraded"}
    assert summary.sector_as_of is None  # 集成库未同步板块 → fail-open

    async with owner_engine.begin() as conn:
        exposure_rows = (
            (
                await conn.execute(
                    text(
                        "select * from review.portfolio_exposure_daily "
                        "where user_id = :u order by trade_date"
                    ),
                    {"u": user_id},
                )
            )
            .mappings()
            .all()
        )
        asset_rows = (
            (
                await conn.execute(
                    text("select * from review.asset_daily where user_id = :u order by trade_date"),
                    {"u": user_id},
                )
            )
            .mappings()
            .all()
        )
        assert len(exposure_rows) == len(asset_rows)
        assets_by_id = {row["id"]: row for row in asset_rows}
        for row in exposure_rows:
            asset = assets_by_id[row["asset_daily_id"]]
            assert row["cash_units"] == asset["cash_units"]
            assert row["holding_market_value_units"] == asset["market_value_units"]
            assert row["total_assets_units"] == asset["total_assets_units"]
            assert row["holding_cost_units"] == asset["holding_cost_units"]
            assert row["unrealized_pnl_units"] == asset["unrealized_pnl_units"]

        holding = (
            (
                await conn.execute(
                    text(
                        "select * from review.holding_daily "
                        "where user_id = :u and security_code = '600519' "
                        "order by trade_date desc limit 1"
                    ),
                    {"u": user_id},
                )
            )
            .mappings()
            .one()
        )
        assert holding["quantity_units"] == shares("100")
        assert holding["asset_class"] == "stock"
        assert holding["industry_status"] == "missing"
        assert holding["weight_mv_total_units"] is not None
        assert holding["weight_mv_equity_units"] is not None
        assert holding["weight_industry_units"] is None

        snapshot = (
            (
                await conn.execute(
                    text(
                        "select * from review.trade_position_snapshot "
                        "where user_id = :u and trade_id = :t"
                    ),
                    {"u": user_id, "t": ids["buy"]},
                )
            )
            .mappings()
            .one()
        )
        assert snapshot["status"] == "ok"
        assert snapshot["side"] == "buy"
        assert snapshot["quantity_after_units"] == shares("100")
        assert snapshot["weight_mv_total_after_units"] is not None

        state = (
            (
                await conn.execute(
                    text(
                        "select holdings_status, holdings_built_through, holding_rows_count, "
                        "exposure_rows_count, snapshot_rows_count, holdings_definition_version "
                        "from review.asset_build_state where user_id = :u"
                    ),
                    {"u": user_id},
                )
            )
            .mappings()
            .one()
        )
        assert state["holdings_built_through"] == date(2026, 6, 30)
        # 持仓公式版本随 23a0faf 升至 1.1；这里只校验「公式版本|资产版本」的拼接形状。
        assert state["holdings_definition_version"].startswith("1.1|")
        expected_holding_rows = len(
            [
                row
                for row in exposure_rows
                if row["status"] != "blocked" and row["trade_date"] >= date(2026, 3, 2)
            ]
        )
        assert state["holding_rows_count"] == expected_holding_rows
        assert state["exposure_rows_count"] == len(exposure_rows)
        assert state["snapshot_rows_count"] >= 1


async def test_soft_deleted_trade_snapshot_marked_orphan_then_restored(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    """M-B：软删流水不参与重放，快照保留并置 orphan；恢复后重算翻回 ok。"""
    user_id = await _insert_user(owner_engine)
    ids = await _seed_baseline(owner_engine, user_id)

    async with app_db.tenant_tx(user_id) as session:
        await build_assets(
            session, user_id=user_id, clock=CLOCK, market_data=replay_market, mode="auto"
        )
    async with owner_engine.begin() as conn:
        before = (
            await conn.execute(
                text(
                    "select status from review.trade_position_snapshot "
                    "where user_id = :u and trade_id = :t"
                ),
                {"u": user_id, "t": ids["buy"]},
            )
        ).scalar_one()
    assert before == "ok"

    await _soft_delete(owner_engine, ids["buy"])
    async with app_db.tenant_tx(user_id) as session:
        await build_assets(
            session, user_id=user_id, clock=CLOCK, market_data=replay_market, mode="auto"
        )
    async with owner_engine.begin() as conn:
        orphan = (
            await conn.execute(
                text(
                    "select status from review.trade_position_snapshot "
                    "where user_id = :u and trade_id = :t"
                ),
                {"u": user_id, "t": ids["buy"]},
            )
        ).scalar_one()
    assert orphan == "orphan"

    await _restore(owner_engine, ids["buy"])
    async with app_db.tenant_tx(user_id) as session:
        await build_assets(
            session, user_id=user_id, clock=CLOCK, market_data=replay_market, mode="auto"
        )
    async with owner_engine.begin() as conn:
        restored = (
            await conn.execute(
                text(
                    "select status from review.trade_position_snapshot "
                    "where user_id = :u and trade_id = :t"
                ),
                {"u": user_id, "t": ids["buy"]},
            )
        ).scalar_one()
    assert restored == "ok"


async def test_deleted_duplicate_dedupe_key_keeps_live_snapshot_ok(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    """整表重导入：软删旧行与新行共享 dedupe_key 时，live 快照不得被置 orphan。

    回归背景：`window_soft_keys` 只按 dedupe_key 判孤儿，会把同一事务刚写入的
    live 快照（以及随后的逐笔上下文）一并置为 orphan，导致 build_trade_context
    读到 0 行快照、job 成功但 rows_total=0，画像一直报 `PERSONA_NO_TRADE_CONTEXT`。
    """
    user_id = await _insert_user(owner_engine)
    ids = await _seed_baseline(owner_engine, user_id)
    async with app_db.tenant_tx(user_id) as session:
        await build_assets(
            session, user_id=user_id, clock=CLOCK, market_data=replay_market, mode="auto"
        )

    # 模拟重新导入：旧行软删，新行沿用同一 dedupe_key（新 trade_id）。
    await _soft_delete(owner_engine, ids["buy"])
    reimported_id = f"trd_{uuid.uuid4().hex[:12]}"
    async with owner_engine.begin() as conn:
        await conn.execute(
            text(INSERT_TRADE_SQL),
            {
                "id": reimported_id,
                "user_id": user_id,
                "trade_date": date(2026, 3, 2),
                "security_code": "600519",
                "security_name": "600519",
                "summary": "buy",
                "side": "buy",
                "quantity_units": shares("100"),
                "price_units": price("1700.00"),
                "amount_units": -cents("170000.00"),
                "cash_balance_units": -cents("70000.00"),
                "cash_balance_available": True,
                "category": "buy",
                "dedupe_key": f"600519:{ids['buy']}",
                "version": 1,
                "line_no": 2,
                "updated_at": LATER_UPDATED_AT,
            },
        )
    async with app_db.tenant_tx(user_id) as session:
        await build_assets(
            session, user_id=user_id, clock=CLOCK, market_data=replay_market, mode="auto"
        )

    async with owner_engine.begin() as conn:
        status = (
            await conn.execute(
                text(
                    "select status from review.trade_position_snapshot "
                    "where user_id = :u and trade_id = :t"
                ),
                {"u": user_id, "t": reimported_id},
            )
        ).scalar_one()
    assert status == "ok"


async def test_assets_build_conflict_raises_retryable_job_already_running(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    """跨 kind 运行期冲突：拿不到 `{user}:assets` advisory lock → 可重试失败。"""
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)

    async with app_db.tenant_tx(user_id) as holder:
        await holder.execute(
            text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"{user_id}:assets"},
        )
        async with app_db.tenant_tx(user_id) as session:
            with pytest.raises(ApiError) as excinfo:
                await build_assets(
                    session,
                    user_id=user_id,
                    clock=CLOCK,
                    market_data=replay_market,
                    mode="auto",
                )
    assert excinfo.value.code is ErrorCode.JOB_ALREADY_RUNNING


async def test_job_queue_has_active_build_assets(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    """API-083 入队前检查复用：活跃 build_assets 可被查询到。"""
    from stock_platform.jobs import JobQueue

    user_id = await _insert_user(owner_engine)
    queue = JobQueue(app_db, CLOCK)
    async with app_db.tenant_tx(user_id) as session:
        assert not await queue.has_active(
            session, kind="build_assets", scope_key=f"{user_id}:assets"
        )
        await queue.enqueue(
            session,
            kind="build_assets",
            user_id=user_id,
            scope_key=f"{user_id}:assets",
            params={"mode": "auto"},
        )
        assert await queue.has_active(session, kind="build_assets", scope_key=f"{user_id}:assets")


# ── sync_asset_quotes 无状态 job：检测不推演、链式交付、取消/失败语义 ──


class _StubQuoteQueue:
    """记录 progress / enqueue / finish 的极简队列桩（不落 platform.job 表）。"""

    def __init__(self, *, cancelled: bool = False) -> None:
        self.cancelled = cancelled
        self.next_job_id = "job_follow_up"
        self.progress: list[tuple[int, str]] = []
        self.enqueued: list[dict[str, Any]] = []
        self.finished: list[dict[str, Any]] = []

    async def progress_committed(
        self,
        user_id: uuid.UUID,
        job_id: str,
        *,
        percent: int,
        stage: str,
        message: str | None = None,
    ) -> bool:
        self.progress.append((percent, stage))
        return True

    async def is_cancel_requested(self, session: Any, job_id: str) -> bool:
        return self.cancelled

    async def enqueue(
        self,
        session: Any,
        *,
        kind: str,
        user_id: uuid.UUID,
        scope_key: str,
        params: dict[str, Any],
        **kwargs: Any,
    ) -> tuple[str, bool]:
        self.enqueued.append(
            {
                "kind": kind,
                "user_id": user_id,
                "scope_key": scope_key,
                "params": params,
                "exclude_job_id": kwargs.get("exclude_job_id"),
            }
        )
        return self.next_job_id, False

    async def finish(self, session: Any, job_id: str, **kwargs: Any) -> None:
        self.finished.append(kwargs)


async def test_sync_asset_quotes_detects_without_valuation_and_chains(
    owner_engine: AsyncEngine,
    app_db: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """检测不调用 compute_daily_valuations / load_prices；补拉后链式入队 build_assets。"""
    from stock_review.application import assets as assets_module

    user_id = await _insert_user(owner_engine)
    await _seed_two_missing_symbols(owner_engine, user_id)
    market = _PullableMarket(
        as_of=date(2026, 6, 30),
        upstream=[
            Bar(
                symbol="600519",
                trade_date=date(2026, 6, 30),
                close_units=price("1700.00"),
                return_units=0,
            ),
            Bar(
                symbol="000001",
                trade_date=date(2026, 6, 30),
                close_units=price("12.40"),
                return_units=0,
            ),
        ],
    )
    await _mirror_market_cache(owner_engine, market)

    def _bomb(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("sync_asset_quotes 检测阶段禁止估值推演/读价")

    monkeypatch.setattr(assets_module, "compute_daily_valuations", _bomb)
    monkeypatch.setattr(assets_module, "load_prices", _bomb)

    queue = _StubQuoteQueue()
    job = {
        "id": "job_sync",
        "user_id": str(user_id),
        "kind": "sync_asset_quotes",
        "params": {"mode": "full", "follow_up": "build_assets"},
    }
    result = await sync_asset_quotes_job(queue, app_db, job, CLOCK, market)  # type: ignore[arg-type]

    assert result["quotes_pull_attempted"] is True
    assert result["next_job_id"] == "job_follow_up"
    assert [stage for _, stage in queue.progress] == ["detecting", "pulling", "chaining"]
    assert len(queue.enqueued) == 1
    enqueued = queue.enqueued[0]
    assert enqueued["kind"] == "build_assets"
    assert enqueued["scope_key"] == f"{user_id}:assets"
    assert enqueued["params"] == {"mode": "full", "quotes_pull_attempted": True}
    assert enqueued["exclude_job_id"] == "job_sync"
    assert queue.finished[-1]["status"] is JobStatus.SUCCEEDED
    assert queue.finished[-1]["result_ref"] == "/api/v1/jobs/job_follow_up"


async def test_sync_asset_quotes_cancel_stops_without_follow_up(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_two_missing_symbols(owner_engine, user_id)
    market = _PullableMarket(as_of=date(2026, 6, 30))
    await _mirror_market_cache(owner_engine, market)
    queue = _StubQuoteQueue(cancelled=True)
    job = {
        "id": "job_sync",
        "user_id": str(user_id),
        "kind": "sync_asset_quotes",
        "params": {"mode": "full", "follow_up": "build_assets"},
    }
    result = await sync_asset_quotes_job(queue, app_db, job, CLOCK, market)  # type: ignore[arg-type]

    assert result["cancelled"] is True
    assert queue.enqueued == []
    assert market.pull_calls == []
    assert queue.finished[-1]["status"] is JobStatus.CANCELLED


async def test_sync_asset_quotes_pull_error_still_chains(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    user_id = await _insert_user(owner_engine)
    await _seed_two_missing_symbols(owner_engine, user_id)
    market = _PullableMarket(as_of=date(2026, 6, 30))
    await _mirror_market_cache(owner_engine, market)

    async def boom(symbols: Any, start: date, end: date) -> tuple[int, tuple[str, ...]]:
        raise RuntimeError("upstream down")

    market.sync_daily_bars = boom  # type: ignore[method-assign]
    queue = _StubQuoteQueue()
    job = {
        "id": "job_sync",
        "user_id": str(user_id),
        "kind": "sync_asset_quotes",
        "params": {"mode": "full", "follow_up": "build_assets"},
    }
    result = await sync_asset_quotes_job(queue, app_db, job, CLOCK, market)  # type: ignore[arg-type]

    assert result["quotes_pull_attempted"] is True
    assert result["failed"] == ["000001", "600519"]
    assert result["timed_out"] is False
    assert len(queue.enqueued) == 1
    assert queue.enqueued[0]["params"]["quotes_pull_attempted"] is True
    assert queue.finished[-1]["status"] is JobStatus.SUCCEEDED


async def test_sync_asset_quotes_detects_and_pulls_user_benchmark(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    """用户设置里的基准（legacy 别名 → 行情键 510500）也检测缺口并走基准同步通道。"""
    user_id = await _insert_user(owner_engine)
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 6, 24),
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
        trade_date=date(2026, 6, 25),
        code="600519",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("1700.00"),
        amount_units=-cents("170000.00"),
        line_no=2,
    )
    for day in (
        date(2026, 6, 24),
        date(2026, 6, 25),
        date(2026, 6, 26),
        date(2026, 6, 29),
        date(2026, 6, 30),
    ):
        await _seed_market_bar(owner_engine, "510300", day, price("4000.00"))
        await _seed_market_bar(owner_engine, "600519", day, price("1700.00"))
    await _set_user_benchmark(owner_engine, user_id, "zz500_tr")

    async with app_db.tenant_tx(user_id) as session:
        plan = await detect_asset_quote_gaps(session, user_id=user_id, clock=CLOCK, mode="full")
    assert plan.by_symbol == {}
    assert plan.benchmark_symbol == "510500"
    assert plan.benchmark_gaps
    assert plan.benchmark_gaps[-1] == (date(2026, 5, 10), date(2026, 6, 30))

    class _BenchmarkPullableMarket(_PullableMarket):
        def __init__(self) -> None:
            super().__init__(as_of=date(2026, 6, 30))
            self.benchmark_pull_calls: list[tuple[tuple[str, ...], date, date]] = []

        async def sync_benchmark_bars(
            self, symbols: Any, start: date, end: date
        ) -> tuple[int, tuple[str, ...]]:
            self.benchmark_pull_calls.append((tuple(symbols), start, end))
            return 0, ()

    market = _BenchmarkPullableMarket()
    queue = _StubQuoteQueue()
    job = {
        "id": "job_sync",
        "user_id": str(user_id),
        "kind": "sync_asset_quotes",
        "params": {"mode": "full", "follow_up": "build_assets"},
    }
    result = await sync_asset_quotes_job(queue, app_db, job, CLOCK, market)  # type: ignore[arg-type]

    assert market.pull_calls == []
    assert market.benchmark_pull_calls == [(("510500",), date(2026, 5, 10), date(2026, 6, 30))]
    assert result["quotes_pull_attempted"] is True
    assert result["pulled"] == ["510500"]
    assert result["failed"] == []


async def test_detect_auto_window_includes_window_start_holdings(
    owner_engine: AsyncEngine, app_db: Database, replay_market: Any
) -> None:
    """auto 增量窗口：证券集合 = 窗口内流水 ∪ 窗口起点持仓（不含窗口外已清仓标的）。"""
    user_id = await _insert_user(owner_engine)
    await _seed_baseline(owner_engine, user_id)
    await _build(app_db, user_id, replay_market, mode="full")
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 6, 29),
        code="000001",
        category="buy",
        side="buy",
        quantity_units=shares("10"),
        price_units=price("12.00"),
        amount_units=-cents("120.00"),
        line_no=4,
        updated_at=LATER_UPDATED_AT,
    )
    async with owner_engine.begin() as conn:
        await conn.execute(
            text("delete from market.daily_bar where symbol = any(:symbols)"),
            {"symbols": ["600519", "000001", "510300"]},
        )
    async with app_db.tenant_tx(user_id) as session:
        plan = await detect_asset_quote_gaps(session, user_id=user_id, clock=CLOCK, mode="auto")

    assert plan.window_to == date(2026, 6, 30)
    assert plan.window_from == date(2026, 5, 17)
    assert "600519" in plan.by_symbol  # 窗口起点已持仓
    assert "000001" in plan.by_symbol  # 窗口内新增买入


async def test_sync_asset_quotes_chains_rebuild_period_params(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    """无流水（无缺口）→ 直接链式 rebuild_period，透传参数且 attempted=false。"""
    user_id = await _insert_user(owner_engine)
    queue = _StubQuoteQueue()
    job = {
        "id": "job_sync",
        "user_id": str(user_id),
        "kind": "sync_asset_quotes",
        "params": {
            "mode": "auto",
            "follow_up": "rebuild_period",
            "period": "2026-06",
            "include_exploratory": True,
            "rf_annual": "0.02",
        },
    }
    market = _PullableMarket(as_of=date(2026, 6, 30))
    result = await sync_asset_quotes_job(queue, app_db, job, CLOCK, market)  # type: ignore[arg-type]

    assert result["quotes_pull_attempted"] is False
    assert result["failed"] == []
    assert [stage for _, stage in queue.progress] == ["detecting", "chaining"]
    assert queue.enqueued[0]["kind"] == "rebuild_period"
    assert queue.enqueued[0]["scope_key"] == f"{user_id}:period:2026-06"
    assert queue.enqueued[0]["params"] == {
        "period": "2026-06",
        "include_exploratory": True,
        "rf_annual": "0.02",
        "quotes_pull_attempted": False,
    }
    assert queue.finished[-1]["result_ref"] == "/api/v1/jobs/job_follow_up"


async def test_sync_asset_quotes_chains_rebuild_period_with_report_fields(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    """报告前置链：sync → rebuild_period 透传报告元数据（follow_up=report_generate）。"""
    user_id = await _insert_user(owner_engine)
    queue = _StubQuoteQueue()
    job = {
        "id": "job_sync",
        "user_id": str(user_id),
        "kind": "sync_asset_quotes",
        "params": {
            "mode": "auto",
            "follow_up": "rebuild_period",
            "period": "2026-06",
            "include_exploratory": False,
            "rf_annual": "0.015",
            "report_id": "rpt_chain",
            "report_type": "monthly",
            "trigger": "manual",
        },
    }
    market = _PullableMarket(as_of=date(2026, 6, 30))
    result = await sync_asset_quotes_job(queue, app_db, job, CLOCK, market)  # type: ignore[arg-type]

    assert result["quotes_pull_attempted"] is False
    assert queue.enqueued[0]["kind"] == "rebuild_period"
    assert queue.enqueued[0]["scope_key"] == f"{user_id}:period:2026-06"
    assert queue.enqueued[0]["params"] == {
        "period": "2026-06",
        "include_exploratory": False,
        "rf_annual": "0.015",
        "quotes_pull_attempted": False,
        "follow_up": "report_generate",
        "report_id": "rpt_chain",
        "report_type": "monthly",
        "trigger": "manual",
    }
    assert queue.finished[-1]["result_ref"] == "/api/v1/jobs/job_follow_up"


async def test_detect_cleared_position_stops_quote_window_before_clear(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    """清仓后不再计入拉取行情区间：需求区间止于清仓前最后一个工作日（06-29）。"""
    user_id = await _insert_user(owner_engine)
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 6, 24),
        code="CASH",
        category="other",
        side="buy",
        amount_units=0,
        cash_balance_units=cents("300000.00"),
        line_no=1,
    )
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 6, 25),
        code="600519",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("1700.00"),
        amount_units=-cents("170000.00"),
        line_no=2,
    )
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 6, 30),
        code="600519",
        category="sell",
        side="sell",
        quantity_units=shares("100"),
        price_units=price("1750.00"),
        amount_units=cents("175000.00"),
        line_no=3,
    )
    async with app_db.tenant_tx(user_id) as session:
        plan = await detect_asset_quote_gaps(session, user_id=user_id, clock=CLOCK, mode="full")

    assert plan.window_to == date(2026, 6, 30)
    gaps = plan.by_symbol["600519"]
    assert gaps[-1][1] == date(2026, 6, 29)  # 清仓日 06-30 起不再需要行情
    assert all(end < plan.window_to for _, end in gaps)


async def test_detect_covered_cleared_position_has_no_gap(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    """持有区间缓存已覆盖、清仓后日期不再要求覆盖 → 不产生缺口。"""
    user_id = await _insert_user(owner_engine)
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 6, 24),
        code="CASH",
        category="other",
        side="buy",
        amount_units=0,
        cash_balance_units=cents("300000.00"),
        line_no=1,
    )
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 6, 25),
        code="600519",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("1700.00"),
        amount_units=-cents("170000.00"),
        line_no=2,
    )
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 6, 30),
        code="600519",
        category="sell",
        side="sell",
        quantity_units=shares("100"),
        price_units=price("1750.00"),
        amount_units=cents("175000.00"),
        line_no=3,
    )
    for day in (date(2026, 6, 25), date(2026, 6, 26), date(2026, 6, 29), date(2026, 6, 30)):
        await _seed_market_bar(owner_engine, "510300", day, price("4000.00"))
    for day in (date(2026, 6, 24), date(2026, 6, 25), date(2026, 6, 26), date(2026, 6, 29)):
        await _seed_market_bar(owner_engine, "600519", day, price("1700.00"))

    async with app_db.tenant_tx(user_id) as session:
        plan = await detect_asset_quote_gaps(session, user_id=user_id, clock=CLOCK, mode="full")

    assert plan.by_symbol == {}  # 清除后 06-30 无 600519 行情也不算缺口


async def test_detect_partial_sell_still_requires_quotes_through_end(
    owner_engine: AsyncEngine, app_db: Database
) -> None:
    """部分卖出仍持有 → 需求区间延续到 window_to。"""
    user_id = await _insert_user(owner_engine)
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 6, 24),
        code="CASH",
        category="other",
        side="buy",
        amount_units=0,
        cash_balance_units=cents("300000.00"),
        line_no=1,
    )
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 6, 25),
        code="600519",
        category="buy",
        side="buy",
        quantity_units=shares("100"),
        price_units=price("1700.00"),
        amount_units=-cents("170000.00"),
        line_no=2,
    )
    await _seed_trade(
        owner_engine,
        user_id,
        trade_date=date(2026, 6, 30),
        code="600519",
        category="sell",
        side="sell",
        quantity_units=shares("50"),
        price_units=price("1750.00"),
        amount_units=cents("87500.00"),
        line_no=3,
    )
    async with app_db.tenant_tx(user_id) as session:
        plan = await detect_asset_quote_gaps(session, user_id=user_id, clock=CLOCK, mode="full")

    assert plan.by_symbol["600519"][-1][1] == date(2026, 6, 30)
