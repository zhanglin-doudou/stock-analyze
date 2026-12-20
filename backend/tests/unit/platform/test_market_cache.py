"""`market` schema 缓存装饰器单测（真实 PostgreSQL）。

覆盖设计 `docs/architecture/2026-10-22-live-market-data-source.md` §4（D3=A+B）：

- 覆盖判定用区间并集：连续月份只拉缺口，已结束区间二次请求零网络；
- 尾部 `tail_refetch_days` 个自然日永远重拉（当月不漏新 bar）；
- 正缓存 TTL 30 天 / 负缓存短 TTL 1 天；
- `pull_range` 的 `range_end` 是覆盖上界（周末不重拉）、`data_end` 是上游最后交易日；
- `ON CONFLICT` 幂等，并发双击不炸；
- 用 **app 角色** 连接（验证迁移 0005 的 GRANT，owner 夹具会掩盖权限缺失）。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from datetime import date, timedelta
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine
from stock_contracts.clock import FrozenClock
from stock_contracts.errors import ApiError, ErrorCode
from stock_platform import market_live
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.market_live import (
    SYNC_ATTEMPTS,
    SYNC_NOTIFY_CHANNEL,
    CachedMarketDataSource,
    plan_fetch,
)
from stock_platform.market_models import DailyBar, PullRange
from stock_platform.ports import Bar, MarketCapabilities, MarketDataSource, Quote

TODAY = date(2026, 10, 23)


@pytest_asyncio.fixture(autouse=True)
async def _clean_market(owner_engine: AsyncEngine) -> AsyncIterator[None]:
    """market schema 已不在全局清表范围；本文件专测缓存语义，需起始空表。"""
    async with owner_engine.begin() as conn:
        await conn.execute(text("TRUNCATE market.daily_bar, market.pull_range RESTART IDENTITY"))
    yield


class StubMarketDataSource:
    """可编程桩行情源：记录每次调用的 (symbols, start, end)。"""

    def __init__(self, bars: dict[str, list[Bar]] | None = None, *, delay: float = 0.0) -> None:
        self.calls: list[tuple[tuple[str, ...], date, date]] = []
        self._bars = bars or {}
        self._delay = delay

    @property
    def capabilities(self) -> MarketCapabilities:
        return MarketCapabilities(mode="live")

    @property
    def as_of(self) -> date:
        return TODAY

    @property
    def provenance(self) -> str:
        return "stub:market"

    async def get_daily_bars(self, symbols: Sequence[str], start: date, end: date) -> Sequence[Bar]:
        if self._delay:
            await asyncio.sleep(self._delay)
        self.calls.append((tuple(symbols), start, end))
        return tuple(
            bar
            for symbol in symbols
            for bar in self._bars.get(symbol, ())
            if start <= bar.trade_date <= end
        )

    async def get_latest_quotes(self, symbols: Sequence[str]) -> Sequence[Quote]:
        bars = await self.get_daily_bars(symbols, TODAY - timedelta(days=10), TODAY)
        last: dict[str, Bar] = {}
        for bar in bars:
            last[bar.symbol] = bar
        return tuple(
            Quote(symbol=symbol, as_of=bar.trade_date, close_units=bar.close_units)
            for symbol, bar in sorted(last.items())
        )

    async def get_benchmark_bars(
        self, bar_symbols: Sequence[str], start: date, end: date
    ) -> Sequence[Bar]:
        return await self.get_daily_bars(bar_symbols, start, end)


def _bars(symbol: str, *pairs: tuple[date, int]) -> list[Bar]:
    return [
        Bar(symbol=symbol, trade_date=trade_date, close_units=close_units, return_units=0)
        for trade_date, close_units in pairs
    ]


@pytest.fixture
def cache_settings(settings: Settings) -> Settings:
    # 旧 read-through 语义测试：显式关闭只读模式。
    return settings.model_copy(update={"market_mode": "live", "market_live_cache_read_only": False})


@pytest.fixture
def read_only_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"market_mode": "live", "market_live_cache_read_only": True})


@pytest.fixture
def clock() -> FrozenClock:
    return FrozenClock("2026-10-23T09:00:00+08:00")


@pytest_asyncio.fixture
async def app_db(settings: Settings) -> AsyncIterator[Database]:
    """app 角色连接：与生产一致（非 owner、受 GRANT 约束）。"""
    database = Database(settings, role="app")
    try:
        yield database
    finally:
        await database.dispose()


def _cache(
    db: Database, settings: Settings, clock: FrozenClock, inner: Any
) -> CachedMarketDataSource:
    return CachedMarketDataSource(inner, settings=settings, session_factory=db.session, clock=clock)


async def _daily_rows(db: Database) -> list[DailyBar]:
    async with db.session(begin=True) as session:
        return list((await session.execute(select(DailyBar))).scalars().all())


async def _pull_rows(db: Database) -> list[PullRange]:
    async with db.session(begin=True) as session:
        return list((await session.execute(select(PullRange))).scalars().all())


class FailingGapMarketDataSource(StubMarketDataSource):
    """模拟「缺口拉取失败」的行情源：请求起点 ≥ fail_from 时一律抛 ApiError。

    复现真实事故：已退市标的首次全区间拉取成功（数据止于退市日），此后每次构建
    都要拉尾部缺口 [退市日+1, 今天]，上游对该缺口永久失败（连接被断开）。
    """

    def __init__(self, bars: dict[str, list[Bar]], *, fail_from: date) -> None:
        super().__init__(bars)
        self._fail_from = fail_from

    async def get_daily_bars(self, symbols: Sequence[str], start: date, end: date) -> Sequence[Bar]:
        if start >= self._fail_from:
            self.calls.append((tuple(symbols), start, end))
            raise _market_error_unavailable()
        return await super().get_daily_bars(symbols, start, end)


def _market_error_unavailable() -> ApiError:
    return ApiError(
        ErrorCode.INTERNAL_ERROR,
        detail="行情源暂时不可用",
        metadata={"market_failure": "unavailable"},
    )


# ── 纯函数：覆盖判定 ────────────────────────────────────────
def test_plan_fetch_all_missing() -> None:
    assert plan_fetch(
        [], start=date(2021, 10, 1), end=date(2021, 10, 31), today=TODAY, tail_refetch_days=5
    ) == [(date(2021, 10, 1), date(2021, 10, 31))]


def test_plan_fetch_fully_covered_past_range_has_no_gap() -> None:
    # 覆盖上界是 requested_end（2021-10-31 是周日，也视为已覆盖，不再重拉）。
    gaps = plan_fetch(
        [(date(2021, 8, 17), date(2021, 10, 31))],
        start=date(2021, 9, 17),
        end=date(2021, 10, 31),
        today=TODAY,
        tail_refetch_days=5,
    )
    assert gaps == []


def test_plan_fetch_consecutive_months_only_gap() -> None:
    gaps = plan_fetch(
        [(date(2021, 9, 17), date(2021, 10, 31))],
        start=date(2021, 10, 17),
        end=date(2021, 11, 30),
        today=TODAY,
        tail_refetch_days=5,
    )
    assert gaps == [(date(2021, 11, 1), date(2021, 11, 30))]


def test_plan_fetch_tail_always_refetched() -> None:
    gaps = plan_fetch(
        [(date(2026, 9, 1), TODAY)],
        start=date(2026, 9, 1),
        end=TODAY,
        today=TODAY,
        tail_refetch_days=5,
    )
    assert gaps == [(TODAY - timedelta(days=5), TODAY)]


def test_plan_fetch_merges_multiple_gaps_into_one_fetch() -> None:
    gaps = plan_fetch(
        [(date(2021, 9, 1), date(2021, 9, 30))],
        start=date(2021, 8, 1),
        end=date(2021, 10, 31),
        today=TODAY,
        tail_refetch_days=5,
    )
    assert gaps[0][0] == date(2021, 8, 1)
    assert gaps[-1][1] == date(2021, 10, 31)


# ── 缓存行为（真实 DB）─────────────────────────────────────
async def test_miss_then_hit_persists_bars_and_range(
    app_db: Database, cache_settings: Settings, clock: FrozenClock
) -> None:
    stub = StubMarketDataSource(
        {
            "000651": _bars(
                "000651", (date(2021, 10, 28), 10_000_000), (date(2021, 10, 29), 10_100_000)
            )
        }
    )
    cache = _cache(app_db, cache_settings, clock, stub)

    bars = await cache.get_daily_bars(["000651"], date(2021, 10, 1), date(2021, 10, 31))
    assert len(bars) == 2
    assert len(stub.calls) == 1

    pull_rows = await _pull_rows(app_db)
    assert len(pull_rows) == 1
    assert pull_rows[0].bar_count == 2
    assert pull_rows[0].range_start == date(2021, 10, 1)
    assert pull_rows[0].range_end == date(2021, 10, 31)  # 覆盖上界 = 请求 end
    assert pull_rows[0].data_end == date(2021, 10, 29)  # 上游最后交易日
    assert pull_rows[0].complete is True
    assert pull_rows[0].checksum
    assert len(await _daily_rows(app_db)) == 2

    # 已结束区间二次请求：零网络
    again = await cache.get_daily_bars(["000651"], date(2021, 10, 1), date(2021, 10, 31))
    assert len(again) == 2
    assert len(stub.calls) == 1
    assert cache.as_of == date(2021, 10, 29)


async def test_consecutive_months_fetches_only_gap(
    app_db: Database, cache_settings: Settings, clock: FrozenClock
) -> None:
    stub = StubMarketDataSource(
        {
            "000651": _bars(
                "000651",
                (date(2021, 10, 29), 10_000_000),
                (date(2021, 11, 30), 10_200_000),
            )
        }
    )
    cache = _cache(app_db, cache_settings, clock, stub)

    await cache.get_daily_bars(["000651"], date(2021, 9, 17), date(2021, 10, 31))
    await cache.get_daily_bars(["000651"], date(2021, 10, 17), date(2021, 11, 30))

    assert len(stub.calls) == 2
    assert stub.calls[1][1] == date(2021, 11, 1)  # 只拉缺口
    assert stub.calls[1][2] == date(2021, 11, 30)


async def test_tail_is_refetched_every_request(
    app_db: Database, cache_settings: Settings, clock: FrozenClock
) -> None:
    stub = StubMarketDataSource(
        {"000651": _bars("000651", (TODAY - timedelta(days=1), 10_000_000))}
    )
    cache = _cache(app_db, cache_settings, clock, stub)

    await cache.get_daily_bars(["000651"], date(2026, 10, 1), TODAY)
    await cache.get_daily_bars(["000651"], date(2026, 10, 1), TODAY)

    assert len(stub.calls) == 2
    assert stub.calls[1][1] == TODAY - timedelta(days=5)  # 尾部窗口每次重拉


async def test_negative_cache_uses_short_ttl(
    app_db: Database, cache_settings: Settings, clock: FrozenClock
) -> None:
    stub = StubMarketDataSource({})
    cache = _cache(app_db, cache_settings, clock, stub)

    assert await cache.get_daily_bars(["000651"], date(2021, 10, 1), date(2021, 10, 31)) == ()
    assert len(stub.calls) == 1
    pull_rows = await _pull_rows(app_db)
    assert pull_rows[0].bar_count == 0
    assert pull_rows[0].data_end is None

    # 负缓存 TTL 内不重拉
    assert await cache.get_daily_bars(["000651"], date(2021, 10, 1), date(2021, 10, 31)) == ()
    assert len(stub.calls) == 1

    # 过期后重拉
    clock.advance(days=2)
    assert await cache.get_daily_bars(["000651"], date(2021, 10, 1), date(2021, 10, 31)) == ()
    assert len(stub.calls) == 2


async def test_store_is_idempotent_on_conflict(
    app_db: Database, cache_settings: Settings, clock: FrozenClock
) -> None:
    stub = StubMarketDataSource({})
    cache = _cache(app_db, cache_settings, clock, stub)
    rows = [(date(2021, 10, 28), 10_000_000, 0), (date(2021, 10, 29), 10_100_000, 1_000_000)]

    await cache._store("000651", date(2021, 10, 1), date(2021, 10, 31), rows, date(2021, 10, 29))
    await cache._store("000651", date(2021, 10, 1), date(2021, 10, 31), rows, date(2021, 10, 29))

    assert len(await _pull_rows(app_db)) == 1
    assert len(await _daily_rows(app_db)) == 2


async def test_concurrent_duplicate_requests_do_not_error(
    app_db: Database, cache_settings: Settings, clock: FrozenClock
) -> None:
    stub = StubMarketDataSource(
        {"000651": _bars("000651", (date(2021, 10, 29), 10_000_000))}, delay=0.05
    )
    cache = _cache(app_db, cache_settings, clock, stub)

    results = await asyncio.gather(
        cache.get_daily_bars(["000651"], date(2021, 10, 1), date(2021, 10, 31)),
        cache.get_daily_bars(["000651"], date(2021, 10, 1), date(2021, 10, 31)),
    )
    assert all(len(bars) == 1 for bars in results)
    assert len(await _pull_rows(app_db)) == 1


async def test_unsupported_symbol_fails_before_network(
    app_db: Database, cache_settings: Settings, clock: FrozenClock
) -> None:
    stub = StubMarketDataSource({})
    cache = _cache(app_db, cache_settings, clock, stub)
    with pytest.raises(ApiError) as caught:
        await cache.get_daily_bars(
            ["830799"], date(2021, 10, 1), date(2021, 10, 31)
        )  # 北交所，不支持
    assert caught.value.code is ErrorCode.NOT_FOUND
    assert stub.calls == []


async def test_latest_quotes_reads_through_cache(
    app_db: Database, cache_settings: Settings, clock: FrozenClock
) -> None:
    stub = StubMarketDataSource(
        {"000651": _bars("000651", (TODAY - timedelta(days=1), 10_000_000))}
    )
    cache = _cache(app_db, cache_settings, clock, stub)
    quotes = await cache.get_latest_quotes(["000651"])
    assert len(quotes) == 1
    assert quotes[0].as_of == TODAY - timedelta(days=1)

    assert isinstance(cache, MarketDataSource)
    assert cache.capabilities.mode == "live"
    assert cache.provenance == "stub:market#cache"


# ── 事故回归：缺口拉取失败不得丢弃缓存（2026-10 退市股 600077 全量阻断）──
async def test_gap_fetch_failure_falls_back_to_cached_bars(
    app_db: Database, cache_settings: Settings, clock: FrozenClock
) -> None:
    """退市股场景：首次全区间拉取成功（数据止于退市日）；此后缺口 [退市日+1, 今天]
    永久拉取失败。缓存必须继续供给已有 bar，而不是让整个标的全量阻断。"""
    delisted_bars = _bars(
        "600077", (date(2021, 10, 28), 10_000_000), (date(2021, 10, 29), 10_100_000)
    )
    stub = FailingGapMarketDataSource({"600077": delisted_bars}, fail_from=date(2021, 10, 30))
    cache = _cache(app_db, cache_settings, clock, stub)

    # 首次构建：全区间拉取成功（上游返回止于退市日的数据）。
    first = await cache.get_daily_bars(["600077"], date(2021, 10, 1), TODAY)
    assert len(first) == 2
    assert len(stub.calls) == 1

    # 二次构建：缺口 [2021-10-30, TODAY] 拉取失败 → 降级复用缓存，不抛错。
    again = await cache.get_daily_bars(["600077"], date(2021, 10, 1), TODAY)
    assert len(again) == 2
    assert [(bar.trade_date, bar.close_units) for bar in again] == [
        (date(2021, 10, 28), 10_000_000),
        (date(2021, 10, 29), 10_100_000),
    ]
    assert len(stub.calls) == 2
    # 失败缺口不写 pull_range：下次构建仍会重试该缺口。
    pull_rows = await _pull_rows(app_db)
    assert len(pull_rows) == 1
    assert pull_rows[0].range_end == date(2021, 10, 29)
    assert pull_rows[0].complete is False


async def test_gap_fetch_failure_without_cached_bars_raises(
    app_db: Database, cache_settings: Settings, clock: FrozenClock
) -> None:
    """缓存为空时缺口失败仍须抛错：调用方需要据此记录失败类别（unavailable）。"""
    stub = FailingGapMarketDataSource({}, fail_from=date(2021, 10, 1))
    cache = _cache(app_db, cache_settings, clock, stub)
    with pytest.raises(ApiError) as caught:
        await cache.get_daily_bars(["600077"], date(2021, 10, 1), TODAY)
    assert caught.value.metadata["market_failure"] == "unavailable"
    assert len(stub.calls) == 1


# ── 只读缓存 + 收盘后显式同步（2026-10-30 方案）────────────────
async def test_read_only_get_daily_bars_never_calls_inner(
    app_db: Database, read_only_settings: Settings, clock: FrozenClock
) -> None:
    inner = StubMarketDataSource(
        {"000651": _bars("000651", (date(2021, 10, 5), 100), (date(2021, 10, 6), 101))}
    )
    cache = _cache(app_db, read_only_settings, clock, inner)
    bars = await cache.get_daily_bars(["000651"], date(2021, 10, 1), date(2021, 10, 31))
    assert bars == ()
    assert inner.calls == []  # 读路径绝不触发第三方


async def test_sync_after_close_fetches_then_reuses_cache(
    app_db: Database, read_only_settings: Settings
) -> None:
    clock = FrozenClock("2026-10-23T17:00:00+08:00")
    inner = StubMarketDataSource(
        {
            "000651": _bars(
                "000651",
                (date(2026, 10, 21), 100),
                (date(2026, 10, 22), 101),
                (date(2026, 10, 23), 102),
            )
        }
    )
    cache = _cache(app_db, read_only_settings, clock, inner)

    bars, failed = await cache.sync_daily_bars(["000651"], date(2026, 10, 20), TODAY)
    assert failed == ()
    assert bars == 3
    assert inner.calls  # 第一次是显式同步，允许联网
    fetched_ranges = [(start, end) for _symbols, start, end in inner.calls]
    assert fetched_ranges[-1][1] == TODAY  # 收盘后可以同步当天

    inner.calls.clear()
    again, _ = await cache.sync_daily_bars(["000651"], date(2026, 10, 20), TODAY)
    assert again == 3
    assert inner.calls == []  # 本地已覆盖 → 不再请求第三方

    cached = await cache.get_daily_bars(["000651"], date(2026, 10, 20), TODAY)
    assert [bar.trade_date for bar in cached] == [
        date(2026, 10, 21),
        date(2026, 10, 22),
        date(2026, 10, 23),
    ]


async def test_sync_skip_up_to_date_symbol_without_pull_range(
    app_db: Database, read_only_settings: Settings, owner_engine: AsyncEngine
) -> None:
    """增量同步：本地最新 bar 已到可拉取日 → 直接跳过，不发任何请求。

    即使 `market.pull_range` 无覆盖（历史缺口未知），也只按「最新行情是否已到当日」
    判定，符合 `make sync-market` 的增量语义。
    """
    clock = FrozenClock("2026-10-23T17:00:00+08:00")
    inner = StubMarketDataSource({"000651": _bars("000651", (TODAY, 102))})
    cache = _cache(app_db, read_only_settings, clock, inner)
    async with owner_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO market.daily_bar "
                "(symbol, adjust, trade_date, close_units, return_units, source, pulled_at) "
                "VALUES ('000651', '', :trade_date, 102000000, 0, 'test', now())"
            ),
            {"trade_date": TODAY},
        )

    bars, failed = await cache.sync_daily_bars(
        ["000651"], date(2026, 10, 20), TODAY, skip_up_to_date=True
    )
    assert (bars, failed) == (1, ())
    assert inner.calls == []


async def test_sync_before_close_excludes_today(
    app_db: Database, read_only_settings: Settings
) -> None:
    clock = FrozenClock("2026-10-23T09:00:00+08:00")
    inner = StubMarketDataSource(
        {
            "000651": _bars(
                "000651",
                (date(2026, 10, 22), 101),
                (date(2026, 10, 23), 102),
            )
        }
    )
    cache = _cache(app_db, read_only_settings, clock, inner)
    bars, failed = await cache.sync_daily_bars(["000651"], date(2026, 10, 20), TODAY)
    assert failed == ()
    assert bars == 1
    assert inner.calls
    assert all(end <= date(2026, 10, 22) for _symbols, _start, end in inner.calls)
    assert [
        bar.trade_date for bar in await cache.get_daily_bars(["000651"], date(2026, 10, 20), TODAY)
    ] == [date(2026, 10, 22)]


async def test_sync_empty_current_day_retries_next_run(
    app_db: Database, read_only_settings: Settings
) -> None:
    """当天空结果不永久固化：上游晚发布时下一次 sync 仍会重试当天。"""
    clock = FrozenClock("2026-10-23T17:00:00+08:00")
    inner = StubMarketDataSource({})
    cache = _cache(app_db, read_only_settings, clock, inner)

    bars, failed = await cache.sync_daily_bars(["000651"], date(2026, 10, 20), TODAY)
    assert (bars, failed) == (0, ())
    assert len(inner.calls) == 1

    inner.calls.clear()
    await cache.sync_daily_bars(["000651"], date(2026, 10, 20), TODAY)
    assert len(inner.calls) == 1
    assert inner.calls[0][2] == TODAY


# ── 同步层：跨进程单飞锁 + 自动重试 + 通知（2026-11-29）─────


class FlakyMarketDataSource(StubMarketDataSource):
    """前 `fail_times` 次调用抛「行情源不可用」，之后正常返回。"""

    def __init__(self, bars: dict[str, list[Bar]], *, fail_times: int) -> None:
        super().__init__(bars)
        self._fail_times = fail_times

    async def get_daily_bars(self, symbols: Sequence[str], start: date, end: date) -> Sequence[Bar]:
        if self._fail_times > 0:
            self._fail_times -= 1
            self.calls.append((tuple(symbols), start, end))
            raise _market_error_unavailable()
        return await super().get_daily_bars(symbols, start, end)


async def test_sync_retries_transient_failure_then_succeeds(
    app_db: Database, read_only_settings: Settings
) -> None:
    """瞬时故障自动重试：前 2 次失败、第 3 次成功 → 标的最终同步成功。"""
    clock = FrozenClock("2026-10-23T17:00:00+08:00")
    settings = read_only_settings.model_copy(update={"market_live_retry_backoff_seconds": 0.0})
    inner = FlakyMarketDataSource(
        {"000651": _bars("000651", (TODAY, 102))}, fail_times=SYNC_ATTEMPTS - 1
    )
    cache = _cache(app_db, settings, clock, inner)

    bars, failed = await cache.sync_daily_bars(["000651"], date(2026, 10, 20), TODAY)
    assert failed == ()
    assert bars == 1
    assert len(inner.calls) == SYNC_ATTEMPTS  # 恰好用满重试次数


async def test_sync_marks_failed_after_retries_exhausted(
    app_db: Database, read_only_settings: Settings
) -> None:
    """重试耗尽 → 该标的记入 failed，不抛异常、不影响整批。"""
    clock = FrozenClock("2026-10-23T17:00:00+08:00")
    settings = read_only_settings.model_copy(update={"market_live_retry_backoff_seconds": 0.0})
    inner = FlakyMarketDataSource({"000651": _bars("000651", (TODAY, 102))}, fail_times=99)
    cache = _cache(app_db, settings, clock, inner)

    bars, failed = await cache.sync_daily_bars(["000651"], date(2026, 10, 20), TODAY)
    assert (bars, failed) == (0, ("000651",))
    assert len(inner.calls) == SYNC_ATTEMPTS


async def test_sync_skips_symbol_locked_by_peer(
    app_db: Database, read_only_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """别的进程已持锁在拉同一标的 → 本次直接跳过（不重复请求上游）。"""
    monkeypatch.setattr(market_live, "SYNC_LOCK_TIMEOUT_SECONDS", 1)
    clock = FrozenClock("2026-10-23T17:00:00+08:00")
    inner = StubMarketDataSource({"000651": _bars("000651", (TODAY, 102))})
    cache = _cache(app_db, read_only_settings, clock, inner)
    key = market_live.advisory_key(f"{SYNC_NOTIFY_CHANNEL}:000651")

    async with app_db.session(begin=True) as holder:
        await holder.execute(text("select pg_advisory_lock(:k)"), {"k": key})
        try:
            bars, failed = await cache.sync_daily_bars(["000651"], date(2026, 10, 20), TODAY)
        finally:
            await holder.execute(text("select pg_advisory_unlock(:k)"), {"k": key})

    assert (bars, failed) == (0, ())
    assert inner.calls == []  # 等锁超时后放弃，绝不重复拉取


async def test_sync_second_process_reuses_peer_result(
    app_db: Database, read_only_settings: Settings
) -> None:
    """抢到锁后重新判定缺口：对方已补齐 → 不再请求上游（单飞复用结果）。"""
    clock = FrozenClock("2026-10-23T17:00:00+08:00")
    inner = StubMarketDataSource({"000651": _bars("000651", (TODAY, 102))})
    cache = _cache(app_db, read_only_settings, clock, inner)

    first, _ = await cache.sync_daily_bars(["000651"], date(2026, 10, 20), TODAY)
    inner.calls.clear()
    second, _ = await cache.sync_daily_bars(["000651"], date(2026, 10, 20), TODAY)
    assert first == second == 1
    assert inner.calls == []
