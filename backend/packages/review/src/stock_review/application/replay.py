"""持仓/成本域唯一重放原语（认知策略 P0，T-CS-02）。

设计 `docs/architecture/2026-12-18-cognitive-strategy-data-design.md` §3.2：

- `stable_order`：holdings/成本域唯一稳定序，与 `AssetRepository._stable_order` SQL 同序
  （`trade_date, line_no NULLS FIRST, side=missing 优先, 买类优先于卖, id`）；
- `avg_cost_units`：移动加权均价唯一 helper（scale=6，floor）；
- `PositionReplay`：逐笔 before/after、streak 起点与首买净价（资产重放副产物来源）；
- `trade_order_key`/`position_states`：**回合域**顺序，只服务 FIFO 回合/回合旗标，
  **不得**用于持仓/成本/上下文（H9）。

本模块零 I/O、零 wall-clock、无 float。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date

from stock_contracts.enums import Side
from stock_core.insights.forward import ForwardTrade, price_net
from stock_ledger.models import Trade
from stock_platform.symbols import classify_symbol

from stock_review.application.bond_alias import canonical_code
from stock_review.application.rights import RightsResolution
from stock_review.application.valuation import (
    COST_ADD_CATEGORIES,
    category,
    holding_delta,
)

# 持仓/成本域「买类」顺序组：与资产 SQL `case` 完全一致。
_BUY_CATEGORIES: frozenset[str] = frozenset({"buy", "bonus", "rights", "new_stock"})
_SCALE_PRICE = 10**8


def _stable_key(trade: Trade) -> tuple[date, int, int, int, int, str]:
    """`stable_order` 排序键（与 `AssetRepository._stable_order` 逐项对齐）。"""
    line_no = trade.line_no
    trade_category = (trade.category or "").strip().lower()
    if trade_category in _BUY_CATEGORIES:
        category_order = 0
    elif trade_category == "sell":
        category_order = 1
    else:
        category_order = 2
    return (
        trade.trade_date,
        0 if line_no is None else 1,
        line_no or 0,
        0 if (trade.side or "") == Side.MISSING.value else 1,
        category_order,
        trade.id,
    )


def stable_order(trades: Iterable[Trade]) -> list[Trade]:
    """holdings/成本域唯一稳定序（禁止另写第二套）。"""
    return sorted(trades, key=_stable_key)


def avg_cost_units(cost_units: int, quantity_units: int) -> int | None:
    """移动加权均价（scale=6，floor）；数量 <= 0 → None（不伪造 0）。"""
    if quantity_units <= 0:
        return None
    return cost_units * _SCALE_PRICE // quantity_units


def trade_order_key(trade: Trade) -> tuple[date, int, str, int, int, str]:
    """回合域稳定序（FIFO 回合/回合旗标专用，禁止用于持仓/成本/上下文）。"""
    return (
        trade.trade_date,
        trade.line_no or 0,
        trade.summary or "",
        trade.quantity_units,
        trade.price_units,
        trade.id,
    )


@dataclass(slots=True)
class PositionState:
    """回合域逐笔持仓状态（含费加权均价，scale=6）。"""

    qty_before: int = 0
    avg_cost_before: int | None = None


def position_states(trades: Iterable[Trade]) -> dict[str, PositionState]:
    """回合域逐笔持仓推演（合并 insights/trade_flags 的唯一实现）。

    只服务 FIFO 回合旗标；持仓/成本/上下文必须用 `PositionReplay`（H9）。
    """
    states: dict[str, PositionState] = {}
    quantity: dict[str, int] = defaultdict(int)
    cost: dict[str, int] = defaultdict(int)
    for trade in sorted(trades, key=trade_order_key):
        held = quantity[trade.security_code]
        states[trade.id] = PositionState(
            qty_before=held,
            avg_cost_before=avg_cost_units(cost[trade.security_code], held),
        )
        if trade.side == "buy" and trade.quantity_units > 0:
            quantity[trade.security_code] += trade.quantity_units
            # `amount_units` 已是含费净现金流（解析层统一），不能再叠加费用字段。
            cost[trade.security_code] += abs(trade.amount_units)
        elif trade.side == "sell" and trade.quantity_units > 0:
            if held > 0:
                sold = min(trade.quantity_units, held)
                cost[trade.security_code] -= cost[trade.security_code] * sold // held
                quantity[trade.security_code] = held - sold
        elif trade.quantity_units > 0 and trade.amount_units == 0:
            quantity[trade.security_code] += trade.quantity_units
    return states


@dataclass(slots=True, frozen=True)
class PositionStep:
    """逐笔持仓快照（资产重放副产物；供 `trade_position_snapshot` 落库）。"""

    trade_id: str
    trade_date: date
    side: str
    security_code: str
    quantity_before_units: int
    quantity_after_units: int
    cost_before_units: int
    cost_after_units: int
    avg_cost_before_units: int | None
    avg_cost_after_units: int | None
    streak_start_date: date | None
    streak_first_buy_net_units: int | None


@dataclass(slots=True)
class PositionReplay:
    """holdings/成本域逐笔重放（唯一实现，资产重放直接复用）。

    * `alias`：可转债发债代码 → 上市代码（`build_bond_alias`）；
    * `rights`：配股前置校验（零金额无前置持仓按 broker_action）；
    * `fund_codes`：货基代码集合（现金等价物，不进持仓）。
    """

    alias: Mapping[str, str] = field(default_factory=dict)
    rights: RightsResolution | None = None
    fund_codes: frozenset[str] = frozenset()
    _category_of: Callable[[Trade], str] = category

    def _category(self, trade: Trade) -> str:
        return self.rights.category(trade) if self.rights is not None else self._category_of(trade)

    def run(self, trades: Iterable[Trade]) -> list[PositionStep]:
        quantity: dict[str, int] = defaultdict(int)
        cost: dict[str, int] = defaultdict(int)
        streak_start: dict[str, date] = {}
        streak_first_net: dict[str, int | None] = {}
        steps: list[PositionStep] = []

        for trade in stable_order(trades):
            raw_code = (trade.security_code or "").strip()
            if not raw_code or raw_code in self.fund_codes:
                continue
            code = canonical_code(self.alias, raw_code)
            trade_category = self._category(trade)
            before_qty = quantity[code]
            before_cost = cost[code]
            delta = holding_delta(
                trade_category, trade.quantity_units, amount_units=trade.amount_units
            )
            after_qty = before_qty
            if delta:
                # 超卖部分视同资金划转：持仓按 0 截断，不产生负持仓/负市值。
                after_qty = max(0, before_qty + delta)
                delta = after_qty - before_qty
                quantity[code] = after_qty
            if trade_category in COST_ADD_CATEGORIES and trade.amount_units != 0:
                cost[code] = before_cost + (-trade.amount_units)
            elif trade_category == "sell" and before_qty > 0 and delta < 0:
                cost[code] = max(0, before_cost + (before_cost * delta) // before_qty)
            after_cost = cost[code]

            row_streak_start: date | None
            row_streak_first_net: int | None
            if before_qty <= 0 < after_qty:
                streak_start[code] = trade.trade_date
                streak_first_net[code] = price_net(
                    ForwardTrade(
                        dedupe_key=trade.dedupe_key,
                        trade_id=trade.id,
                        version=trade.version,
                        side=trade.side,
                        d0=trade.trade_date,
                        price_units=trade.price_units,
                        amount_units=trade.amount_units,
                        quantity_units=trade.quantity_units,
                    )
                )
                row_streak_start = streak_start[code]
                row_streak_first_net = streak_first_net[code]
            elif after_qty <= 0:
                # 清仓行仍属于本段持仓：先固化本行 streak 再清空，供卖出侧特征取起点。
                row_streak_start = streak_start.pop(code) if code in streak_start else None
                row_streak_first_net = (
                    streak_first_net.pop(code) if code in streak_first_net else None
                )
            else:
                row_streak_start = streak_start.get(code)
                row_streak_first_net = streak_first_net.get(code)

            steps.append(
                PositionStep(
                    trade_id=trade.id,
                    trade_date=trade.trade_date,
                    side=trade.side,
                    security_code=code,
                    quantity_before_units=before_qty,
                    quantity_after_units=after_qty,
                    cost_before_units=before_cost,
                    cost_after_units=after_cost,
                    avg_cost_before_units=avg_cost_units(before_cost, before_qty),
                    avg_cost_after_units=avg_cost_units(after_cost, after_qty),
                    streak_start_date=row_streak_start,
                    streak_first_buy_net_units=row_streak_first_net,
                )
            )
        return steps


def asset_class_of(security_code: str) -> str:
    """`classify_symbol` → `stock/fund/bond/other`（快照行域过滤用）。"""
    return classify_symbol(security_code) or "other"


__all__ = [
    "PositionReplay",
    "PositionState",
    "PositionStep",
    "asset_class_of",
    "avg_cost_units",
    "position_states",
    "stable_order",
    "trade_order_key",
]
