"""对账桥接应用层（API-027）：FIFO 两套成本口径的桥接恒等式。

公式（INTERFACE §2.5 / PRD FR-R2.4）：

    residual = (initial_cash + initial_open_cost + cashflows + trading_pnl
                + dividends + interest - fees + other) - ending_value
    ending_value = ending_cash + open_cost

分类口径（INTERFACE §3.6，本文件实现时的两处必要澄清）：
- `buy/sell` 通过 FIFO 回合进入 `trading_pnl`（区间内 close_date 的 closed 回合
  `pnl - dividend` 之和），期末未平仓 lot 成本进 `open_cost`；
- `dividend` 计净股息、`interest` 计利息、`fee` 计正费用（amount 为负，取反）、
  `transfer` 计外部资金流；
- `broker_action`（券商行为）按金额计入外部资金流 `cashflows`：登记行金额为 0 时无影响；
  若账单确实带非 0 金额（如「申购还款」回款），必须作为外部现金流剔除出收益，否则会虚增
  收益并让桥接失衡；它不进 `other`，因此不产生残差、不触发降级；
- `new_stock/other/missing/NULL` 等未分类现金流进 `other` 并把状态降级为 `degraded`
  （打新冻结/解冻、对账补差等语义无法拆分，只能整体补差）；
- `rights`（配股缴款）**不进 other**：其缴款额已被 FIFO 计入买入 lot 成本
  （core `RIGHTS` 成本取 `abs(amount_units)`），再计一次会让恒等式双边重复；
- `bonus`（送转）零金额、不产生现金流，同样不参与分类；
- 货币基金是现金等价物：期初/期末现金都含货基余额，申赎不产生现金流（不重复计入
  收益），只有红利/利息（现金发放或再投份额的净额）才计入 `dividends`/`interest`。

现金锚点：
- 期初 = `period_start` 之前最后一条 `cash_balance`（`statement`）；缺失时用
  `period_start` 当日或之后第一条余额行反推（PRD FR-R2.1 / 附录 A1 的 `back_solved` 口径，
  见 `_initial_cash`）；
- 期末 = 区间内最后一条 `cash_balance`；区间内没有余额行时按
  `期初 + Σ区间现金流` 推导并降级；
- 完全没有 cash_balance（无任何锚点）→ `status="blocked"`，`balanced=False`，`residual=0`。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import cast

from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.clock import Clock
from stock_core.fifo import (
    BridgeIdentity,
    BridgeLedger,
    build_rounds,
    compute_bridge,
)
from stock_ledger.models import Trade
from stock_ledger.repositories.trades import TradeRepository

from stock_review.application.bond_alias import build_bond_alias
from stock_review.application.money_fund import (
    money_fund_codes,
    money_fund_oversells,
    money_fund_total_units,
    money_fund_value_units,
)
from stock_review.application.rebuild import trades_to_events
from stock_review.application.valuation import CASHFLOW_CATEGORIES as _CASHFLOW_CATEGORIES
from stock_review.application.valuation import category as _category
from stock_review.application.valuation import is_cash_anchor as _is_cash_anchor
from stock_review.application.valuation import is_cash_balance as _is_cash_balance

# 桥接容差：1 分（标度整数最小单位的 1 倍；金额全部是分）。
TOLERANCE_UNITS = 1

# 直接进入 FIFO 回合分类的类别（其余类别按 §3.6 单列）。
_ROUND_CATEGORIES: frozenset[str] = frozenset({"buy", "sell"})
# 不参与 bridge 分类的公司行为：rights 已进买入成本、bonus 零现金流（见模块 docstring）。
_NON_CASH_CATEGORIES: frozenset[str] = frozenset({"rights", "bonus"})


@dataclass(slots=True)
class BridgeResult:
    """API-027 返回体（金额全部为标度整数；接口层再转定点字符串）。"""

    period: str
    balanced: bool
    initial_cash_units: int
    initial_open_cost_units: int
    cashflows_units: int
    realized_pnl_units: int
    dividends_units: int
    interest_units: int
    fees_units: int
    other_units: int
    open_cost_units: int
    ending_value_units: int
    residual_units: int
    tolerance_units: int
    status: str
    data_as_of: datetime
    inputs_hash: str


def _blocked(period: str, clock: Clock) -> BridgeResult:
    """无任何现金锚点：桥接不可计算（零输入走 core 公式保证 inputs_hash 确定性）。"""
    identity = compute_bridge(BridgeLedger(initial_cash_units=0), tolerance_units=TOLERANCE_UNITS)
    return _to_result(period, identity, clock=clock, status="blocked", balanced=False)


def _to_result(
    period: str,
    identity: BridgeIdentity,
    *,
    clock: Clock,
    status: str,
    balanced: bool | None = None,
) -> BridgeResult:
    return BridgeResult(
        period=period,
        balanced=identity.balanced if balanced is None else balanced,
        initial_cash_units=identity.initial_cash_units,
        initial_open_cost_units=identity.initial_open_cost_units,
        cashflows_units=identity.cashflows_units,
        realized_pnl_units=identity.trading_pnl_units,
        dividends_units=identity.dividends_units,
        interest_units=identity.interest_units,
        fees_units=identity.fees_units,
        other_units=identity.other_units,
        open_cost_units=identity.open_cost_units,
        ending_value_units=identity.ending_value_units,
        residual_units=identity.residual_units,
        tolerance_units=identity.tolerance_units,
        status=status,
        data_as_of=clock.now(),
        inputs_hash=identity.inputs_hash,
    )


def _initial_cash(trades: list[Trade], period_start: date) -> tuple[int, str] | None:
    """期初现金锚点：返回 (期初现金, 来源)；全历史无余额行 → None（blocked）。

    来源口径（PRD 附录 A1 / API-Catalog API-032）：
    - `statement`：`period_start` 之前最后一条余额行，直接取余额；
    - `back_solved`：区间前无余额行时，取 `period_start` 当日或之后**第一条**余额行 B 反推
      （离锚点最近、推导链最短）：

        期初 = B.balance − B.amount − Σ{t.amount : period_start ≤ t.date 且 t 稳定序在 B 之前}

      B=全历史首行时 Σ 为空，退化为原「首行反推」口径。

    「余额行」只认 `is_cash_anchor`：零金额但有份额的行（货基红利发放/再投、送转、
    非交易过户）不改变券商现金，其「资金余额」列常为 0 占位，用作锚点会丢余额。
    """
    anchor_before: Trade | None = None
    anchor_after: Trade | None = None
    # 零金额份额行（货基红利发放/再投、送转、非交易过户）的「资金余额」是占位值，
    # 不能当锚点；只有全历史都没有可用锚点时才退回任意余额行（保持旧行为不 blocked）。
    candidates = [t for t in trades if _is_cash_anchor(t)]
    if not candidates:
        candidates = [t for t in trades if _is_cash_balance(t)]
    for trade in candidates:
        if trade.trade_date < period_start:
            anchor_before = trade  # 候选按稳定序升序，最后命中即区间前最近一条
        elif anchor_after is None:
            anchor_after = trade  # 区间当日或之后第一条
    if anchor_before is not None:
        return int(anchor_before.cash_balance_units or 0), "statement"
    if anchor_after is None:
        return None
    # 反推：B 行之前的现金（B.balance − B.amount）减去 [period_start, B) 内流水发生额。
    cash = int(anchor_after.cash_balance_units or 0) - anchor_after.amount_units
    for trade in trades:
        if trade is anchor_after:
            break
        if trade.trade_date >= period_start:
            cash -= trade.amount_units
    return cash, "back_solved"


def _fund_cash_net(trade: Trade, oversold_units: int) -> int:
    """货基行对现金合计的净额：券商资金变动 + 货基余额变动 + 超卖补记份额。"""
    return trade.amount_units + money_fund_value_units(trade) + oversold_units


def _ending_cash(
    trades: list[Trade], period_start: date, period_end: date, *, initial_cash: int
) -> tuple[int, str]:
    """期末现金：区间内最后一条**可作锚点**的余额；没有则按现金流推导（调用方据此降级）。

    零金额份额行（货基红利发放等）的余额列是占位值，不能作为期末锚点：真实案例里
    2026-10-27 收盘前最后一笔是货基红利发放（金额 0、余额 0），而上一行申购确认的
    余额是 101.15 元，误取 0 会让全历史桥接正好差 101.15 元并让 dashboard 降级。
    """
    balances_in_period = [
        trade
        for trade in trades
        if period_start <= trade.trade_date <= period_end and _is_cash_anchor(trade)
    ]
    if balances_in_period:
        return int(balances_in_period[-1].cash_balance_units or 0), "statement"
    period_net = sum(
        trade.amount_units for trade in trades if period_start <= trade.trade_date <= period_end
    )
    return initial_cash + period_net, "derived"


async def bridge_for_period(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date,
    period_end: date,
    clock: Clock,
    trades: list[Trade] | None = None,
) -> BridgeResult:
    """计算区间桥接恒等式（API-027）。

    读取截至 `period_end` 的全部未删除明细（FIFO 路径依赖要求全历史），
    再分别取期初/期末锚点与区间分类现金流。

    `trades` 可由调用方传入（必须已按 `balances_ordered` 同序且截至 `period_end`），
    供 /dashboard、/attribution 复用已加载的明细，避免 5 万笔重用户重复加载。
    """
    period = f"{period_start.year:04d}-{period_start.month:02d}"
    if trades is None:
        trades = cast(
            "list[Trade]",
            await TradeRepository(session).balances_ordered_rows(user_id, period_end=period_end),
        )
    if not any(_is_cash_balance(trade) for trade in trades):
        return _blocked(period, clock)

    initial = _initial_cash(trades, period_start)
    if initial is None:
        return _blocked(period, clock)
    initial_cash_broker, _anchor_source = initial

    # 区间前持仓成本（FIFO open lots）与区间内平仓损益、期末未平仓成本。
    # 可转债发债代码从全量明细派生别名后归一（设计 D3）：申购缴款与上市卖出配对，
    # 卖出的实现损益才能进 trading_pnl。
    bond_alias, _unresolved = build_bond_alias((t.security_code, t.security_name) for t in trades)
    # 货币基金 = 现金等价物（2.3 口径）：期初/期末现金都含货基余额；申赎是现金内部
    # 转换（不产生现金流），只有红利/利息（现金发放或再投份额）才计入收益。
    fund_codes = money_fund_codes(trades)
    # 货基超卖（赎回超余额、券商补记份额）经济实质是分红再投：计入收益，不留桥接残差。
    oversell_value = {item.trade_id: item.value_units for item in money_fund_oversells(trades)}
    initial_cash = initial_cash_broker + money_fund_total_units(trades, before=period_start)
    result_start = build_rounds(
        trades_to_events([t for t in trades if t.trade_date < period_start], bond_alias=bond_alias)
    )
    result_end = build_rounds(trades_to_events(trades, bond_alias=bond_alias))
    # 超卖未配对卖款已在期末现金里，但不计入期初、不算收益：桥接恒等式需要它出现在
    # 现金流一侧才能闭合。仅内部对账使用，资产表 `cashflow_units` 与前端都不标成资金划转。
    oversell_units = sum(
        error.proceeds_units
        for error in result_end.data_errors
        if error.kind == "oversell" and period_start <= error.trade_date <= period_end
    )
    initial_open_cost = sum(lot.cost_units for lot in result_start.open_lots)
    open_cost = sum(lot.cost_units for lot in result_end.open_lots)
    # 新引擎：round = 0→非0→0 仓位周期；open round 内含部分卖出的 fills（做T）。
    # realized_pnl 取所有 round（open+closed）中 close_date 在区间内的 fill 的交易损益。
    realized_pnl = sum(
        fill.pnl_units - fill.dividend_units
        for round_ in result_end.rounds
        for fill in round_.fills
        if period_start <= fill.close_date <= period_end
    )

    # 期末现金用与期初相同的锚点口径推导（超卖卖款已含在流水里，不额外补记）。
    ending_cash, cash_source = _ending_cash(
        trades, period_start, period_end, initial_cash=initial_cash_broker
    )
    # 期末现金 = 券商现金 + 货基余额（区间末当日收盘后的余额）。
    ending_cash += money_fund_total_units(trades, before=period_end + timedelta(days=1))
    degraded = cash_source != "statement"

    cashflows = oversell_units
    dividends = interest = fees = other = 0
    for trade in trades:
        if not (period_start <= trade.trade_date <= period_end):
            continue
        category = _category(trade)
        if (
            trade.security_code
            and trade.security_code in fund_codes
            and category not in _CASHFLOW_CATEGORIES
        ):
            # 货基：申赎是现金内部转换（amount 与余额变动相互抵消，净额为 0）；
            # 红利/利息（现金发放或再投份额）按净额计入收益，不产生桥接残差；
            # 超卖缺口由券商补记份额，等价于红利再投，同样计入收益。
            oversold = oversell_value.get(trade.id, 0)
            extra = _fund_cash_net(trade, oversold)
            if extra:
                if oversold or category == "dividend":
                    dividends += extra
                elif category == "interest":
                    interest += extra
                elif category == "fee":
                    fees += -extra
                else:
                    other += extra
                    degraded = True
            continue
        if category in _ROUND_CATEGORIES or category in _NON_CASH_CATEGORIES:
            continue
        if category == "new_stock":
            # 有份额的打新缴款已按买入计入 FIFO lot 成本（engine NEW_STOCK），再进 other
            # 会重复扣减；无份额的冻结/解冻等仍按未分类现金流进 other 并降级。
            if trade.quantity_units > 0:
                continue
            other += trade.amount_units
            degraded = True
        elif category == "dividend":
            dividends += trade.amount_units
        elif category == "interest":
            interest += trade.amount_units
        elif category == "fee":
            # fee 行 amount 为负（资金流出），桥接公式里 fees 是正数费用。
            fees += -trade.amount_units
        elif category in _CASHFLOW_CATEGORIES:
            # transfer（资金划转）与 broker_action（券商行为，金额非 0 时即真实回款）
            # 都是外部现金流，不计入投资收益。
            cashflows += trade.amount_units
        else:
            other += trade.amount_units
            degraded = True

    identity = compute_bridge(
        BridgeLedger(
            initial_cash_units=initial_cash,
            initial_open_cost_units=initial_open_cost,
            ending_cash_units=ending_cash,
            cashflows_units=cashflows,
            trading_pnl_units=realized_pnl,
            dividends_units=dividends,
            interest_units=interest,
            fees_units=fees,
            other_units=other,
            ending_cash_source=cash_source,
            open_cost_units=open_cost,
        ),
        tolerance_units=TOLERANCE_UNITS,
    )
    return _to_result(period, identity, clock=clock, status="degraded" if degraded else "ok")


__all__ = ["TOLERANCE_UNITS", "BridgeResult", "bridge_for_period"]
