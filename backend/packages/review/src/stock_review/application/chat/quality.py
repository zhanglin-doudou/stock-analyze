"""`data_quality`：资产构建状态、对账断链、数据覆盖。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

from sqlalchemy import func, select
from stock_contracts.chat.dto import MissingEntry, ToolResult
from stock_contracts.chat.enums import ToolName
from stock_ledger.models import ImportBatch, Reconciliation, Trade

from stock_review.application.assets import (
    get_asset_build_state,
    last_trading_day,
    market_data_cutoff,
)
from stock_review.metrics.context import Period, parse_period_label
from stock_review.models import AssetDaily, Round

from ._common import ToolContext, iso, make_citation, ok


def _parse_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def evaluate_period_coverage(
    *,
    period: Period | None,
    effective_end: date | None,
    bill_start: date | None,
    bill_end: date | None,
    first_trade_date: date | None,
    last_trade_date: date | None,
) -> dict[str, Any]:
    """期间账单覆盖判定（纯函数）。

    `period_covered` 的充要条件：账单起始不晚于期间开始，且账单结束覆盖到
    `effective_end`（期末与最近已收盘交易日的较小值）。

    另给报告生成两个降级字段：`has_period_data`（账单与本期是否有重叠）与
    `data_cutoff`（部分覆盖时可用到的最后账单日）。报告只要本期有账单就按
    `data_cutoff` 生成并标注截止日；完全无本期账单才失败。
    """
    payload: dict[str, Any] = {
        "period": period.label if period is not None else None,
        "period_start": iso(period.start) if period is not None else None,
        "period_end": iso(period.end) if period is not None else None,
        "effective_end": iso(effective_end),
        "bill_start": iso(bill_start),
        "bill_end": iso(bill_end),
        "first_trade_date": iso(first_trade_date),
        "last_trade_date": iso(last_trade_date),
        "period_covered": None,
        # 本期是否至少有一条账单数据（账单区间与期间有重叠）；用于报告「部分覆盖」降级。
        "has_period_data": None,
        # 部分覆盖时报告可用的数据截止日（账单止日，且不晚于期末）。
        "data_cutoff": None,
        "status": "unknown",
        "reason": None,
        "what_to_do": None,
    }
    if period is None or effective_end is None:
        return payload

    # 报告生成新口径：只要账单与本期有重叠，就用「截止到账单止日」的数据生成，
    # 不再因期末未覆盖而直接失败；完全无本期账单才失败。
    has_period_data = (
        bill_start is not None
        and bill_end is not None
        and bill_start <= period.end
        and bill_end >= period.start
    )
    payload["has_period_data"] = has_period_data
    if has_period_data and bill_end is not None:
        payload["data_cutoff"] = iso(min(bill_end, period.end))

    covered = False
    reason: str
    if bill_start is None or bill_end is None:
        reason = "尚无已导入账单，无法确认本期数据覆盖。"
        what_to_do = (
            f"先导入 {period.label} 账单（需覆盖 {period.start} 至 {effective_end}），"
            "再重新生成报告。"
        )
    elif bill_end < period.start:
        reason = f"账单止于 {bill_end}，未覆盖本期开始 {period.start}。"
        what_to_do = (
            f"先导入 {period.label} 账单（需覆盖 {period.start} 至 {effective_end}），"
            "再重新生成报告。"
        )
    elif bill_start > period.start:
        reason = f"账单起始于 {bill_start}，晚于本期开始 {period.start}。"
        what_to_do = f"先导入覆盖本期开始 {period.start} 之前的账单，再重新生成报告。"
    elif bill_end < effective_end:
        reason = f"账单止于 {bill_end}，本期需覆盖到 {effective_end}。"
        what_to_do = f"先导入 {period.label} 账单（需覆盖到 {effective_end}），再重新生成报告。"
    else:
        covered = True
        reason = "本期账单覆盖完整。"
        what_to_do = None

    payload["period_covered"] = covered
    payload["status"] = "ok" if covered else "insufficient"
    payload["reason"] = reason
    payload["what_to_do"] = what_to_do
    return payload


async def _bill_range(
    ctx: ToolContext,
) -> tuple[date | None, date | None]:
    """成功导入批次的 `ranges.from/to` 并集；旧批次无 ranges 时回落流水首末日。"""
    ranges_rows = await ctx.session.scalars(
        select(ImportBatch.ranges).where(
            ImportBatch.user_id == ctx.user_id,
            ImportBatch.status == "succeeded",
        )
    )
    starts: list[date] = []
    ends: list[date] = []
    for ranges in ranges_rows:
        if not isinstance(ranges, Mapping):
            continue
        start = _parse_date(ranges.get("from"))
        end = _parse_date(ranges.get("to"))
        if start is not None:
            starts.append(start)
        if end is not None:
            ends.append(end)
    return (min(starts) if starts else None, max(ends) if ends else None)


async def run(ctx: ToolContext, args: Mapping[str, Any], *, prefix: str) -> ToolResult:
    build, definition_version = await get_asset_build_state(
        ctx.session,
        user_id=ctx.user_id,
        clock=ctx.clock,
        market_data=ctx.market_data,
    )
    trade_count = await ctx.session.scalar(
        select(func.count())
        .select_from(Trade)
        .where(Trade.user_id == ctx.user_id, Trade.deleted_at.is_(None))
    )
    trade_range = (
        await ctx.session.execute(
            select(func.min(Trade.trade_date), func.max(Trade.trade_date)).where(
                Trade.user_id == ctx.user_id, Trade.deleted_at.is_(None)
            )
        )
    ).one()
    first_trade_date, last_trade_date = trade_range[0], trade_range[1]
    round_count = await ctx.session.scalar(
        select(func.count()).select_from(Round).where(Round.user_id == ctx.user_id)
    )
    asset_count = await ctx.session.scalar(
        select(func.count())
        .select_from(AssetDaily)
        .where(
            AssetDaily.user_id == ctx.user_id,
            AssetDaily.definition_version == definition_version,
        )
    )
    reconciliation = await ctx.session.scalar(
        select(Reconciliation)
        .where(Reconciliation.user_id == ctx.user_id)
        .order_by(Reconciliation.period_end.desc())
        .limit(1)
    )
    raw_period = str(args.get("period") or "").strip()
    period = parse_period_label(raw_period, today=ctx.clock.today()) if raw_period else None
    cutoff = await market_data_cutoff(ctx.session, user_id=ctx.user_id, clock=ctx.clock)
    # 对齐到 ≤ min(期末, 最近已收盘日) 的最后一个交易日，避免周末/节假日把
    # 账单止于最后交易日的合法情形误判为未覆盖。
    effective_end = (
        await last_trading_day(ctx.session, min(period.end, cutoff)) if period is not None else None
    )
    bill_start, bill_end = await _bill_range(ctx)
    if bill_start is None:
        bill_start = first_trade_date
    if bill_end is None:
        bill_end = last_trade_date

    coverage = evaluate_period_coverage(
        period=period,
        effective_end=effective_end,
        bill_start=bill_start,
        bill_end=bill_end,
        first_trade_date=first_trade_date,
        last_trade_date=last_trade_date,
    )
    missing: list[MissingEntry] = []
    if coverage["period_covered"] is False:
        missing.append(
            MissingEntry(
                code="PERIOD_NOT_COVERED",
                message=str(coverage["reason"]),
                what_to_do=str(coverage["what_to_do"] or ""),
            )
        )
    if build.state in {"missing", "blocked"}:
        missing.append(
            MissingEntry(
                code=f"ASSET_{build.state.upper()}",
                message=build.status_reason or f"资产表状态：{build.state}",
                what_to_do="先导入/修复账单，再构建资产表。",
            )
        )
    if reconciliation is not None and reconciliation.break_count > 0:
        missing.append(
            MissingEntry(
                code="RECONCILIATION_BREAK",
                message=f"对账仍有 {reconciliation.break_count} 处断链。",
                what_to_do="查看对账页并修复断链后重算。",
            )
        )
    citations = []
    citation = make_citation(
        prefix=prefix,
        index=1,
        label="资产表数据截至",
        value=iso(build.data_as_of),
        endpoint="GET /api/v1/assets",
        params={"field": "build.data_as_of"},
        definition_version=definition_version,
        data_as_of=build.data_as_of,
    )
    if citation:
        citations.append(citation)
    data = {
        "build_state": {
            "state": build.state,
            "last_status": build.last_status,
            "data_as_of": iso(build.data_as_of),
            "definition_version": definition_version,
            "rows_count": build.rows_count,
            "status_reason": build.status_reason,
            "assumption": build.assumption,
        },
        "counts": {
            "trades": int(trade_count or 0),
            "rounds": int(round_count or 0),
            "asset_rows": int(asset_count or 0),
        },
        "reconciliation": {
            "status": reconciliation.status if reconciliation else None,
            "break_count": reconciliation.break_count if reconciliation else None,
            "checked_rows": reconciliation.checked_rows if reconciliation else None,
            "period_start": iso(reconciliation.period_start) if reconciliation else None,
            "period_end": iso(reconciliation.period_end) if reconciliation else None,
        },
        "coverage": coverage,
        "definition_version": definition_version,
        "data_as_of": iso(build.data_as_of),
    }
    return ok(
        ToolName.DATA_QUALITY,
        data=data,
        citations=citations,
        data_as_of=build.data_as_of,
        definition_version=definition_version,
        missing=missing,
        row_count=1,
    )
