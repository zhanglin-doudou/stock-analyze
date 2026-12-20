"""用户基准解析（唯一入口，设计 v1.3 §5/§8.1）。

**铁律**：任何消费方都不得把无法解析或缺失行情的用户基准静默替换成 `hs300_tr`。
- 未设置（无 user_setting 行）→ 系统默认 `DEFAULT_USER_BENCHMARK_ID`，`source=default`；
- 已设置 → 原样解析，解析失败 → `status=not_found`（成功写入后只有恢复默认才能改变）；
- 行情缺失/陈旧 → `status=unavailable/stale`，由 API 顶层 `degraded=true` 暴露。

本模块只读目录与设置；不写任何表。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.benchmark import (
    CALENDAR_STALE_TD,
    DEFAULT_USER_BENCHMARK_ID,
    L3_COVERAGE_MIN_PCT,
    L3_FRESH_TOLERANCE_TD,
    L3_WINDOW_DEFAULT,
    LEGACY_BENCHMARKS,
    bar_symbol_for,
)
from stock_contracts.clock import Clock, SystemClock
from stock_contracts.errors import ApiError, ErrorCode
from stock_core.preferences import resolve as resolve_preferences
from stock_platform.benchmark_catalog import catalog_health
from stock_platform.market_models import Instrument
from stock_platform.ports import MarketDataSource
from stock_platform.repositories.instruments import InstrumentRepository
from stock_platform.repositories.users import UserSettingRepository

from stock_review.models import AssetDaily

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_DEFAULT_DATA_READY = "16:30"
_DATASET_BY_KIND = {
    "index": "catalog_index",
    "etf": "catalog_etf",
    "stock": "catalog_stock",
}


async def catalog_status_for_kind(session: AsyncSession, kind: str) -> str:
    health = await catalog_health(session)
    return health.status_by_dataset.get(_DATASET_BY_KIND.get(kind, ""), "catalog_missing")


def _ready_minutes(value: object) -> tuple[int, int]:
    if isinstance(value, str) and len(value) == 5 and value[2] == ":":
        try:
            hour, minute = int(value[:2]), int(value[3:])
        except ValueError:
            return 16, 30
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return hour, minute
    return 16, 30


def fresh_anchor(clock: Clock, data_ready_after: str = _DEFAULT_DATA_READY) -> date:
    """最近已完成交易日锚点（按用户 `data_ready_after`，周末顺延）。

    16:30 只是默认；用户改成 18:00 时，18:00 前仍锚到上一交易日。
    """
    now = clock.now().astimezone(_SHANGHAI)
    anchor = now.date()
    if (now.hour, now.minute) < _ready_minutes(data_ready_after):
        anchor -= timedelta(days=1)
    while anchor.weekday() >= 5:
        anchor -= timedelta(days=1)
    return anchor


@dataclass(frozen=True, slots=True)
class BenchmarkRef:
    """统一基准引用（设置页 / 搜索 / 净值 / 看板共用）。"""

    benchmark_id: str
    display_name: str | None
    kind: str | None
    return_basis: str | None
    price_precision: int | None
    status: str
    source: str
    bar_symbol: str
    code: str | None = None
    is_proxy: bool = False
    last_available_date: date | None = None
    unavailable_reason: str | None = None
    coverage_pct: int | None = None
    window: int = L3_WINDOW_DEFAULT

    @property
    def available(self) -> bool:
        return self.status == "ok"


def _legacy_ref(benchmark_id: str, *, source: str, window: int) -> BenchmarkRef:
    kind, code, bar_symbol, name, return_basis = LEGACY_BENCHMARKS[benchmark_id]
    return BenchmarkRef(
        benchmark_id=benchmark_id,
        display_name=name,
        kind=kind,
        return_basis=return_basis,
        price_precision=2,
        status="ok",
        source=source,
        bar_symbol=bar_symbol,
        code=code,
        is_proxy=True,
        window=window,
    )


def _ref_from_instrument(
    instrument: Instrument, *, source: str, window: int, catalog_status: str
) -> BenchmarkRef:
    status = "ok"
    reason: str | None = None
    if not instrument.is_active:
        status, reason = "delisted", "delisted"
    elif catalog_status == "catalog_missing" and instrument.source == "akshare":
        status, reason = "catalog_missing", "catalog_missing"
    return BenchmarkRef(
        benchmark_id=instrument.instrument_id,
        display_name=instrument.name,
        kind=instrument.kind,
        return_basis=instrument.return_basis,
        price_precision=instrument.price_precision,
        status=status,
        source=source,
        bar_symbol=instrument.bar_symbol,
        code=instrument.code,
        is_proxy=instrument.return_basis == "price_proxy",
        unavailable_reason=reason,
        window=window,
    )


async def _load_asset_dates(session: AsyncSession, user_id: uuid.UUID, window: int) -> list[date]:
    from sqlalchemy import select

    rows = await session.scalars(
        select(AssetDaily.trade_date)
        .where(AssetDaily.user_id == user_id)
        .order_by(AssetDaily.trade_date.desc())
        .limit(max(window, 1))
    )
    return sorted(rows)


def _effective_window(window: int, asset_dates: list[date]) -> tuple[int, list[date]]:
    """短账户：`window<=20` 用全部资产行；否则取最近 `window` 个资产行。"""
    if window <= 20:
        return len(asset_dates), asset_dates
    return window, asset_dates[-window:]


def _coverage(asset_dates: list[date], bar_dates: set[date]) -> int | None:
    if not asset_dates:
        return None
    hits = sum(1 for day in asset_dates if day in bar_dates)
    return (hits * 100 + len(asset_dates) // 2) // len(asset_dates)


async def resolve_benchmark(
    session: AsyncSession,
    user_id: uuid.UUID,
    requested: str | None = None,
    *,
    window: int = L3_WINDOW_DEFAULT,
    market_data: MarketDataSource | None = None,
    clock: Clock | None = None,
    with_coverage: bool = False,
) -> BenchmarkRef:
    """解析基准并计算可用性/新鲜度/覆盖（不回退、不写库）。"""
    clock = clock or SystemClock()
    setting = await UserSettingRepository(session).get_for_read(user_id)
    if requested is not None:
        benchmark_id = requested
        source = "explicit"
    elif setting is not None and setting.benchmark_id:
        benchmark_id = setting.benchmark_id
        # 恢复默认后仍保留行与 id，但来源必须是 default（AC-18）。
        source = "user" if setting.benchmark_source == "user" else "default"
    else:
        benchmark_id = DEFAULT_USER_BENCHMARK_ID
        source = "default"

    repo = InstrumentRepository(session)
    instrument = await repo.get(benchmark_id)
    if instrument is None:
        if benchmark_id in LEGACY_BENCHMARKS:
            ref = _legacy_ref(benchmark_id, source=source, window=window)
        else:
            return BenchmarkRef(
                benchmark_id=benchmark_id,
                display_name=None,
                kind=None,
                return_basis=None,
                price_precision=None,
                status="not_found",
                source=source,
                bar_symbol=bar_symbol_for(benchmark_id),
                unavailable_reason="not_found",
                window=window,
            )
    else:
        catalog_status = await catalog_status_for_kind(session, instrument.kind)
        ref = _ref_from_instrument(
            instrument, source=source, window=window, catalog_status=catalog_status
        )

    if market_data is None or ref.status != "ok":
        return ref
    data_ready_after = _DEFAULT_DATA_READY
    if setting is not None:
        effective = resolve_preferences({"market_session_prefs": setting.market_session_prefs})
        data_ready_after = str(
            effective.market_sessions.get("data_ready_after", _DEFAULT_DATA_READY)
        )
    return await _apply_market_status(
        session,
        user_id,
        ref,
        market_data=market_data,
        clock=clock,
        window=window,
        with_coverage=with_coverage,
        data_ready_after=data_ready_after,
    )


async def _apply_market_status(
    session: AsyncSession,
    user_id: uuid.UUID,
    ref: BenchmarkRef,
    *,
    market_data: MarketDataSource,
    clock: Clock,
    window: int,
    with_coverage: bool,
    data_ready_after: str,
) -> BenchmarkRef:
    today = clock.today()
    if with_coverage:
        asset_dates = await _load_asset_dates(session, user_id, window)
        effective_window, window_dates = _effective_window(window, asset_dates)
    else:
        effective_window, window_dates = window, []
    lookback_days = max(effective_window * 3, CALENDAR_STALE_TD * 3, 30)
    start = today - timedelta(days=lookback_days)
    bars = await market_data.get_benchmark_bars([ref.bar_symbol], start, today)
    bar_dates = {bar.trade_date for bar in bars}
    last_bar = max(bar_dates) if bar_dates else None
    coverage_pct = _coverage(window_dates, bar_dates) if with_coverage else None

    status = ref.status
    reason = ref.unavailable_reason
    anchor = fresh_anchor(clock, data_ready_after)
    if last_bar is None:
        status, reason = "unavailable", "no_market_data"
    elif ref.kind == "index" and ref.return_basis == "price_proxy":
        # 历史别名是价格代理，描述性可用，不因陈旧直接改 status（仅 warning）。
        pass
    elif _is_stale(last_bar, anchor):
        status, reason = "stale", "stale_data"
    return BenchmarkRef(
        benchmark_id=ref.benchmark_id,
        display_name=ref.display_name,
        kind=ref.kind,
        return_basis=ref.return_basis,
        price_precision=ref.price_precision,
        status=status,
        source=ref.source,
        bar_symbol=ref.bar_symbol,
        code=ref.code,
        is_proxy=ref.is_proxy,
        last_available_date=last_bar,
        unavailable_reason=reason,
        coverage_pct=coverage_pct,
        window=effective_window,
    )


def _is_stale(last_bar: date, today: date) -> bool:
    # 以「最近已完成交易日」的近似口径：今天及往前 5 个自然日之外的更早行情视为陈旧。
    return last_bar < today - timedelta(days=L3_FRESH_TOLERANCE_TD)


def assert_benchmark_writable(ref: BenchmarkRef) -> None:
    """PUT 前置校验：不可解析/不可用/覆盖不足时抛 422。"""
    if ref.status == "not_found":
        raise ApiError(ErrorCode.UNKNOWN_BENCHMARK, detail=f"未知基准：{ref.benchmark_id}")
    if ref.status in {"unavailable", "catalog_missing"}:
        raise ApiError(
            ErrorCode.BENCHMARK_DATA_UNAVAILABLE,
            detail=f"基准 {ref.benchmark_id} 暂无可用行情",
        )
    if ref.coverage_pct is not None and ref.coverage_pct < L3_COVERAGE_MIN_PCT:
        raise ApiError(
            ErrorCode.BENCHMARK_L3_INSUFFICIENT_HISTORY,
            detail=f"基准覆盖率 {ref.coverage_pct}% 低于 {L3_COVERAGE_MIN_PCT}%",
        )


__all__ = [
    "BenchmarkRef",
    "assert_benchmark_writable",
    "fresh_anchor",
    "resolve_benchmark",
]
