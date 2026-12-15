"""`trades_query`：流水 + 账单旗标 + 顶层旗标解释。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from stock_contracts.chat.dto import MissingEntry, ToolResult
from stock_contracts.chat.enums import ToolName
from stock_contracts.constants import CURSOR_MAX_LIMIT
from stock_contracts.enums import BILL_CATEGORY_FILTER_VALUES, BILL_CATEGORY_LABELS
from stock_core.trade_flags import TRADE_FLAG_CODES, TradeFlagConfig
from stock_core.values import Money, Price, format_quantity
from stock_ledger.repositories.trades import TradeRepository

from stock_review.trade_flags.service import (
    has_stale_flags,
    load_flag_config,
    load_trade_flags,
    trade_flag_glossary,
    trade_flag_hit_counts,
)

from ._common import (
    MAX_TOOL_ROWS,
    ToolContext,
    compact_trade_flag_glossary_entry,
    iso,
    make_citation,
    ok,
    period_of,
)


def _flag_glossary(entries: Any) -> list[dict[str, Any]]:
    """账单旗标最小词表：code/label_zh/description_zh；仅 lookahead=true 保留该字段。"""
    return [compact_trade_flag_glossary_entry(item) for item in entries]


def _hit_flag_codes(records: Any, counts: Counter[str]) -> list[str]:
    """把命中状态（hit）的旗标收敛成 code 字符串数组，并累计命中次数。"""
    codes: list[str] = []
    for record in records:
        if record.status != "hit":
            continue
        counts[record.code] += 1
        codes.append(record.code)
    return codes


def _category_filter(value: Any) -> tuple[str, ...]:
    """支持 category="buy,new_stock" 多选；非法值丢弃。"""
    if value is None:
        return ()
    raw = value.split(",") if isinstance(value, str) else value
    if not isinstance(raw, (list, tuple)):
        return ()
    items = [str(item).strip() for item in raw]
    return tuple(dict.fromkeys(item for item in items if item in BILL_CATEGORY_FILTER_VALUES))


def _flag_filter(value: Any) -> tuple[str, ...]:
    """支持 flags=["addon_dip","instant_bottom"] 或逗号分隔串；非法 code 丢弃。"""
    if value is None:
        return ()
    raw = value.split(",") if isinstance(value, str) else value
    if not isinstance(raw, (list, tuple)):
        return ()
    items = [str(item).strip() for item in raw]
    return tuple(dict.fromkeys(item for item in items if item in TRADE_FLAG_CODES))


async def run(ctx: ToolContext, args: Mapping[str, Any], *, prefix: str) -> ToolResult:
    resolved = period_of(ctx, args)
    security = str(args["security"]) if args.get("security") else None
    side = str(args["side"]) if args.get("side") else None
    categories = _category_filter(args.get("category"))
    requested_flags = _flag_filter(args.get("flags"))
    config, flags_hash = await load_flag_config(ctx.session, ctx.user_id)
    hit_counts: dict[str, int] = {}
    hit_keys: set[str] | None = None
    if requested_flags:
        hit_counts, hit_keys = await trade_flag_hit_counts(
            ctx.session,
            ctx.user_id,
            flags=requested_flags,
            date_from=resolved.start,
            date_to=resolved.end,
            flags_hash=flags_hash,
            security_code=security,
            side=side,
            categories=categories,
        )
    repo = TradeRepository(ctx.session)

    async def _page_all(dedupe_keys: list[str] | None) -> list[Any]:
        """游标翻页取全量明细（工具不再暴露 limit）；内部上限防止异常数据量。"""
        collected: list[Any] = []
        cursor: str | None = args.get("cursor")
        while len(collected) < MAX_TOOL_ROWS:
            batch, cursor = await repo.page(
                ctx.user_id,
                cursor=cursor,
                limit=min(CURSOR_MAX_LIMIT, MAX_TOOL_ROWS - len(collected)),
                security_code=security,
                side=side,
                date_from=resolved.start,
                date_to=resolved.end,
                categories=categories,
                dedupe_keys=dedupe_keys,
            )
            collected.extend(batch)
            if not cursor:
                break
        return collected

    aggregate = await repo.aggregate(
        ctx.user_id,
        security_code=security,
        side=side,
        date_from=resolved.start,
        date_to=resolved.end,
        categories=categories,
        dedupe_keys=None if hit_keys is None else sorted(hit_keys),
    )
    if hit_keys is None:
        rows = await _page_all(None)
    elif hit_keys:
        rows = await _page_all(sorted(hit_keys))
    else:
        rows = []
    flag_map = await load_trade_flags(
        ctx.session,
        ctx.user_id,
        [row.dedupe_key for row in rows],
        flags_hash=flags_hash,
    )
    stale = await has_stale_flags(
        ctx.session,
        ctx.user_id,
        [row.dedupe_key for row in rows],
        flags_hash=flags_hash,
    )
    glossary = list(trade_flag_glossary(config))
    counts: Counter[str] = Counter()
    items: list[dict[str, Any]] = []
    citations = []
    for index, row in enumerate(rows, start=1):
        # flags 只给 code 数组，文案统一走顶层 flag_glossary，避免逐条重复解释。
        flags = _hit_flag_codes(flag_map.get(row.dedupe_key, []), counts)
        amount = str(Money(row.amount_units))
        # items 只作证据：去掉 id/费用明细等对回答无用的字段，控制证据包体积。
        item = {
            "trade_date": iso(row.trade_date),
            "security_code": row.security_code,
            "security_name": row.security_name,
            "side": row.side,
            "category_label": BILL_CATEGORY_LABELS.get(row.category or "", "未分类"),
            "quantity": format_quantity(row.quantity_units),
            "price": str(Price(row.price_units)),
            "amount": amount,
            "flags": flags,
        }
        items.append(item)
        citation = make_citation(
            prefix=prefix,
            index=index,
            label=f"{row.trade_date} {row.security_name} 金额",
            value=amount,
            endpoint="GET /api/v1/trades",
            params={"period": resolved.label, "security": row.security_code},
            definition_version=None,
            data_as_of=row.trade_date,
        )
        if citation:
            citations.append(citation)

    missing: list[MissingEntry] = []
    if stale:
        missing.append(
            MissingEntry(
                code="FLAG_STALE",
                message="部分流水旗标是旧阈值生成，计数可能不是当前口径。",
                what_to_do="到设置页点「立即重算」后重试。",
            )
        )
    data = {
        "period": resolved.label,
        # 明细给全量证据；全区间统计放 summary。
        "items": items,
        # 旗标 code → 中文解释的唯一来源；只保留本页实际命中的 code，零结果不带词表。
        "flag_glossary": [entry for entry in _flag_glossary(glossary) if entry["code"] in counts],
        "summary": {
            "count": aggregate.count,
            "buy_count": aggregate.buy_count,
            "sell_count": aggregate.sell_count,
            "buy_amount": str(Money(aggregate.buy_amount_units)),
            "sell_amount": str(Money(aggregate.sell_amount_units)),
            "net_amount": str(Money(aggregate.net_amount_units)),
        },
        "flag_config": _config_dict(config, flags_hash),
        "flag_summary": dict(counts),
        "flag_hit_counts": hit_counts,
        "flag_hit_total": len(hit_keys) if hit_keys is not None else 0,
        "flag_stale": stale,
        "next_cursor": None,
        "has_more": False,
    }
    return ok(
        ToolName.TRADES_QUERY,
        data=data,
        citations=citations,
        data_as_of=resolved.end,
        missing=missing,
        row_count=len(items),
    )


def _bps_pct(value: int) -> str:
    return f"{value // 100}.{value % 100:02d}%"


def _config_dict(config: TradeFlagConfig, flags_hash: str) -> dict[str, Any]:
    return {
        "window_trading_days": str(config.window_trading_days),
        "near_equal_tolerance_pct": _bps_pct(config.near_equal_tolerance_bps),
        "chase_margin_pct": _bps_pct(config.chase_margin_bps),
        "stop_loss_margin_pct": _bps_pct(config.stop_loss_margin_bps),
        "short_term_margin_pct": _bps_pct(config.short_term_margin_bps),
        "flags_hash": flags_hash,
    }
