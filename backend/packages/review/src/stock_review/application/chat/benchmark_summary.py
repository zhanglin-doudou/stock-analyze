"""`benchmark_summary`：某期基准/指定 symbol 的区间涨跌幅与最大回撤。

口径：
- 缺省基准来自 `resolve_benchmark`（用户设置或显式请求，**不静默回退默认**）；
- 传 `symbol` 时只读本地行情缓存 `market.daily_bar`（`adjust=""`），**不联网取数、不写任何表**；
- 期初 = 期间开始日之前最后一个可用交易日，期末 = `min(period_end, today)` 之前最后一个；
  与 `nav_summary` 的「期初基准点落在区间首日」同口径，避免漏掉首日涨跌；
- 涨跌幅与回撤全部由收盘序列推导（`Bar.return_units` 同源），缺行情时返回 null + `missing[]`，
  绝不用 0 冒充；不计算超额，超额对比由组合侧工具（`nav_summary`）承担。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.benchmark import bar_symbol_for, typed_kind
from stock_contracts.chat.dto import MissingEntry, ToolResult
from stock_contracts.chat.enums import ToolName
from stock_core.stats.drawdown import drawdown_family
from stock_platform.market_models import DailyBar
from stock_platform.ports import Bar

from stock_review.application.benchmark import BenchmarkRef, resolve_benchmark
from stock_review.metrics.context import Period

from ._common import ToolContext, iso, make_citation, ok, pct, period_of

#: 基准不可用状态 → `missing[]` 码；`stale` 只影响新鲜度，不阻断历史期间计算。
_BLOCKING_STATUS = {
    "not_found": "BENCHMARK_NOT_FOUND",
    "unavailable": "BENCHMARK_UNAVAILABLE",
    "catalog_missing": "BENCHMARK_CATALOG_MISSING",
    "delisted": "BENCHMARK_DELISTED",
}

#: 期初基准回看窗口：覆盖春节等最长休市，确保期间首日前有收盘。
_LOOKBACK_DAYS = 45

_WHAT_TO_DO = "在设置页选择可用基准，或先同步基准行情后重试。"

#: 行情缓存只使用不复权序列（与 metrics/看板同源）。
_CACHED_ADJUST = ""


def _ratio_between(end_units: int, base_units: int) -> int:
    """收盘价比 → scale=8 比率；整数/Decimal 计算，禁止 float。"""
    ratio = Decimal(end_units) / Decimal(base_units) - Decimal(1)
    return int(ratio.scaleb(8).to_integral_value(rounding=ROUND_HALF_UP))


def _close_returns(closes: list[int]) -> list[int]:
    """相邻收盘价 → scale=8 日收益（首根为起点，不产出收益）。"""
    return [_ratio_between(closes[index], closes[index - 1]) for index in range(1, len(closes))]


def _missing(code: str, message: str, what_to_do: str = _WHAT_TO_DO) -> MissingEntry:
    return MissingEntry(code=code, message=message, what_to_do=what_to_do)


def _blocked_missing(ref: BenchmarkRef) -> MissingEntry:
    code = _BLOCKING_STATUS.get(ref.status, "BENCHMARK_UNAVAILABLE")
    reason = ref.unavailable_reason or ref.status
    if ref.status == "delisted":
        return _missing(
            code,
            f"基准 {ref.benchmark_id} 已退市，不再产生新行情，本期无法给出涨跌与回撤。",
            "换用其他基准（设置页）可继续对比；查看该标的历史区间请改用 symbol 模式。",
        )
    if ref.status == "not_found":
        return _missing(
            code,
            f"没有找到基准 {ref.benchmark_id}，可能已退市、未收录或代码格式不对。",
            "改用 symbol 模式（如 stock:600077）查本地缓存行情；或在设置页选择有效基准。",
        )
    return _missing(
        code,
        f"基准 {ref.benchmark_id} 当前不可用（{reason}）。",
    )


def _empty_data(
    *,
    period_label: str,
    period_start: date,
    period_end: date,
    effective_end: date,
    ref: BenchmarkRef,
    missing: list[MissingEntry],
    benchmark_status: str | None = None,
    data_as_of: date | None = None,
) -> dict[str, Any]:
    return {
        "period": period_label,
        "period_start": iso(period_start),
        "period_end": iso(period_end),
        "effective_end": iso(effective_end),
        "symbol": ref.bar_symbol,
        "benchmark_id": ref.benchmark_id,
        "benchmark_name": ref.display_name,
        "benchmark_status": benchmark_status or ref.status,
        "source": ref.source,
        "return_basis": ref.return_basis,
        "begin_as_of": None,
        "end_as_of": None,
        "period_return_pct": None,
        "max_drawdown_pct": None,
        "max_drawdown_peak_date": None,
        "max_drawdown_trough_date": None,
        "trading_days": 0,
        "data_as_of": iso(data_as_of),
        "missing": _missing_payload(missing),
    }


def _empty_result(
    *,
    period: Period,
    effective_end: date,
    ref: BenchmarkRef,
    missing: list[MissingEntry],
    data_as_of: date | None = None,
    benchmark_status: str | None = None,
) -> ToolResult:
    return ok(
        ToolName.BENCHMARK_SUMMARY,
        data=_empty_data(
            period_label=period.label,
            period_start=period.start,
            period_end=period.end,
            effective_end=effective_end,
            ref=ref,
            missing=missing,
            benchmark_status=benchmark_status,
            data_as_of=data_as_of,
        ),
        data_as_of=data_as_of,
        missing=missing,
    )


def _missing_payload(missing: list[MissingEntry]) -> list[dict[str, Any]]:
    return [
        {
            "code": item.code,
            "field": None,
            "reason": item.message,
            "what_to_do": item.what_to_do,
        }
        for item in missing
    ]


async def _load_cached_bars(
    session: AsyncSession, symbol: str, start: date, end: date
) -> list[Bar]:
    """只读 `market.daily_bar`：不触发任何第三方行情请求，也不写表。"""
    stmt = (
        select(
            DailyBar.symbol,
            DailyBar.trade_date,
            DailyBar.close_units,
            DailyBar.return_units,
        )
        .where(
            DailyBar.adjust == _CACHED_ADJUST,
            DailyBar.symbol == symbol,
            DailyBar.trade_date >= start,
            DailyBar.trade_date <= end,
        )
        .order_by(DailyBar.trade_date)
    )
    rows = (await session.execute(stmt)).all()
    return [
        Bar(symbol=row[0], trade_date=row[1], close_units=row[2], return_units=row[3])
        for row in rows
    ]


async def _last_cached_date(session: AsyncSession, symbol: str) -> date | None:
    """只读聚合：本地缓存中该 symbol 的最新交易日（用于退市/停牌友好提示）。"""
    stmt = select(func.max(DailyBar.trade_date)).where(
        DailyBar.adjust == _CACHED_ADJUST,
        DailyBar.symbol == symbol,
    )
    value = await session.scalar(stmt)
    return value if isinstance(value, date) else None


def _symbol_ref(symbol: str) -> BenchmarkRef:
    """手动 symbol → 轻量引用：不做目录解析、不联网，只决定读哪条缓存序列。"""
    return BenchmarkRef(
        benchmark_id=symbol,
        display_name=None,
        kind=typed_kind(symbol),
        return_basis="price",
        price_precision=2,
        status="ok",
        source="explicit",
        bar_symbol=bar_symbol_for(symbol),
    )


async def _run_symbol(
    ctx: ToolContext,
    *,
    period: Period,
    effective_end: date,
    symbol: str,
    prefix: str,
) -> ToolResult:
    ref = _symbol_ref(symbol)
    bars = await _load_cached_bars(
        ctx.session, ref.bar_symbol, period.start - timedelta(days=_LOOKBACK_DAYS), effective_end
    )
    if not bars:
        last_cached = await _last_cached_date(ctx.session, ref.bar_symbol)
        if last_cached is None:
            missing = [
                _missing(
                    "SYMBOL_NO_CACHED_BARS",
                    f"本地行情缓存还没有 {ref.bar_symbol} 的日线数据，本期涨跌无法计算。",
                    "先同步该 symbol 的行情缓存后重试；本工具不会联网取数。",
                )
            ]
        else:
            missing = [
                _missing(
                    "SYMBOL_NO_RECENT_BARS",
                    f"{ref.bar_symbol} 在本地行情缓存的最新日线是 {last_cached}，"
                    f"{period.start}~{effective_end} 内没有交易数据，可能已退市或长期停牌。",
                    "无需重试；确认标的是否仍在交易，或改查其历史区间。",
                )
            ]
        return _empty_result(
            period=period,
            effective_end=effective_end,
            ref=ref,
            missing=missing,
            data_as_of=last_cached,
            benchmark_status="delisted" if last_cached else None,
        )
    return _summarize(
        period=period,
        effective_end=effective_end,
        ref=ref,
        bars=bars,
        prefix=prefix,
        origin="symbol",
    )


async def run(ctx: ToolContext, args: Mapping[str, Any], *, prefix: str) -> ToolResult:
    period = period_of(ctx, args)
    today = ctx.clock.today()
    effective_end = min(period.end, today)

    raw_symbol = args.get("symbol")
    if isinstance(raw_symbol, str) and raw_symbol.strip():
        return await _run_symbol(
            ctx,
            period=period,
            effective_end=effective_end,
            symbol=raw_symbol.strip(),
            prefix=prefix,
        )

    requested = args.get("benchmark")
    requested_id = requested.strip() if isinstance(requested, str) and requested.strip() else None

    ref = await resolve_benchmark(
        ctx.session,
        ctx.user_id,
        requested_id,
        clock=ctx.clock,
    )
    if ref.status in _BLOCKING_STATUS:
        missing = [_blocked_missing(ref)]
        return _empty_result(
            period=period,
            effective_end=effective_end,
            ref=ref,
            missing=missing,
            data_as_of=ref.last_available_date,
        )

    bars = [
        bar
        for bar in await ctx.market_data.get_benchmark_bars(
            [ref.bar_symbol], period.start - timedelta(days=_LOOKBACK_DAYS), effective_end
        )
        if bar.trade_date <= effective_end
    ]
    return _summarize(
        period=period,
        effective_end=effective_end,
        ref=ref,
        bars=bars,
        prefix=prefix,
        origin="benchmark",
    )


def _summarize(
    *,
    period: Period,
    effective_end: date,
    ref: BenchmarkRef,
    bars: list[Bar],
    prefix: str,
    origin: str,
) -> ToolResult:
    """纯计算：bars 已在手（联网或本地缓存读取由调用方负责），这里不做任何 I/O。"""
    if not bars:
        if origin == "symbol":
            missing = [
                _missing(
                    "SYMBOL_NO_CACHED_BARS",
                    f"本地行情缓存没有 symbol {ref.bar_symbol} 在 "
                    f"{period.start}~{effective_end} 的日线。",
                    "先同步该 symbol 的行情缓存后重试；本工具不会联网取数。",
                )
            ]
        else:
            missing = [
                _missing(
                    "BENCHMARK_NO_DATA",
                    f"基准 {ref.benchmark_id} 在 {period.start}~{effective_end} 没有可用行情。",
                    "先同步基准行情（sync-benchmark）并确认覆盖该期间后重试。",
                )
            ]
        return _empty_result(
            period=period,
            effective_end=effective_end,
            ref=ref,
            missing=missing,
            data_as_of=ref.last_available_date,
        )

    base_bars = [bar for bar in bars if bar.trade_date < period.start]
    series = [bar for bar in bars if period.start <= bar.trade_date <= effective_end]
    if not base_bars:
        missing = [
            _missing(
                "BENCHMARK_BEGIN_MISSING",
                f"期间开始 {period.start} 之前没有基准收盘，无法确定期初基准点。",
                "确认行情覆盖期初（至少提前一个交易日）后重试。",
            )
        ]
        return _empty_result(
            period=period,
            effective_end=effective_end,
            ref=ref,
            missing=missing,
            data_as_of=ref.last_available_date,
        )
    if not series:
        if origin == "symbol" and bars[-1].trade_date < period.start:
            missing = [
                _missing(
                    "SYMBOL_DELISTED",
                    f"{ref.bar_symbol} 在本地缓存的最新日线是 {bars[-1].trade_date}，"
                    f"本期（{period.start}~{effective_end}）没有交易数据，可能已退市或长期停牌。",
                    "无需重试；确认标的是否仍在交易，或改查其历史区间。",
                )
            ]
            return _empty_result(
                period=period,
                effective_end=effective_end,
                ref=ref,
                missing=missing,
                data_as_of=bars[-1].trade_date,
                benchmark_status="delisted",
            )
        missing = [
            _missing(
                "BENCHMARK_PERIOD_NO_BARS",
                f"期间 {period.start}~{effective_end} 内没有基准交易日行情。",
                "该期间可能尚未开始或行情未同步；同步行情后重试。",
            )
        ]
        return _empty_result(
            period=period,
            effective_end=effective_end,
            ref=ref,
            missing=missing,
            data_as_of=ref.last_available_date,
        )

    begin = base_bars[-1]
    end = series[-1]
    point_bars = [begin, *series]
    closes = [bar.close_units for bar in point_bars]
    return_units = _ratio_between(closes[-1], closes[0])
    drawdown = drawdown_family(
        _close_returns(closes),
        natural_days=(end.trade_date - begin.trade_date).days,
    )

    missing_items: list[MissingEntry] = []
    if drawdown.mdd_units is None:
        missing_items.append(
            _missing(
                "BENCHMARK_MDD_INSUFFICIENT",
                "期间有效基准交易日不足，无法计算最大回撤。",
                "确认基准行情覆盖该期间后重试。",
            )
        )
    if drawdown.unreliable:
        missing_items.append(
            _missing(
                "BENCHMARK_MDD_UNRELIABLE",
                "基准序列存在异常日收益（|r|>100%），回撤数值不可信。",
                "检查行情源数据后重试。",
            )
        )
    if end.trade_date < effective_end - timedelta(days=10):
        missing_items.append(
            _missing(
                "BENCHMARK_PERIOD_INCOMPLETE",
                f"基准行情截至 {end.trade_date}，未覆盖到期期末 {effective_end}。",
                "同步基准行情后重试；当前涨跌幅按已覆盖区间计算。",
            )
        )

    peak_date = (
        point_bars[drawdown.peak_index].trade_date if drawdown.peak_index is not None else None
    )
    trough_date = (
        point_bars[drawdown.trough_index].trade_date if drawdown.trough_index is not None else None
    )

    endpoint = "market.daily_bar" if origin == "symbol" else "GET /api/v1/assets/chart"
    citation_params: dict[str, Any] = (
        {"symbol": ref.bar_symbol} if origin == "symbol" else {"benchmark": ref.benchmark_id}
    )
    citations = []
    for index, (label, value, field) in enumerate(
        (
            ("基准期间涨跌幅", pct(return_units), "period_return_pct"),
            ("基准最大回撤", pct(drawdown.mdd_units), "max_drawdown_pct"),
        ),
        start=1,
    ):
        citation = make_citation(
            prefix=prefix,
            index=index,
            label=label,
            value=value,
            endpoint=endpoint,
            params={**citation_params, "period": period.label, "field": field},
            definition_version=None,
            data_as_of=end.trade_date,
        )
        if citation:
            citations.append(citation)

    data = {
        "period": period.label,
        "period_start": iso(period.start),
        "period_end": iso(period.end),
        "effective_end": iso(effective_end),
        "symbol": ref.bar_symbol,
        "benchmark_id": ref.benchmark_id,
        "benchmark_name": ref.display_name,
        "benchmark_status": ref.status,
        "source": ref.source,
        "return_basis": ref.return_basis,
        "begin_as_of": iso(begin.trade_date),
        "end_as_of": iso(end.trade_date),
        "period_return_pct": pct(return_units),
        "max_drawdown_pct": pct(drawdown.mdd_units),
        "max_drawdown_peak_date": iso(peak_date),
        "max_drawdown_trough_date": iso(trough_date),
        "trading_days": len(series),
        "data_as_of": iso(end.trade_date),
        "missing": _missing_payload(missing_items),
    }
    return ok(
        ToolName.BENCHMARK_SUMMARY,
        data=data,
        citations=citations,
        data_as_of=end.trade_date,
        missing=missing_items,
        row_count=len(series),
    )


__all__ = ["run"]
