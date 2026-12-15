"""期间外部资金流与净收益：`period_summary` / `nav_summary` 共用的唯一口径。

真实数据来源：账本流水（`ledger.trade`）中账单分类为「资金划转」（`transfer`）与
「券商行为」（`broker_action`，金额非 0 时即真实回款）的行。**不用资产差反推转账**：
没有任何账单流水时返回 `None`（由调用方补 missing code），绝不拿 0 或估计值冒充。

窗口：`(期初快照日, 期末快照日]`。期初快照代表该日收盘后的状态，因此窗口从次日开始，
这样「期初 + 净转入 + 其他外部资金流 + 净收益 = 期末」才能严格成立。

分类：
- 银证净转入 `net_transfer`：摘要命中银行/银证/存管/跨行转账关键词的资金划转行，
  正=净转入，负=净转出；打新冻结/解冻/退款、省心投申购确认等**不属于**银证转账；
- 其他外部资金流 `net_other_cashflow`：同窗口内其余外部资金腿（打新资金腿、券商行为
  回款、用户自定义分类的资金划转等），同样不计入投资收益。

净收益（金额口径）：

    pnl = 期末总资产 − 期初总资产 − 银证净转入 − 其他外部资金流

`pnl` 与区间 TWR 的口径差异：TWR 是逐日收益率的时间加权复合，`pnl` 是金额口径；
资金进出会让两者在极端情况下方向不同，调用方用 `signs_consistent` 显式标注。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy.ext.asyncio import AsyncSession
from stock_ledger.models import Trade
from stock_ledger.parsers.columns import TRANSFER_SUMMARY_KEYWORDS
from stock_ledger.repositories.trades import TradeRepository

from stock_review.application.valuation import CASHFLOW_CATEGORIES, category

#: 银证/存管/跨行转账摘要关键词：与解析器同源，并补上分类规则里的跨行转账。
BANK_TRANSFER_KEYWORDS: tuple[str, ...] = (
    *TRANSFER_SUMMARY_KEYWORDS,
    "跨行转入",
    "跨行转出",
)

#: 数据源状态：ledger=有账单流水（0 是有效值）；missing=全历史无账单（不可判定）。
SOURCE_LEDGER = "ledger"
SOURCE_MISSING = "missing"


@dataclass(frozen=True, slots=True)
class PeriodCashFlows:
    """期间外部资金流（标度整数）；`source=missing` 时两个金额均为 None。"""

    net_transfer_units: int | None
    net_other_units: int | None
    transfer_rows: int
    source: str

    @property
    def available(self) -> bool:
        return self.source == SOURCE_LEDGER

    @property
    def external_units(self) -> int | None:
        if not self.available:
            return None
        return (self.net_transfer_units or 0) + (self.net_other_units or 0)


def is_bank_transfer(trade: Trade) -> bool:
    """该流水是否「银行 ↔ 证券」的真实转账（不含打新资金腿等内部资金动作）。"""
    if category(trade) != "transfer":
        return False
    summary = (trade.summary or "").replace(" ", "").replace("\u3000", "")
    return any(keyword in summary for keyword in BANK_TRANSFER_KEYWORDS)


def summarize_period_flows(trades: Sequence[Trade], *, start: date, end: date) -> PeriodCashFlows:
    """窗口 `(start, end]` 的外部资金流汇总（纯计算，无 I/O）。

    `trades` 只包含截至期末快照的流水；没有任何流水即视为数据源缺失。
    """
    if not trades:
        return PeriodCashFlows(None, None, 0, SOURCE_MISSING)
    net_transfer = 0
    net_other = 0
    rows = 0
    for trade in trades:
        if not (start < trade.trade_date <= end):
            continue
        trade_category = category(trade)
        if trade_category not in CASHFLOW_CATEGORIES:
            continue
        rows += 1
        if trade_category == "transfer" and is_bank_transfer(trade):
            net_transfer += trade.amount_units
            continue
        net_other += trade.amount_units
    return PeriodCashFlows(net_transfer, net_other, rows, SOURCE_LEDGER)


def compute_pnl_units(
    *,
    begin_total_units: int | None,
    end_total_units: int | None,
    flows: PeriodCashFlows,
) -> int | None:
    """金额口径净收益；期初/期末或数据源缺失时返回 None。"""
    if begin_total_units is None or end_total_units is None or not flows.available:
        return None
    return (
        end_total_units
        - begin_total_units
        - (flows.net_transfer_units or 0)
        - (flows.net_other_units or 0)
    )


def signs_consistent(pnl_units: int | None, twr_units: int | None) -> bool | None:
    """净收益与区间 TWR 方向是否一致；任一缺失返回 None，0 视为中性。"""
    if pnl_units is None or twr_units is None:
        return None
    if pnl_units > 0:
        return twr_units >= 0
    if pnl_units < 0:
        return twr_units <= 0
    return True


async def load_period_flows(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    start: date,
    end: date,
) -> PeriodCashFlows:
    """只读窗口流水；全历史无账单 → `missing`（不伪造 0）。

    窗口内没有资金腿但账本有其他流水时返回 0：安静月份没有转账是有效结论，
    不是数据缺失。
    """
    repository = TradeRepository(session)
    window = await repository.balances_ordered(
        user_id, period_start=start + timedelta(days=1), period_end=end
    )
    if window:
        return summarize_period_flows(window, start=start, end=end)
    if await repository.first_bill(user_id) is None:
        return PeriodCashFlows(None, None, 0, SOURCE_MISSING)
    # 账本有流水但窗口内没有资金腿：本期没有银证转账是有效结论，不是数据缺失。
    return PeriodCashFlows(0, 0, 0, SOURCE_LEDGER)


__all__ = [
    "BANK_TRANSFER_KEYWORDS",
    "SOURCE_LEDGER",
    "SOURCE_MISSING",
    "PeriodCashFlows",
    "compute_pnl_units",
    "is_bank_transfer",
    "load_period_flows",
    "signs_consistent",
    "summarize_period_flows",
]
