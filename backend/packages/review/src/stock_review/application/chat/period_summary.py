"""`period_summary`：某期期初/期末资产快照（报告期末口径的唯一来源）。

与 `portfolio_snapshot` 的边界：
- `portfolio_snapshot` 只表示**当前**最新快照，不接受 period；
- 任何「某期期末总资产/现金/市值/持仓」都必须走本工具，避免期间参数被静默忽略。

口径：
- 期初 = `period_start` 之前最后一个可用资产日；
- 期末 = `min(period_end, today)` 之前最后一个可用资产日（期中生成不指向未来）；
- blocked 行数值一律 `null`，绝不用 0 冒充缺失；所有金额/比率保持标度整数，
  只在响应边界格式化为定点字符串。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from stock_contracts.chat.dto import MissingEntry, ToolResult
from stock_contracts.chat.enums import ToolName
from stock_core.values import format_quantity
from stock_ledger.models import Trade
from stock_ledger.repositories.trades import TradeRepository

from stock_review.application.assets import STATE_BLOCKED, STATE_MISSING, get_asset_build_state
from stock_review.application.portfolio import holdings_at, ratio_units
from stock_review.models import AssetDaily
from stock_review.repositories.assets import AssetRepository

from ._common import ToolContext, iso, make_citation, money, ok, pct, period_of
from ._flows import (
    SOURCE_MISSING,
    PeriodCashFlows,
    compute_pnl_units,
    summarize_period_flows,
)


def _snapshot(row: AssetDaily | None) -> dict[str, Any] | None:
    """资产日行 → 可引用摘要；blocked/缺失行数值为 None。"""
    if row is None or row.status == "blocked":
        return None
    return {
        "as_of": iso(row.trade_date),
        "total_assets": money(row.total_assets_units),
        "cash": money(row.cash_units),
        "market_value": money(row.market_value_units),
        "position_ratio_pct": pct(ratio_units(row.market_value_units, row.total_assets_units)),
        "status": row.status,
    }


async def run(ctx: ToolContext, args: Mapping[str, Any], *, prefix: str) -> ToolResult:
    period = period_of(ctx, args)
    today = ctx.clock.today()
    effective_end = min(period.end, today)

    build, definition_version = await get_asset_build_state(
        ctx.session,
        user_id=ctx.user_id,
        clock=ctx.clock,
        market_data=ctx.market_data,
    )
    repository = AssetRepository(ctx.session)
    begin_row = await repository.latest(
        ctx.user_id,
        definition_version=definition_version,
        on_or_before=period.start - timedelta(days=1),
    )
    end_row = await repository.latest(
        ctx.user_id,
        definition_version=definition_version,
        on_or_before=effective_end,
    )
    if end_row is not None and end_row.trade_date < period.start:
        end_row = None

    missing: list[MissingEntry] = []
    if build.state in {STATE_MISSING, STATE_BLOCKED}:
        missing.append(
            MissingEntry(
                code=f"PERIOD_SUMMARY_ASSET_{build.state.upper()}",
                message=build.status_reason or f"资产表状态：{build.state}",
                what_to_do="先导入/修复账单，并在资产页构建资产表后重新生成。",
            )
        )

    begin = _snapshot(begin_row)
    if begin_row is None:
        missing.append(
            MissingEntry(
                code="PERIOD_SUMMARY_BEGIN_MISSING",
                message=f"本期开始 {period.start} 之前没有可用资产快照，无法确定期初资产。",
                what_to_do="导入覆盖期初的账单并构建资产表后重试。",
            )
        )
    elif begin is None:
        missing.append(
            MissingEntry(
                code="PERIOD_SUMMARY_BEGIN_BLOCKED",
                message=f"期初快照日 {begin_row.trade_date} 资产行被阻断（缺少锚点或行情）。",
                what_to_do="修复阻断原因并重新构建资产表后重试。",
            )
        )

    end = _snapshot(end_row)
    if end_row is None:
        missing.append(
            MissingEntry(
                code="PERIOD_SUMMARY_END_MISSING",
                message=f"本期 {period.start} 至 {effective_end} 没有可用资产快照。",
                what_to_do="导入本期账单并构建资产表（确认行情覆盖到期末）后重试。",
            )
        )
    elif end is None:
        missing.append(
            MissingEntry(
                code="PERIOD_SUMMARY_END_BLOCKED",
                message=f"期末快照日 {end_row.trade_date} 资产行被阻断（缺少锚点或行情）。",
                what_to_do="修复阻断原因并重新构建资产表后重试。",
            )
        )

    holdings: list[dict[str, Any]] = []
    trades: list[Trade] = []
    if end_row is not None and end is not None:
        trades = await TradeRepository(ctx.session).balances_ordered(
            ctx.user_id, period_end=end_row.trade_date
        )
        rows, missing_prices, _cost_fallback, truncated = await holdings_at(
            trades, as_of=end_row.trade_date, market_data=ctx.market_data
        )
        holdings = [
            {
                "security_code": item.security_code,
                "security_name": item.security_name,
                "quantity": format_quantity(item.quantity_units),
                "cost": money(item.cost_units),
                "market_value": money(item.market_value_units),
                "weight_pct": pct(item.weight_ratio_units),
            }
            for item in rows
        ]
        if truncated:
            missing.append(
                MissingEntry(
                    code="PERIOD_SUMMARY_HOLDINGS_TRUNCATED",
                    message="期末持仓超过上限，已按市值截断。",
                    what_to_do="到资产页查看完整持仓。",
                )
            )
        if missing_prices:
            missing.append(
                MissingEntry(
                    code="PERIOD_SUMMARY_HOLDING_PRICE_MISSING",
                    message="部分期末持仓缺少行情：" + "、".join(missing_prices),
                    what_to_do="检查行情覆盖后重新构建资产表。",
                )
            )

    end_payload: dict[str, Any] | None = {**end, "holdings": holdings} if end is not None else None

    # 期间银证净转入 / 净收益：只用真实资金流水，期初/期末缺失时不猜（返回 null）。
    flows = PeriodCashFlows(None, None, 0, SOURCE_MISSING)
    pnl_units: int | None = None
    if begin_row is not None and begin is not None and end_row is not None and end is not None:
        flows = summarize_period_flows(trades, start=begin_row.trade_date, end=end_row.trade_date)
        if not flows.available:
            missing.append(
                MissingEntry(
                    code="PERIOD_SUMMARY_TRANSFER_SOURCE_MISSING",
                    message="账本没有任何资金流水，无法计算本期银证净转入。",
                    what_to_do="先导入覆盖本期的账单，并在资产页构建资产表后重新生成。",
                )
            )
        pnl_units = compute_pnl_units(
            begin_total_units=begin_row.total_assets_units,
            end_total_units=end_row.total_assets_units,
            flows=flows,
        )

    citations = []
    for index, (label, value, field) in enumerate(
        (
            ("期初总资产", (begin or {}).get("total_assets"), "begin.total_assets"),
            ("期末总资产", (end or {}).get("total_assets"), "end.total_assets"),
            ("期末现金", (end or {}).get("cash"), "end.cash"),
            ("期末持仓市值", (end or {}).get("market_value"), "end.market_value"),
            ("期间银证净转入", money(flows.net_transfer_units), "net_transfer"),
            ("期间净收益", money(pnl_units), "pnl"),
        ),
        start=1,
    ):
        citation = make_citation(
            prefix=prefix,
            index=index,
            label=label,
            value=value,
            endpoint="GET /api/v1/assets",
            params={"period": period.label, "field": field},
            definition_version=definition_version,
            data_as_of=end_row.trade_date if end_row is not None else build.data_as_of,
        )
        if citation:
            citations.append(citation)

    data_as_of = end_row.trade_date if end_row is not None else build.data_as_of
    data = {
        "period": period.label,
        "period_start": iso(period.start),
        "period_end": iso(period.end),
        "effective_end": iso(effective_end),
        "begin": begin,
        "end": end_payload,
        "net_transfer": money(flows.net_transfer_units),
        "net_other_cashflow": money(flows.net_other_units),
        "pnl": money(pnl_units),
        "status": "degraded" if missing else "ok",
        "build_state": build.state,
        "definition_version": definition_version,
        "data_as_of": iso(data_as_of),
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
    return ok(
        ToolName.PERIOD_SUMMARY,
        data=data,
        citations=citations,
        data_as_of=data_as_of,
        definition_version=definition_version,
        missing=missing,
        row_count=len(holdings),
    )


__all__ = ["run"]
