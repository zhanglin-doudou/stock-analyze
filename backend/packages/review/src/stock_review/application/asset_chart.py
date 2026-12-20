"""API-085 看板三线计算（总资产 / 累积收益 / 基准，设计 v1.3 §7）。

只读 `asset_daily` + 基准缓存；不写库、不联网、不触发基准同步。
累积收益复用 `asset_daily.daily_return_units` 的链式复利（`stock_core.benchmark`），
基期 = 窗口内首个「总资产>0 且基准>0」的交易日（短账户自然前移）。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.benchmark import (
    CALENDAR_BENCHMARK_ID,
    L3_COVERAGE_MIN_PCT,
    LEGACY_BENCHMARK_BAR_SYMBOLS,
    bar_symbol_for,
)
from stock_contracts.clock import Clock
from stock_core.benchmark import compound_returns, format_index, format_pct, normalize_to_base
from stock_core.values import Money, Price
from stock_platform.ports import MarketDataSource

from stock_review.application.benchmark import BenchmarkRef, resolve_benchmark
from stock_review.models import AssetDaily

_MAX_LIMIT = 500
_PRICE_SCALE = Price.scale


@dataclass(frozen=True, slots=True)
class ChartMissing:
    field: str
    code: str
    reason: str
    what_to_do: str = ""


@dataclass(frozen=True, slots=True)
class PointMissing:
    field: str
    code: str
    reason: str


@dataclass(frozen=True, slots=True)
class DegradedReason:
    code: str
    scope: str
    message: str


@dataclass(frozen=True, slots=True)
class BlockedRow:
    date: date
    label: str
    reason: str


@dataclass(frozen=True, slots=True)
class WarningItem:
    code: str
    message: str


@dataclass(slots=True)
class ChartPoint:
    date: date
    label: str
    on_axis: bool
    v: str | None
    amount_label: str | None
    cum_return_label: str | None
    cum_return_index: str | None
    # 全历史累积收益额（金额；剔除资金划转，不随图窗基期重置）
    cum_return_amount_label: str | None
    benchmark_value_label: str | None
    benchmark_index: str | None
    total_index: str | None
    cashflow: str | None
    cashflow_direction: str
    pre_base: bool
    blocked: bool
    status: str
    missing: list[PointMissing] = field(default_factory=list)


@dataclass(slots=True)
class AssetChartView:
    status: str
    degraded_reasons: list[DegradedReason]
    blocked: list[BlockedRow]
    missing: list[ChartMissing]
    warnings: list[WarningItem]
    points: list[ChartPoint]
    n_points: int
    base_date: date | None
    benchmark: BenchmarkRef
    build_state: str
    definition_version: str
    data_as_of: date | None


def _price_label(units: int | None, precision: int | None) -> str | None:
    if units is None:
        return None
    digits = precision if precision in (2, 3) else 2
    value = (
        Decimal(units)
        .scaleb(-_PRICE_SCALE)
        .quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    )
    return f"{value:f}"


def _direction(cashflow_units: int) -> str:
    if cashflow_units > 0:
        return "in"
    if cashflow_units < 0:
        return "out"
    return "none"


def _cum_index(cum_units: int | None) -> str | None:
    if cum_units is None:
        return None
    bp = Decimal(10000) + Decimal(cum_units).scaleb(-8) * Decimal(10000)
    return format_index(int(bp.quantize(Decimal(1), rounding=ROUND_HALF_UP)))


def _select_window(
    rows: list[AssetDaily], limit: int, on_axis: set[date], calendar_known: bool
) -> list[AssetDaily]:
    """从新到旧回溯 limit 个可绘制点（非 blocked、交易日、总资产>0）。"""

    def is_axis(day: date) -> bool:
        return day in on_axis if calendar_known else day.weekday() < 5

    count = 0
    reached_limit = False
    window_start: date | None = None
    for row in reversed(rows):
        if is_axis(row.trade_date) and row.status != "blocked" and row.total_assets_units > 0:
            count += 1
            window_start = row.trade_date
            if count >= limit:
                reached_limit = True
                break
    if not reached_limit:
        # 历史可绘制点不足 limit：窗口取全部资产行（含窗口前的周末/节假日行）。
        return rows
    assert window_start is not None
    return [row for row in rows if row.trade_date >= window_start]


async def build_asset_chart(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    market_data: MarketDataSource,
    limit: int,
    definition_version: str,
    build_state: str,
    data_as_of: date | None,
) -> AssetChartView:
    limit = max(1, min(limit, _MAX_LIMIT))
    rows = list(
        await session.scalars(
            select(AssetDaily)
            .where(AssetDaily.user_id == user_id)
            .where(AssetDaily.definition_version == definition_version)
            .order_by(AssetDaily.trade_date)
        )
    )
    benchmark = await resolve_benchmark(
        session, user_id, window=limit, market_data=None, clock=clock
    )

    start = rows[0].trade_date if rows else clock.today()
    today = clock.today()
    calendar_bars = await market_data.get_benchmark_bars(
        [bar_symbol_for(CALENDAR_BENCHMARK_ID)], start, today
    )
    calendar_dates = {bar.trade_date for bar in calendar_bars}
    bench_bars = await market_data.get_benchmark_bars([benchmark.bar_symbol], start, today)
    bench_map = {bar.trade_date: bar.close_units for bar in bench_bars}
    row_dates = {row.trade_date for row in rows}
    # 交易日轴 = 交易日历（基准日历 bar）∪ 用户基准有 bar 的日。两者都无 bar 的日历日
    # （节假日/周末）视为非交易日：不进原始表/轴、不计 missing、不触发 degraded。
    # 不硬编码节假日列表——完全以「是否有行情 bar」判定（全市场无 bar 即非交易日）。
    on_axis = calendar_dates | set(bench_map)
    # 日历可用：轴与资产窗口有交集；否则退化「所有资产行都是工作日」（replay/同步缺口），
    # 避免整条线被错误清空（blocked 行仍保留）。
    calendar_known = bool(on_axis & row_dates)

    def _is_axis(day: date) -> bool:
        if calendar_known:
            return day in on_axis
        return day.weekday() < 5

    window = _select_window(rows, limit, on_axis, calendar_known)
    base_date, base_total, base_bench = _pick_base(window, bench_map, _is_axis)
    returns = [row.daily_return_units for row in window]
    base_pos = next((i for i, row in enumerate(window) if row.trade_date == base_date), None)
    cum = compound_returns(returns, base_pos) if base_pos is not None else [None] * len(window)
    # 累积收益额（全历史）= 当日总资产 − 全历史首个正资产日总资产 − 期间净转入/出。
    # 不随图窗基期重置；blocked 行金额为 None，但其净划转仍参与后续累计。
    full_history_amounts = _full_history_amounts(rows)

    points: list[ChartPoint] = []
    blocked: list[BlockedRow] = []
    reasons: list[DegradedReason] = []
    missing: list[ChartMissing] = []
    warnings: list[WarningItem] = []
    drawable = 0
    benchmark_missing = False
    for idx, row in enumerate(window):
        is_blocked = row.status == "blocked"
        day = row.trade_date
        # 非交易日（节假日/周末）不进入原始表与轴；也不计 missing、不触发 degraded。
        # `cum[idx]` 仍按完整 window（含非交易日）复利，保证累积收益链正确。
        if not _is_axis(day):
            continue
        pre_base = base_date is not None and day < base_date
        bench_units = bench_map.get(day)
        bench_value = _price_label(bench_units, benchmark.price_precision)
        bench_index = None
        if bench_units is not None and base_bench:
            bench_index = format_index(normalize_to_base(bench_units, base_bench))
        cum_units = cum[idx] if not is_blocked else None
        amount_units = full_history_amounts.get(day)
        total_index = None
        if not is_blocked and not pre_base and base_total and row.total_assets_units > 0:
            total_index = format_index(normalize_to_base(row.total_assets_units, base_total))
        point_missing: list[PointMissing] = []
        if is_blocked:
            blocked.append(
                BlockedRow(date=day, label=day.strftime("%m-%d"), reason=row.status_reason or "")
            )
            reasons.append(
                DegradedReason(
                    code="ASSET_BLOCKED",
                    scope="row",
                    message=f"{day.isoformat()} 资产数据被阻断",
                )
            )
            point_missing.append(
                PointMissing(field="asset", code="ASSET_BLOCKED", reason="资产数据被阻断")
            )
            status = "blocked"
        elif pre_base:
            status = "pre_base"
            point_missing.append(
                PointMissing(field="cum_return", code="CUM_RETURN_PRE_BASE", reason="基期前")
            )
        else:
            status = "ok"
            if _is_axis(day) and row.total_assets_units > 0:
                drawable += 1
            if bench_units is None and base_date is not None:
                benchmark_missing = True
                point_missing.append(
                    PointMissing(
                        field="benchmark",
                        code="BENCHMARK_BAR_MISSING",
                        reason="基准无行情",
                    )
                )
        points.append(
            ChartPoint(
                date=day,
                label=day.strftime("%m-%d"),
                on_axis=_is_axis(day),
                v=None,
                amount_label=None if is_blocked else str(Money(row.total_assets_units)),
                cum_return_label=None if is_blocked else format_pct(cum_units),
                cum_return_index=None if is_blocked else _cum_index(cum_units),
                cum_return_amount_label=(
                    None
                    if is_blocked or pre_base or amount_units is None
                    else str(Money(amount_units))
                ),
                benchmark_value_label=bench_value,
                benchmark_index=bench_index,
                total_index=None if is_blocked else total_index,
                cashflow=None if is_blocked else str(Money(row.cashflow_units)),
                cashflow_direction="blocked" if is_blocked else _direction(row.cashflow_units),
                pre_base=pre_base,
                blocked=is_blocked,
                status=status,
                missing=point_missing,
            )
        )

    _assign_deprecated_v(points, window, limit)
    n_points = min(limit, drawable)

    if base_date is None:
        reasons.append(
            DegradedReason(
                code="CUM_RETURN_UNAVAILABLE",
                scope="series",
                message="窗口内没有正资产交易日，累积收益不可用",
            )
        )
        missing.append(
            ChartMissing(
                field="cum_return",
                code="CUM_RETURN_UNAVAILABLE",
                reason="窗口内无正资产交易日",
                what_to_do="等待资产数据或检查账单覆盖",
            )
        )
    if benchmark.status != "ok":
        reasons.append(
            DegradedReason(
                code="BENCHMARK_" + benchmark.status.upper(),
                scope="series",
                message=f"基准状态异常：{benchmark.status}",
            )
        )
    if (
        base_date is not None
        and bench_map
        and not any(day in bench_map for day in (row.trade_date for row in window))
    ):
        reasons.append(
            DegradedReason(
                code="BENCHMARK_NO_OVERLAP",
                scope="series",
                message="基准与窗口无交集",
            )
        )
    if benchmark_missing:
        missing.append(
            ChartMissing(
                field="benchmark",
                code="BENCHMARK_BAR_MISSING",
                reason="基准部分交易日无行情",
                what_to_do="换基准或等待行情同步",
            )
        )
    if benchmark.coverage_pct is not None and benchmark.coverage_pct < L3_COVERAGE_MIN_PCT:
        reasons.append(
            DegradedReason(
                code="BENCHMARK_WINDOW_COVERAGE_LOW",
                scope="series",
                message="基准在窗口内覆盖不足",
            )
        )
    if benchmark.return_basis in ("price", "price_proxy"):
        warnings.append(WarningItem(code="PRICE_BASIS", message="基准为价格序列，不含分红"))
    if benchmark.benchmark_id in LEGACY_BENCHMARK_BAR_SYMBOLS:
        warnings.append(
            WarningItem(code="LEGACY_BENCHMARK_ALIAS", message="历史基准别名为价格代理")
        )

    if not rows or (n_points == 0 and not blocked):
        top_status = "empty"
    elif reasons or blocked or benchmark_missing:
        top_status = "degraded"
    else:
        top_status = "ok"

    return AssetChartView(
        status=top_status,
        degraded_reasons=reasons,
        blocked=blocked,
        missing=missing,
        warnings=warnings,
        points=points,
        n_points=n_points,
        base_date=base_date,
        benchmark=benchmark,
        build_state=build_state,
        definition_version=definition_version,
        data_as_of=data_as_of,
    )


def _full_history_amounts(rows: list[AssetDaily]) -> dict[date, int | None]:
    """全历史累积收益额：首个正资产日锚定 0，逐日累加净转入并折算金额。

    blocked 行金额不可比 → None（其净划转同时为 0，不影响后续累计）。
    """
    amounts: dict[date, int | None] = {}
    start = next(
        (row for row in rows if row.status != "blocked" and row.total_assets_units > 0), None
    )
    if start is None:
        return amounts
    amounts[start.trade_date] = 0
    transferred = 0
    seen_start = False
    for row in rows:
        if not seen_start:
            seen_start = row.trade_date == start.trade_date
            continue
        if row.status == "blocked":
            amounts[row.trade_date] = None
            continue
        transferred += row.cashflow_units
        amounts[row.trade_date] = row.total_assets_units - start.total_assets_units - transferred
    return amounts


def _pick_base(
    window: list[AssetDaily], bench_map: dict[date, int], is_axis: Callable[[date], bool]
) -> tuple[date | None, int | None, int | None]:
    asset_only: AssetDaily | None = None
    for row in window:
        if row.status == "blocked" or row.total_assets_units <= 0:
            continue
        # 基期必须是交易日（非交易日的资产行不参与基期与归一）。
        if not is_axis(row.trade_date):
            continue
        if asset_only is None:
            asset_only = row
        bench = bench_map.get(row.trade_date)
        if bench is not None and bench > 0:
            return row.trade_date, row.total_assets_units, bench
    if asset_only is not None:
        return asset_only.trade_date, asset_only.total_assets_units, None
    return None, None, None


def _assign_deprecated_v(points: list[ChartPoint], window: list[AssetDaily], limit: int) -> None:
    """`v` 保留旧口径：最近 limit 个非 blocked 资产行的 min-max。"""
    units_by_date = {row.trade_date: row.total_assets_units for row in window}
    usable = [point for point in points if not point.blocked][-limit:]
    values = [units_by_date[p.date] for p in usable if p.date in units_by_date]
    if not values:
        return
    lo, hi = min(values), max(values)
    span = hi - lo
    chosen = {point.date for point in usable}
    for point in points:
        if point.date not in chosen or point.blocked:
            point.v = None
            continue
        value = units_by_date.get(point.date, 0)
        bp = 5000 if span <= 0 else ((value - lo) * 10000 + span // 2) // span
        point.v = f"{bp // 10000}.{bp % 10000:04d}"


__all__ = [
    "AssetChartView",
    "BlockedRow",
    "ChartMissing",
    "ChartPoint",
    "DegradedReason",
    "PointMissing",
    "WarningItem",
    "build_asset_chart",
]
