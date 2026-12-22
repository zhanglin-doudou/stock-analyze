"""唯一重放原语（T-CS-02）：稳定序 / 均价 / PositionReplay / position_values。"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

from stock_review.application.replay import (
    PositionReplay,
    avg_cost_units,
    position_states,
    stable_order,
    trade_order_key,
)
from stock_review.application.valuation import position_values, total_market_value

D = date(2026, 5, 12)


def _trade(
    trade_id: str,
    *,
    line_no: int,
    side: str,
    category: str,
    quantity_units: int,
    amount_units: int,
    trade_date: date = D,
    security_code: str = "600519",
    security_name: str = "贵州茅台",
    price_units: int = 0,
) -> Any:
    return SimpleNamespace(
        id=trade_id,
        dedupe_key=f"ddk_{trade_id}",
        version=1,
        trade_date=trade_date,
        line_no=line_no,
        summary="证券买入" if side == "buy" else "证券卖出",
        security_code=security_code,
        security_name=security_name,
        side=side,
        category=category,
        quantity_units=quantity_units,
        price_units=price_units,
        amount_units=amount_units,
        commission_units=0,
        stamp_tax_units=0,
        other_fee_units=0,
    )


def _steps(trades: list[Any], **kwargs: Any) -> list[Any]:
    return PositionReplay(**kwargs).run(trades)


def test_stable_order_same_day_uses_line_no_before_side() -> None:
    """同日「先卖后买」：行号决定顺序，不能因 ULID 随机段把买入排到卖出前。"""
    prior = _trade(
        "trd_prior",
        line_no=1,
        side="buy",
        category="buy",
        quantity_units=10_000,
        amount_units=-100_000,
        trade_date=date(2026, 5, 11),
    )
    sell = _trade(
        "trd_sell",
        line_no=1709,
        side="sell",
        category="sell",
        quantity_units=10_000,
        amount_units=120_000,
    )
    buy = _trade(
        "trd_buy",
        line_no=1712,
        side="buy",
        category="buy",
        quantity_units=5_000,
        amount_units=-60_000,
    )
    assert [trade.id for trade in stable_order([buy, sell, prior])] == [
        "trd_prior",
        "trd_sell",
        "trd_buy",
    ]
    steps = _steps([buy, sell, prior])
    reopen = next(step for step in steps if step.trade_id == "trd_buy")
    assert reopen.quantity_before_units == 0
    assert reopen.streak_start_date == D


def test_stable_order_same_day_buy_first_when_line_no_smaller() -> None:
    """同日「先买后卖」：买入行号更小则先加仓，卖出只覆盖部分持仓。"""
    prior = _trade(
        "trd_prior",
        line_no=1,
        side="buy",
        category="buy",
        quantity_units=10_000,
        amount_units=-100_000,
        trade_date=date(2026, 5, 11),
    )
    buy = _trade(
        "trd_buy",
        line_no=100,
        side="buy",
        category="buy",
        quantity_units=10_000,
        amount_units=-120_000,
    )
    sell = _trade(
        "trd_sell",
        line_no=101,
        side="sell",
        category="sell",
        quantity_units=15_000,
        amount_units=180_000,
    )
    steps = _steps([sell, prior, buy])
    buy_step = next(step for step in steps if step.trade_id == "trd_buy")
    sell_step = next(step for step in steps if step.trade_id == "trd_sell")
    assert buy_step.quantity_before_units == 10_000
    assert buy_step.quantity_after_units == 20_000
    assert sell_step.quantity_before_units == 20_000
    assert sell_step.quantity_after_units == 5_000
    # 卖出按比例结转成本：220000 分 × 15000/20000 = 165000，剩余 55000。
    assert sell_step.cost_after_units == 55_000


def test_position_replay_merges_convertible_bond_alias() -> None:
    """可转债发债代码归并到上市代码：持仓/成本合并为一只是同一 identity。"""
    subscription = _trade(
        "trd_sub",
        line_no=1,
        side="buy",
        category="buy",
        quantity_units=10_000,
        amount_units=-100_000,
        security_code="754019",
        security_name="曙26发债",
    )
    listed = _trade(
        "trd_listed",
        line_no=2,
        side="buy",
        category="buy",
        quantity_units=10_000,
        amount_units=-110_000,
        security_code="113708",
        security_name="曙26转债",
    )
    steps = _steps([subscription, listed], alias={"754019": "113708"})
    assert [step.security_code for step in steps] == ["113708", "113708"]
    assert steps[-1].quantity_after_units == 20_000
    assert steps[-1].cost_after_units == 210_000


def test_position_replay_oversell_truncates_to_zero() -> None:
    """超卖按 0 截断：不产生负持仓/负成本，之后重新买入开启新 streak。"""
    buy = _trade(
        "trd_buy",
        line_no=1,
        side="buy",
        category="buy",
        quantity_units=10_000,
        amount_units=-100_000,
        trade_date=date(2026, 5, 11),
    )
    sell = _trade(
        "trd_sell",
        line_no=2,
        side="sell",
        category="sell",
        quantity_units=15_000,
        amount_units=180_000,
    )
    steps = _steps([buy, sell])
    assert steps[-1].quantity_after_units == 0
    assert steps[-1].cost_after_units == 0
    # 清仓行仍属于本段持仓：保留开仓日与首买净价，供卖出侧特征取起点。
    assert steps[-1].streak_start_date == date(2026, 5, 11)
    assert steps[-1].streak_first_buy_net_units is not None


def test_position_replay_zero_cost_basis_keeps_zero_avg() -> None:
    """0 成本（纯送转）不是未知成本：qty>0 时均价按 0 返回，不伪造 None。"""
    bonus = _trade(
        "trd_bonus",
        line_no=1,
        side="buy",
        category="bonus",
        quantity_units=10_000,
        amount_units=0,
    )
    steps = _steps([bonus])
    assert steps[-1].quantity_after_units == 10_000
    assert steps[-1].cost_after_units == 0
    assert steps[-1].avg_cost_after_units == 0


def test_position_replay_partial_sell_and_full_close() -> None:
    """部分卖出按比例结转；清仓后 qty/cost/均价/streak 全部归零。"""
    buy = _trade(
        "trd_buy",
        line_no=1,
        side="buy",
        category="buy",
        quantity_units=10_000,
        amount_units=-100_000,
        trade_date=date(2026, 5, 11),
    )
    partial = _trade(
        "trd_partial",
        line_no=2,
        side="sell",
        category="sell",
        quantity_units=4_000,
        amount_units=60_000,
    )
    close = _trade(
        "trd_close",
        line_no=3,
        side="sell",
        category="sell",
        quantity_units=6_000,
        amount_units=90_000,
    )
    steps = _steps([buy, partial, close])
    assert steps[1].quantity_after_units == 6_000
    assert steps[1].cost_after_units == 60_000
    assert steps[2].quantity_after_units == 0
    assert steps[2].cost_after_units == 0
    assert steps[2].avg_cost_after_units is None
    assert steps[2].streak_start_date == date(2026, 5, 11)
    assert steps[2].streak_first_buy_net_units is not None


def test_position_replay_multiple_adds_and_streak_first_net() -> None:
    """多笔加仓累加成本；streak 首买净价只在 0→正时记录，不随后续加仓改变。"""
    first = _trade(
        "trd_first",
        line_no=1,
        side="buy",
        category="buy",
        quantity_units=10_000,
        amount_units=-100_500,
        trade_date=date(2026, 5, 10),
    )
    second = _trade(
        "trd_second",
        line_no=2,
        side="buy",
        category="buy",
        quantity_units=10_000,
        amount_units=-120_000,
        trade_date=date(2026, 5, 11),
    )
    steps = _steps([first, second])
    assert steps[-1].quantity_after_units == 20_000
    assert steps[-1].cost_after_units == 220_500
    # 首买净价 = 100500 分 / 10000 股（1 股）→ 1_005_000_000（1005.00）。
    assert steps[-1].streak_start_date == date(2026, 5, 10)
    assert steps[-1].streak_first_buy_net_units == 1_005_000_000
    # 均价 = 220500 × 1e8 // 20000 = 1_102_500_000（1102.50）。
    assert steps[-1].avg_cost_after_units == 1_102_500_000


def test_avg_cost_units_floors_and_handles_zero_qty() -> None:
    assert avg_cost_units(100_000, 30_000) == 333_333_333
    assert avg_cost_units(0, 10_000) == 0
    assert avg_cost_units(100, 0) is None


def test_position_states_round_domain_and_trade_order_key() -> None:
    """回合域顺序按 line_no 破平局；共享实现与两处旧私有函数逐位一致。"""
    sell = _trade(
        "trd_sell",
        line_no=1,
        side="sell",
        category="sell",
        quantity_units=10_000,
        amount_units=120_000,
    )
    buy = _trade(
        "trd_buy",
        line_no=2,
        side="buy",
        category="buy",
        quantity_units=10_000,
        amount_units=-100_000,
    )
    assert [trade.id for trade in sorted([buy, sell], key=trade_order_key)] == [
        "trd_sell",
        "trd_buy",
    ]
    states = position_states([buy, sell])
    assert states["trd_sell"].qty_before == 0
    assert states["trd_buy"].qty_before == 0


def test_position_values_splits_market_cost_and_new_stock() -> None:
    """逐标的估值：行情/成本兜底/新股兜底/缺行情四类边界。"""
    holdings = {"600519": 10_000, "019547": 20_000, "301999": 5_000, "000001": 10_000}
    ladder = {"600519": [(D, 1_000_000)]}
    values, missing = position_values(
        holdings,
        ladder,
        D,
        cost_basis={"019547": 200_000, "301999": 50_000},
        new_stock_codes={"301999"},
    )
    assert missing == ["000001"]
    assert values["600519"].source == "market"
    assert values["600519"].market_value_units == 10_000 * 1_000_000 // 10**8
    assert values["019547"].source == "cost"
    assert values["019547"].market_value_units == 200_000
    assert values["301999"].source == "new_stock_cost"
    total, missing_again, cost_fallback, stock_fallback = total_market_value(
        holdings,
        ladder,
        D,
        cost_basis={"019547": 200_000, "301999": 50_000},
        new_stock_codes={"301999"},
    )
    assert missing_again == ["000001"]
    assert total == sum(item.market_value_units for item in values.values())
    assert cost_fallback == ["019547"]
    assert stock_fallback == ["301999"]
