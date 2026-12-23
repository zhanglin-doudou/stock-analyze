"""`benchmark_summary`：期间基准涨跌幅/最大回撤（只读、缺数据不猜）。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from stock_contracts.clock import FrozenClock
from stock_platform.ports import Bar
from stock_review.application.benchmark import BenchmarkRef
from stock_review.application.chat import benchmark_summary as module
from stock_review.application.chat._common import ToolContext

pytestmark = pytest.mark.no_db


def _ctx(market_data: Any) -> ToolContext:
    return ToolContext(
        session=None,  # type: ignore[arg-type]
        user_id=uuid.uuid4(),
        clock=FrozenClock(datetime(2026, 7, 2, 10, 0, tzinfo=UTC)),
        market_data=market_data,  # type: ignore[arg-type]
        sector_data=None,  # type: ignore[arg-type]
        settings=SimpleNamespace(),  # type: ignore[arg-type]
    )


@dataclass
class _Market:
    bars: tuple[Bar, ...]

    async def get_benchmark_bars(self, symbols, start, end):  # type: ignore[no-untyped-def]
        wanted = set(symbols)
        return tuple(
            bar for bar in self.bars if bar.symbol in wanted and start <= bar.trade_date <= end
        )


def _bar(day: date, close_units: int) -> Bar:
    return Bar(symbol="idx:000300", trade_date=day, close_units=close_units, return_units=0)


def _ref(*, status: str = "ok") -> BenchmarkRef:
    return BenchmarkRef(
        benchmark_id="idx:000300",
        display_name="沪深300",
        kind="index",
        return_basis="price",
        price_precision=2,
        status=status,
        source="default",
        bar_symbol="idx:000300",
    )


def _patch_ref(monkeypatch: pytest.MonkeyPatch, ref: BenchmarkRef) -> None:
    async def _resolve(session, user_id, requested=None, **kwargs):  # type: ignore[no-untyped-def]
        return ref

    monkeypatch.setattr(module, "resolve_benchmark", _resolve)


async def test_period_return_and_drawdown(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_ref(monkeypatch, _ref())
    market = _Market(
        bars=(
            _bar(date(2026, 5, 29), 100_000_000),  # 期初（期间前最后一个交易日）
            _bar(date(2026, 6, 1), 110_000_000),
            _bar(date(2026, 6, 2), 105_000_000),
            _bar(date(2026, 6, 30), 115_000_000),
        )
    )
    result = await module.run(_ctx(market), {"period": "2026-06"}, prefix="c1_")

    assert result.status.value == "ok"
    data = result.data
    assert data["begin_as_of"] == "2026-05-29"
    assert data["end_as_of"] == "2026-06-30"
    assert data["period_return_pct"] == "15.00%"
    assert data["max_drawdown_pct"] == "4.55%"
    assert data["max_drawdown_peak_date"] == "2026-06-01"
    assert data["max_drawdown_trough_date"] == "2026-06-02"
    assert data["trading_days"] == 3
    assert data["benchmark_id"] == "idx:000300"
    assert data["missing"] == []


async def test_unavailable_benchmark_returns_null_with_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_ref(monkeypatch, _ref(status="unavailable"))
    result = await module.run(_ctx(_Market(bars=())), {"period": "2026-06"}, prefix="c1_")

    assert result.status.value == "degraded"
    assert result.data["period_return_pct"] is None
    assert result.data["max_drawdown_pct"] is None
    assert [item["code"] for item in result.data["missing"]] == ["BENCHMARK_UNAVAILABLE"]


async def test_no_bars_reports_no_data(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_ref(monkeypatch, _ref())
    result = await module.run(_ctx(_Market(bars=())), {"period": "2026-06"}, prefix="c1_")

    assert result.status.value == "degraded"
    assert result.data["period_return_pct"] is None
    assert [item["code"] for item in result.data["missing"]] == ["BENCHMARK_NO_DATA"]


async def test_missing_begin_bar_blocks_return(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_ref(monkeypatch, _ref())
    market = _Market(
        bars=(
            _bar(date(2026, 6, 1), 110_000_000),
            _bar(date(2026, 6, 30), 115_000_000),
        )
    )
    result = await module.run(_ctx(market), {"period": "2026-06"}, prefix="c1_")

    assert result.data["period_return_pct"] is None
    assert [item["code"] for item in result.data["missing"]] == ["BENCHMARK_BEGIN_MISSING"]


# ── symbol 模式：只读本地缓存，不联网、不解析用户基准 ─────────────────────


class _ExplodingMarket:
    """symbol 模式一旦调用行情端口就失败（证明没有触发取数）。"""

    async def get_benchmark_bars(self, symbols, start, end):  # type: ignore[no-untyped-def]
        raise AssertionError("symbol 模式不应触发行情获取")


def _exploding_resolve(*args, **kwargs):  # type: ignore[no-untyped-def]
    raise AssertionError("symbol 模式不应解析用户基准")


async def test_symbol_mode_uses_cached_bars_only(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def _load(session, symbol, start, end):  # type: ignore[no-untyped-def]
        seen.update({"symbol": symbol, "start": start, "end": end})
        return [
            _bar(date(2026, 5, 29), 100_000_000),
            _bar(date(2026, 6, 1), 110_000_000),
            _bar(date(2026, 6, 2), 105_000_000),
            _bar(date(2026, 6, 30), 115_000_000),
        ]

    monkeypatch.setattr(module, "_load_cached_bars", _load)
    monkeypatch.setattr(module, "resolve_benchmark", _exploding_resolve)

    result = await module.run(
        _ctx(_ExplodingMarket()), {"period": "2026-06", "symbol": " idx:000300 "}, prefix="c1_"
    )

    assert result.status.value == "ok"
    assert seen["symbol"] == "idx:000300"
    assert result.data["symbol"] == "idx:000300"
    assert result.data["source"] == "explicit"
    assert result.data["period_return_pct"] == "15.00%"
    assert result.data["max_drawdown_pct"] == "4.55%"
    assert result.citations and result.citations[0].source_endpoint == "market.daily_bar"


async def test_symbol_mode_without_cache_reports_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _load(session, symbol, start, end):  # type: ignore[no-untyped-def]
        return []

    async def _no_history(session, symbol):  # type: ignore[no-untyped-def]
        return None

    monkeypatch.setattr(module, "_load_cached_bars", _load)
    monkeypatch.setattr(module, "_last_cached_date", _no_history)
    result = await module.run(
        _ctx(_ExplodingMarket()), {"period": "2026-06", "symbol": "etf:510300"}, prefix="c1_"
    )

    assert result.status.value == "degraded"
    assert result.data["period_return_pct"] is None
    assert [item["code"] for item in result.data["missing"]] == ["SYMBOL_NO_CACHED_BARS"]


# ── 边界：已退市 600077（本地缓存只到退市日，当期无行情） ──────────────────


async def test_delisted_symbol_returns_friendly_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _load(session, symbol, start, end):  # type: ignore[no-untyped-def]
        return [
            _bar(date(2023, 6, 20), 100_000_000),
            _bar(date(2023, 6, 21), 90_000_000),
        ]

    monkeypatch.setattr(module, "_load_cached_bars", _load)

    result = await module.run(
        _ctx(_ExplodingMarket()), {"period": "2026-06", "symbol": "600077"}, prefix="c1_"
    )

    assert result.status.value == "degraded"
    assert result.error_code is None
    assert result.data["period_return_pct"] is None
    assert result.data["benchmark_status"] == "delisted"
    assert result.data["data_as_of"] == "2023-06-21"
    item = result.data["missing"][0]
    assert item["code"] == "SYMBOL_DELISTED"
    assert "2023-06-21" in item["reason"]
    assert "退市" in item["reason"]
    assert "系统错误" not in item["reason"]
    assert item["what_to_do"].startswith("无需重试")


async def test_delisted_benchmark_blocks_before_market_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_ref(monkeypatch, _ref(status="delisted"))
    result = await module.run(
        _ctx(_ExplodingMarket()), {"period": "2026-06", "benchmark": "stock:600077"}, prefix="c1_"
    )

    assert result.status.value == "degraded"
    assert result.data["benchmark_status"] == "delisted"
    item = result.data["missing"][0]
    assert item["code"] == "BENCHMARK_DELISTED"
    assert "已退市" in item["reason"]
