"""`nav_summary`：资产序列、区间 TWR、最大回撤（只读资产表，不重建 NAV）。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from stock_contracts.chat.dto import MissingEntry, ToolResult
from stock_contracts.chat.enums import ToolName
from stock_contracts.errors import ApiError

from stock_review.application.assets import get_asset_build_state
from stock_review.application.drawdown import drawdown_from_rows
from stock_review.metrics.datasets import DEFAULT_BENCHMARK, benchmark_fetch_symbol
from stock_review.repositories.assets import AssetRepository

from ._common import ToolContext, iso, make_citation, money, ok, pct, period_of
from ._flows import (
    SOURCE_MISSING,
    PeriodCashFlows,
    compute_pnl_units,
    load_period_flows,
    signs_consistent,
)


async def run(ctx: ToolContext, args: Mapping[str, Any], *, prefix: str) -> ToolResult:
    resolved = period_of(ctx, args)
    report_view = str(args.get("view") or "") == "report"
    build, definition_version = await get_asset_build_state(
        ctx.session,
        user_id=ctx.user_id,
        clock=ctx.clock,
        market_data=ctx.market_data,
    )
    repository = AssetRepository(ctx.session)
    rows = [
        row
        for row in await repository.series(ctx.user_id, definition_version=definition_version)
        if resolved.start <= row.trade_date <= resolved.end
    ]
    points = [
        {
            "trade_date": iso(row.trade_date),
            "total_assets": money(row.total_assets_units),
            "daily_return_pct": pct(row.daily_return_units),
            "daily_pnl": money(row.daily_pnl_units),
            "status": row.status,
        }
        for row in rows
    ]
    trading_days, non_trading_days = await _trading_day_split(ctx, rows)
    twr_units = _compound(rows)
    drawdown = drawdown_from_rows(rows)
    mdd_units = drawdown.mdd_units
    peak_date = drawdown.peak_date
    trough_date = drawdown.trough_date
    data_as_of: date | None = build.data_as_of
    if data_as_of is None:
        data_as_of = rows[-1].trade_date if rows else None
    latest = rows[-1] if rows else None

    # 期间净收益（金额口径）：期初取期间开始前最后一个可用资产日（与 period_summary 同源）；
    # 该快照缺失时退回首行的 prev_total（TWR 的复合起点），保证 pnl 与 TWR 同一区间。
    begin_row = await repository.latest(
        ctx.user_id,
        definition_version=definition_version,
        on_or_before=resolved.start - timedelta(days=1),
    )
    begin_total: int | None = None
    begin_date: date | None = None
    begin_source: str | None = None
    if begin_row is not None and begin_row.status == "ok":
        begin_total = begin_row.total_assets_units
        begin_date = begin_row.trade_date
        begin_source = "snapshot"
    elif rows and rows[0].status == "ok" and rows[0].prev_total_assets_units is not None:
        begin_total = rows[0].prev_total_assets_units
        begin_date = rows[0].trade_date - timedelta(days=1)
        begin_source = "prev_row"

    missing: list[MissingEntry] = []
    end_total = latest.total_assets_units if latest is not None and latest.status == "ok" else None
    flows = PeriodCashFlows(None, None, 0, SOURCE_MISSING)
    pnl_units: int | None = None
    if begin_total is None:
        missing.append(
            MissingEntry(
                code="NAV_PNL_BEGIN_MISSING",
                message="期间开始前没有可用资产快照，无法计算期间净收益。",
                what_to_do="导入覆盖期初的账单并构建资产表后重试。",
            )
        )
    if end_total is None:
        missing.append(
            MissingEntry(
                code="NAV_PNL_END_MISSING",
                message="期间内没有可用资产快照（或末行被阻断），无法计算期间净收益。",
                what_to_do="修复阻断原因并重新构建资产表后重试。",
            )
        )
    if begin_total is not None and end_total is not None and begin_date and latest is not None:
        flows = await load_period_flows(
            ctx.session, user_id=ctx.user_id, start=begin_date, end=latest.trade_date
        )
        if not flows.available:
            missing.append(
                MissingEntry(
                    code="NAV_PNL_TRANSFER_SOURCE_MISSING",
                    message="账本没有任何资金流水，无法计算期间银证净转入与净收益。",
                    what_to_do="先导入覆盖本期的账单并构建资产表后重新生成。",
                )
            )
        pnl_units = compute_pnl_units(
            begin_total_units=begin_total,
            end_total_units=end_total,
            flows=flows,
        )
    consistent = signs_consistent(pnl_units, twr_units)
    if consistent is False:
        missing.append(
            MissingEntry(
                code="NAV_PNL_TWR_DIVERGENCE",
                message="期间净收益（金额口径）与区间 TWR（时间加权口径）方向不一致：资金进出放大了金额变化。",
                what_to_do="收益率看区间 TWR、金额变化看净收益，并在附录说明两种口径的差异。",
            )
        )

    # 回撤按日收益（已剔除银证转入转出与其他外部资金流）复利净值计算。
    if drawdown.mdd_units is None:
        missing.append(
            MissingEntry(
                code="NAV_MDD_INSUFFICIENT",
                message="区间内没有足够的有效日收益（资产表未构建、全部阻断或不足 2 个观测），无法计算最大回撤。",
                what_to_do="先构建资产表并修复阻断日期后重新生成。",
            )
        )
    if drawdown.has_gaps:
        missing.append(
            MissingEntry(
                code="NAV_MDD_GAPS",
                message="区间资产序列存在阻断/缺日，回撤按最长连续有效段计算。",
                what_to_do="修复阻断日期并重新构建资产表可得到完整回撤。",
            )
        )
    if drawdown.unreliable:
        missing.append(
            MissingEntry(
                code="NAV_MDD_UNRELIABLE",
                message="区间内存在 |日收益| > 100% 的异常行，回撤数值不可信。",
                what_to_do="检查超卖/负市值等数据错误后重新构建资产表。",
            )
        )

    citations = []
    for index, (label, value, key, endpoint) in enumerate(
        [
            (
                "期末总资产",
                money(latest.total_assets_units) if latest else None,
                "total_assets",
                "GET /api/v1/assets/chart",
            ),
            ("区间 TWR", pct(twr_units), "twr", "GET /api/v1/assets/chart"),
            ("最大回撤", pct(mdd_units), "max_drawdown", "GET /api/v1/assets/chart"),
            ("期间净收益", money(pnl_units), "pnl", "GET /api/v1/assets/chart"),
            (
                "期间银证净转入",
                money(flows.net_transfer_units),
                "net_transfer",
                "GET /api/v1/trades",
            ),
        ],
        start=1,
    ):
        params = {"period": resolved.label, "field": key}
        if key in {"twr", "max_drawdown"}:
            # 两个收益率字段都取自资产日的日收益（复利 / 峰谷）口径。
            params["basis"] = "daily_return_units"
        citation = make_citation(
            prefix=prefix,
            index=index,
            label=label,
            value=value,
            endpoint=endpoint,
            params=params,
            definition_version=latest.definition_version if latest else None,
            data_as_of=latest.trade_date if latest else None,
        )
        if citation:
            citations.append(citation)
    data: dict[str, Any] = {
        "period": resolved.label,
        "period_start": iso(resolved.start),
        "period_end": iso(resolved.end),
        "summary": {
            "latest_total_assets": money(latest.total_assets_units) if latest else None,
            "twr_pct": pct(twr_units),
            "max_drawdown_pct": pct(mdd_units),
            "max_drawdown_peak_date": iso(peak_date),
            "max_drawdown_trough_date": iso(trough_date),
            "days": len(points),
            # 交易日/休市日拆分：休市日收益恒为 0.00%，不能当作交易日涨跌。
            "trading_days": trading_days,
            "non_trading_days": non_trading_days,
            # 金额口径净收益与桥接：期末 = 期初 + 银证净转入 + 其他外部资金流 + 净收益。
            "pnl": money(pnl_units),
            "net_transfer": money(flows.net_transfer_units),
            "net_other_cashflow": money(flows.net_other_units),
            "pnl_begin_source": begin_source,
            "pnl_twr_consistent": consistent,
        },
        "data_as_of": iso(data_as_of),
        "definition_version": definition_version,
        "missing": [
            {
                "code": item.code,
                "field": None,
                "reason": item.message,
                "what_to_do": item.what_to_do,
            }
            for item in missing
        ],
    }
    if not report_view:
        # 报告 compose 只要区间摘要；逐日 points 会随期间线性膨胀证据包。
        data["points"] = points
    return ok(
        ToolName.NAV_SUMMARY,
        data=data,
        citations=citations,
        data_as_of=data_as_of,
        definition_version=definition_version,
        missing=missing,
        row_count=len(points),
    )


async def _trading_day_split(ctx: ToolContext, rows: list[Any]) -> tuple[int | None, int | None]:
    """按真实 A 股交易日历拆分交易日/休市日（基准日线日期集合，同 dashboard 口径）。

    行是「工作日逐日」资产行（周末已由构建跳过），法定节假日仍会落行且收益恒为 0；
    日历不可用（行情端口缺失/基准取数失败）时返回 `(None, None)`，不猜测、不伪造 0。
    """
    if not rows or ctx.market_data is None:
        return None, None
    symbol = benchmark_fetch_symbol(DEFAULT_BENCHMARK, ctx.market_data)
    try:
        bars = await ctx.market_data.get_daily_bars(
            [symbol], rows[0].trade_date, rows[-1].trade_date
        )
    except ApiError:
        return None, None
    calendar = {bar.trade_date for bar in bars}
    if not calendar:
        return None, None
    trading = sum(1 for row in rows if row.trade_date in calendar)
    return trading, len(rows) - trading


def _compound(rows: list[Any]) -> int | None:
    if not rows:
        return None
    product = Decimal(1)
    for row in rows:
        if row.daily_return_units is None or row.status != "ok":
            continue
        product *= Decimal(1) + Decimal(row.daily_return_units) / Decimal(100_000_000)
    if product == Decimal(1):
        return 0
    return int(((product - 1) * Decimal(100_000_000)).to_integral_value())
