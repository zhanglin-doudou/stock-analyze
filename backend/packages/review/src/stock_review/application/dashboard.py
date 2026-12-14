"""Dashboard 聚合视图（Period2-12 / API-084）：资产概览 + 历史概览。

口径（docs/architecture/2026-10-28-dashboard.md）：
* 资产概览 headline = 最新 ``asset_daily`` 行（``trade_date <= today``），**不自动构建**；
* 历史概览 = 全历史：已平仓回合计数/最赚最亏 + ``asset_daily`` 日收益的回撤；
* 年度指标区间 = ``as_of`` 所在年份年初 → ``as_of``（低频投资者月度样本不足，
  看板改用年度口径）；``legacy_period`` 保留（最近有流水/回合的月份）兼容旧前端；
* 所有金额/比率保持标度整数，格式化只在 API 边界做；blocked/missing 一律 ``None``，
  绝不用 0 冒充缺失。

本模块只读（不写表、不触发 job）；时间只来自注入的 ``Clock``。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import TYPE_CHECKING, cast

from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.clock import Clock
from stock_contracts.constants import SCALE_RATIO
from stock_contracts.errors import ApiError
from stock_core.insights.calendar import holding_trading_days
from stock_core.stats.drawdown import DrawdownFamily, drawdown_family
from stock_core.values import Money
from stock_ledger.models import Trade
from stock_ledger.repositories.quarantine import QuarantineRepository
from stock_ledger.repositories.trades import TradeRepository
from stock_platform.obs import get_logger

from stock_review.application.assets import (
    STATE_BLOCKED,
    STATE_MISSING,
    STATE_STALE,
    AssetBuildState,
    get_asset_build_state,
)
from stock_review.application.bond_alias import build_bond_alias, canonical_code
from stock_review.application.bridge import bridge_for_period
from stock_review.application.money_fund import (
    money_fund_codes,
    money_fund_oversells,
    money_fund_value_units,
)
from stock_review.application.portfolio import (
    HOLDINGS_MAX,
    Holding,
    current_streak_first_buys,
    holdings_at,
    ratio_units,
)
from stock_review.application.valuation import (
    CASHFLOW_CATEGORIES,
    category,
)
from stock_review.metrics.datasets import DEFAULT_BENCHMARK, benchmark_fetch_symbol
from stock_review.metrics.defs._common import fee_breakdown
from stock_review.metrics.views import TradeView
from stock_review.models import AssetDaily, Round
from stock_review.repositories.assets import AssetRepository
from stock_review.repositories.rounds import RoundRepository

if TYPE_CHECKING:
    from stock_platform.ports import MarketDataSource

log = get_logger("stock_review.dashboard")

DASHBOARD_VERSION = "1.1"
MDD_MIN_OBS = 60

STATUS_BLOCKED = "blocked"
STATUS_MISSING = "missing"
STATUS_INSUFFICIENT = "insufficient"
STATUS_STALE = "stale"
STATUS_DEGRADED = "degraded"
STATUS_OK = "ok"

# 页面状态优先级：blocked > missing > insufficient > stale > degraded > ok。
_STATUS_PRIORITY: dict[str, int] = {
    STATUS_BLOCKED: 0,
    STATUS_MISSING: 1,
    STATUS_INSUFFICIENT: 2,
    STATUS_STALE: 3,
    STATUS_DEGRADED: 4,
    STATUS_OK: 5,
}

# 缺失项错误码（前端/验收逐项断言；未知码按文案展示）。
MISSING_BUILD = "DASHBOARD_ASSET_MISSING"
MISSING_BLOCKED = "DASHBOARD_ASSET_BLOCKED"
MISSING_STALE = "DASHBOARD_STALE"
MISSING_TOTAL_PROFIT = "DASHBOARD_TOTAL_PROFIT_UNAVAILABLE"
MISSING_MAX_INVESTED = "DASHBOARD_MAX_INVESTED_COST_MISSING"
MISSING_MDD_INSUFFICIENT = "DASHBOARD_MDD_INSUFFICIENT"
MISSING_MDD_UNRELIABLE = "DASHBOARD_MDD_UNRELIABLE"
MISSING_MDD_GAPS = "DASHBOARD_MDD_GAPS"
MISSING_HOLDINGS_TRUNCATED = "DASHBOARD_HOLDINGS_TRUNCATED"
MISSING_HOLDING_PRICE = "DASHBOARD_HOLDING_PRICE_MISSING"
MISSING_HOLDINGS_MISMATCH = "DASHBOARD_HOLDINGS_MISMATCH"
MISSING_NO_CLOSED_ROUNDS = "DASHBOARD_NO_CLOSED_ROUNDS"
MISSING_BILL_RANGE = "DASHBOARD_BILL_RANGE_MISSING"
MISSING_INITIAL_CAPITAL = "DASHBOARD_INITIAL_CAPITAL_MISSING"
MISSING_ANNUALIZED_RETURN = "DASHBOARD_ANNUALIZED_RETURN_UNAVAILABLE"


@dataclass(slots=True, frozen=True)
class DashboardMissing:
    """一个缺失/降级字段（``null`` 的机读原因）。"""

    field: str
    code: str
    reason: str
    what_to_do: str


# 持仓数据结构由 ``portfolio.Holding`` 提供，dashboard 只保留旧类名兼容引用。
DashboardHolding = Holding


@dataclass(slots=True, frozen=True)
class DashboardRoundBrief:
    """最赚/最亏列表的一行。"""

    round_id: str
    security_code: str
    security_name: str
    close_date: date
    pnl_units: int
    return_rate_units: int
    holding_days: int


@dataclass(slots=True, frozen=True)
class DashboardTradeCountBrief:
    """交易次数 Top3 的一行（流水 buy/sell 行数 + 个股累计收益/总费用）。"""

    security_code: str
    security_name: str
    buy_count: int
    sell_count: int
    trade_count: int
    pnl_units: int | None
    total_fees_units: int


@dataclass(slots=True, frozen=True)
class DashboardMaxDrawdown:
    """全历史最大回撤区间（有效段内；blocked/degraded 不跨断链拼接）。"""

    from_date: date | None
    to_date: date | None
    duration_days: int | None
    duration_obs: int | None
    recovery_days: int | None
    recovery_censored: bool
    mdd_units: int | None
    n_obs: int
    sample_status: str
    reason: str | None


@dataclass(slots=True, frozen=True)
class DashboardAssetOverview:
    status: str
    holdings: list[DashboardHolding]
    market_value_units: int | None
    cash_units: int | None
    total_assets_units: int | None
    position_ratio_units: int | None
    total_profit_units: int | None
    max_invested_cost_units: int | None
    max_cost_return_ratio_units: int | None
    total_fees_units: int | None
    # 账单覆盖区间与桥接期初资金（initial_cash + initial_open_cost）。
    bill_start_date: date | None
    bill_end_date: date | None
    initial_capital_units: int | None
    # 全历史峰值成本 CAGR（scale=8）。
    annualized_return_ratio_units: int | None


@dataclass(slots=True, frozen=True)
class DashboardHistoryOverview:
    status: str
    closed_security_count: int
    closed_round_count: int
    win_count: int
    loss_count: int
    flat_count: int
    win_ratio_units: int | None
    loss_ratio_units: int | None
    flat_ratio_units: int | None
    max_profit_units: int | None
    max_profit_round: DashboardRoundBrief | None
    max_profit_cost_ratio_units: int | None
    top_rounds: list[DashboardRoundBrief]
    bottom_rounds: list[DashboardRoundBrief]
    # 持仓时长 Top3（已平仓回合按 holding_days 降序）与交易次数 Top3（按证券代码聚合）。
    top_holding_rounds: list[DashboardRoundBrief]
    top_trade_counts: list[DashboardTradeCountBrief]
    max_drawdown: DashboardMaxDrawdown


@dataclass(slots=True, frozen=True)
class DashboardResult:
    """API-084 应用层结果（全部标度整数/日期）。"""

    as_of: date
    data_as_of: date | None
    legacy_period: str
    metrics_period: str
    metrics_period_start: date
    metrics_period_end: date
    status: str
    build_state: str
    definition_version: str
    # 只读构建摘要（与 `GET /assets` 的 build 块同源）：前端跨页去重用同一份指纹字段。
    build: AssetBuildState

    asset: DashboardAssetOverview
    history: DashboardHistoryOverview
    missing: list[DashboardMissing]
    inputs_hash: str
    assumptions: dict[str, str] = field(default_factory=dict)


def _peak_transfer_cost(trades: list[Trade]) -> int | None:
    """资金划转峰值转入成本：累计净转入（转入 + / 转出 -）的历史峰值。

    峰值 <= 0（从未净转入）→ None，不伪造 0；收益率分母统一用它。
    """
    running = 0
    peak = 0
    for trade in trades:
        if category(trade) == "transfer":
            running += trade.amount_units
            peak = max(peak, running)
    return peak if peak > 0 else None


def _overall_status(*statuses: str) -> str:
    return min(statuses, key=lambda item: _STATUS_PRIORITY.get(item, 99))


def _first_cash_gap(series: list[AssetDaily], trades: list[Trade]) -> tuple[date, date, int] | None:
    """资产表现金与已入账流水的第一个缺口：``(缺口日, 缺口前最后流水日, 缺口金额)``。

    现金优先取账单余额（``balance_override``），否则累加上日现金；因此「本行现金 −
    （上一条可用行现金 + 期间流水合计）」不为零，说明有一批流水既没入账、又被余额
    「接回」了——这正是桥接残差的来源。blocked 行现金不可用，跳过且不重置基准。

    资产表现金含货基余额，而货基红利/再投行金额为 0、以份额增加现金；不把份额变动
    折算成金额补进当日流水，这些天会被误判成缺口（真实案例：2025-04-30 的 0.85 元
    其实是三只货基的红利份额，不是漏记流水）。货基超卖同理：赎回超过余额的部分由
    券商补记份额、计入当日收益，必须按资产构建同一套份额正推补回缺口金额。
    """
    fund_codes = money_fund_codes(trades)
    oversell_value = {item.trade_id: item.value_units for item in money_fund_oversells(trades)}
    day_deltas: dict[date, int] = {}
    for trade in trades:
        delta = trade.amount_units
        if trade.security_code and trade.security_code in fund_codes:
            delta += money_fund_value_units(trade)
            delta += oversell_value.get(trade.id, 0)
        day_deltas[trade.trade_date] = day_deltas.get(trade.trade_date, 0) + delta
    ordered = sorted(day_deltas.items())
    index = 0
    pending = 0
    last_flow_day: date | None = None
    anchor_flow_day: date | None = None
    previous_cash: int | None = None
    for row in series:
        while index < len(ordered) and ordered[index][0] <= row.trade_date:
            last_flow_day, delta = ordered[index]
            pending += delta
            index += 1
        if row.status == "blocked":
            continue
        if previous_cash is not None and anchor_flow_day is not None:
            gap = int(row.cash_units or 0) - (previous_cash + pending)
            if abs(gap) > 1:
                return row.trade_date, anchor_flow_day, gap
        previous_cash = int(row.cash_units or 0)
        anchor_flow_day = last_flow_day
        pending = 0
    return None


def _legacy_period(trades: list[Trade], rounds: list[Round], clock: Clock) -> str:
    """最近有流水/回合的月份（demo=2026-06）；无任何数据时回退当前月。"""
    candidates: list[date] = [trade.trade_date for trade in trades]
    candidates.extend(
        round_.close_date or round_.open_date
        for round_ in rounds
        if (round_.close_date or round_.open_date) is not None
    )
    latest = max(candidates) if candidates else clock.today()
    return f"{latest.year:04d}-{latest.month:02d}"


def _annual_period(as_of: date) -> tuple[str, date, date]:
    """看板年度指标区间：`as_of` 所在年份 1/1 → `as_of`（闭区间）。"""
    return f"{as_of.year:04d}", date(as_of.year, 1, 1), as_of


def _round_brief(round_: Round) -> DashboardRoundBrief:
    return DashboardRoundBrief(
        round_id=round_.id,
        security_code=round_.security_code,
        security_name=round_.security_name,
        close_date=round_.close_date or round_.open_date,
        pnl_units=round_.pnl_units,
        return_rate_units=round_.return_rate_units,
        holding_days=round_.holding_days,
    )


async def _holdings_at(
    trades: list[Trade],
    *,
    as_of: date,
    market_data: MarketDataSource,
) -> tuple[list[DashboardHolding], list[str], list[str], bool]:
    """薄包装（兼容既有单测）；实现与 ``/sectors/overview`` 共用 ``portfolio.holdings_at``。"""
    return await holdings_at(trades, as_of=as_of, market_data=market_data)


async def _load_trading_calendar(
    market_data: MarketDataSource,
    *,
    start: date,
    end: date,
) -> tuple[date, ...]:
    """真实 A 股交易日历（基准 ``hs300_tr`` 日线日期集合，升序去重）。

    与回合洞察 ``holding_trading_days`` 同源；基准取数失败时降级为空日历
    （持仓天数全 null，不伪造 0、不阻断看板其余字段）。
    """
    bench_symbol = benchmark_fetch_symbol(DEFAULT_BENCHMARK, market_data)
    try:
        bars = await market_data.get_daily_bars([bench_symbol], start, end)
    except ApiError:
        return ()
    return tuple(sorted({bar.trade_date for bar in bars}))


async def _enrich_holding_days(
    holdings: list[DashboardHolding],
    *,
    trades: list[Trade],
    bond_alias: dict[str, str],
    as_of: date,
    market_data: MarketDataSource,
) -> list[DashboardHolding]:
    """给每只持仓补 ``holding_trading_days``（真实日历，从当前持仓首买计到快照日）。

    与回合洞察的 ``holding_trading_days`` 同一计数逻辑；首买日由流水同口径推导
    （``current_streak_first_buys``），不依赖回合是否已重建。日历或首买缺失 → None。
    """
    if not holdings or not trades:
        return holdings
    first_buys = current_streak_first_buys(trades, as_of=as_of, bond_alias=bond_alias)
    if not first_buys:
        return holdings
    calendar = await _load_trading_calendar(market_data, start=trades[0].trade_date, end=as_of)
    return [
        replace(
            item,
            holding_trading_days=(
                holding_trading_days(calendar, first_buys[item.security_code], as_of)
                if item.security_code in first_buys
                else None
            ),
        )
        for item in holdings
    ]


def _next_workday(day: date) -> date:
    """下一个应写资产行的日期（跳过周六/周日，与资产表口径一致）。"""
    nxt = day + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt


def _drawdown_segments(
    series: list[AssetDaily],
) -> tuple[list[tuple[list[date], list[int]]], bool, int]:
    """把资产序列切成连续有效段：``(segments, has_gaps, valid_obs)``。

    接受 ``status=ok/degraded`` 且 ``daily_return`` 非 NULL；degraded 行代表估值降级
    （如新股待上市按成本、债券缺行情按成本），日收益仍然有效，不应断链。只有
    blocked/NULL 行以及日期不连续（缺一天）才会断链，绝不跨断链拼接。

    序列**开头**的不可用行不算断链：首日 `prev_total=0`，日收益在数学上无法定义
    （锚点行），它是回撤序列的起点而非缺口。只有出现过有效观测之后的中途不可用行
    才记 ``has_gaps``，避免把正常锚点误报成 ``DASHBOARD_MDD_GAPS``。
    """
    segments: list[tuple[list[date], list[int]]] = []
    dates: list[date] = []
    returns: list[int] = []
    has_gaps = False
    previous: date | None = None
    valid_obs = 0

    for row in series:
        usable = row.status in {"ok", "degraded"} and row.daily_return_units is not None
        if not usable:
            # 已开始观测后出现不可用行 → 断链；序列开头的锚点行按起点处理。
            if valid_obs:
                has_gaps = True
                if dates:
                    segments.append((dates, returns))
                    dates, returns = [], []
            previous = None
            continue
        if previous is not None and row.trade_date != _next_workday(previous):
            has_gaps = True
            if dates:
                segments.append((dates, returns))
                dates, returns = [], []
        dates.append(row.trade_date)
        returns.append(int(row.daily_return_units or 0))
        valid_obs += 1
        previous = row.trade_date
    if dates:
        segments.append((dates, returns))
    return segments, has_gaps, valid_obs


def _max_drawdown(
    series: list[AssetDaily],
) -> tuple[DashboardMaxDrawdown, list[DashboardMissing], bool]:
    """全历史最大回撤 + 缺失项；返回 ``(结果, missing, has_gaps)``。"""
    segments, has_gaps, valid_obs = _drawdown_segments(series)

    if valid_obs == 0:
        return (
            DashboardMaxDrawdown(
                from_date=None,
                to_date=None,
                duration_days=None,
                duration_obs=None,
                recovery_days=None,
                recovery_censored=False,
                mdd_units=None,
                n_obs=0,
                sample_status=STATUS_BLOCKED,
                reason="没有可用的有效日收益（资产表未构建或全部阻断）",
            ),
            [
                DashboardMissing(
                    field="history_overview.max_drawdown",
                    code=MISSING_MDD_INSUFFICIENT,
                    reason="没有有效日收益，无法计算历史回撤。",
                    what_to_do="先到资产页构建资产表，并修复阻断日期。",
                )
            ],
            has_gaps,
        )

    if valid_obs < MDD_MIN_OBS:
        insufficient_missing = [
            DashboardMissing(
                field="history_overview.max_drawdown",
                code=MISSING_MDD_INSUFFICIENT,
                reason=f"有效观测仅 {valid_obs} 天，不足 {MDD_MIN_OBS} 天，不冒充历史回撤。",
                what_to_do="补充更长历史账单或等待资产表积累更多交易日。",
            )
        ]
        if has_gaps:
            # 观测不足与断链是两件事：断链原因必须暴露（否则修完样本量仍会撞上断链）。
            insufficient_missing.append(
                DashboardMissing(
                    field="history_overview.max_drawdown",
                    code=MISSING_MDD_GAPS,
                    reason="历史资产序列存在阻断/缺日，回撤按最长连续有效段计算。",
                    what_to_do="修复阻断日期后重新构建资产表可得到完整回撤。",
                )
            )
        return (
            DashboardMaxDrawdown(
                from_date=None,
                to_date=None,
                duration_days=None,
                duration_obs=None,
                recovery_days=None,
                recovery_censored=False,
                mdd_units=None,
                n_obs=valid_obs,
                sample_status=STATUS_INSUFFICIENT,
                reason=f"有效观测 {valid_obs} 天 < {MDD_MIN_OBS} 天门槛",
            ),
            insufficient_missing,
            has_gaps,
        )

    best: tuple[int, list[date], list[int], DrawdownFamily] | None = None
    for dates, returns in segments:
        if len(returns) < 2:
            continue
        family = drawdown_family(returns, natural_days=len(returns))
        if family.mdd_units is None:
            continue
        if best is None or family.mdd_units > best[0]:
            best = (family.mdd_units, dates, returns, family)

    if best is None:
        return (
            DashboardMaxDrawdown(
                from_date=None,
                to_date=None,
                duration_days=None,
                duration_obs=None,
                recovery_days=None,
                recovery_censored=False,
                mdd_units=None,
                n_obs=valid_obs,
                sample_status=STATUS_INSUFFICIENT,
                reason="有效段太短，无法计算回撤",
            ),
            [
                DashboardMissing(
                    field="history_overview.max_drawdown",
                    code=MISSING_MDD_INSUFFICIENT,
                    reason="有效段太短，无法计算回撤。",
                    what_to_do="补充更长历史账单后重试。",
                )
            ],
            has_gaps,
        )

    mdd_units, dates, _returns, family = best

    # index[0] 是首个观测前的高点（无对应日期）；其余 index[i] → dates[i-1]。
    def date_at(index: int | None) -> date | None:
        if index is None or index <= 0:
            return None
        return dates[index - 1] if index - 1 < len(dates) else None

    peak_date = date_at(family.peak_index)
    trough_date = date_at(family.trough_index)
    recovery_date = date_at(family.recovery_index)
    duration_days = (trough_date - peak_date).days if peak_date and trough_date else None
    recovery_days = (recovery_date - trough_date).days if recovery_date and trough_date else None

    missing: list[DashboardMissing] = []
    if has_gaps:
        missing.append(
            DashboardMissing(
                field="history_overview.max_drawdown",
                code=MISSING_MDD_GAPS,
                reason="历史资产序列存在阻断/缺日，回撤按最长连续有效段计算。",
                what_to_do="修复阻断日期后重新构建资产表可得到完整回撤。",
            )
        )

    if family.unreliable:
        return (
            DashboardMaxDrawdown(
                from_date=peak_date,
                to_date=trough_date,
                duration_days=duration_days,
                duration_obs=family.mdd_duration_obs,
                recovery_days=recovery_days,
                recovery_censored=family.recovery_censored,
                mdd_units=None,
                n_obs=valid_obs,
                sample_status="unreliable",
                reason="存在 |日收益| > 100% 的异常行，回撤不可信",
            ),
            [
                *missing,
                DashboardMissing(
                    field="history_overview.max_drawdown.mdd_pct",
                    code=MISSING_MDD_UNRELIABLE,
                    reason="存在异常日收益（|r|>100%），回撤不可信。",
                    what_to_do="检查超卖/负市值等数据错误后重新构建资产表。",
                ),
            ],
            has_gaps,
        )

    return (
        DashboardMaxDrawdown(
            from_date=peak_date,
            to_date=trough_date,
            duration_days=duration_days,
            duration_obs=family.mdd_duration_obs,
            recovery_days=recovery_days,
            recovery_censored=family.recovery_censored,
            mdd_units=mdd_units,
            n_obs=valid_obs,
            sample_status=STATUS_OK,
            reason=None,
        ),
        missing,
        has_gaps,
    )


def _annualized_cagr(
    series: list[AssetDaily],
    total_profit_units: int | None,
    peak_cost_units: int | None,
) -> int | None:
    """全历史峰值成本复合年化（CAGR，scale=8）。

    ``CAGR = (1 + 总收益 / 峰值转入成本) ** (365 / 首末自然日数) - 1``。
    首个有效资产日为收益起点；无完整区间或峰值成本不为正时不可计算。
    """
    rows = [row for row in series if row.status in {"ok", "degraded"}]
    if (
        len(rows) < 2
        or total_profit_units is None
        or peak_cost_units is None
        or peak_cost_units <= 0
    ):
        return None
    days = (rows[-1].trade_date - rows[0].trade_date).days
    if days <= 0:
        return None

    with localcontext() as ctx:
        ctx.prec = 50
        growth = Decimal(peak_cost_units + total_profit_units) / Decimal(peak_cost_units)
        if growth < 0:
            return None
        annualized = growth ** (Decimal(365) / Decimal(days)) - Decimal(1)
        return int(annualized.scaleb(SCALE_RATIO).to_integral_value(rounding=ROUND_HALF_UP))


async def build_dashboard(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    market_data: MarketDataSource,
) -> DashboardResult:
    """组装 Dashboard（纯读；无任何写操作/job）。"""
    today = clock.today()
    build_view, definition_version = await get_asset_build_state(
        session, user_id=user_id, clock=clock, market_data=market_data
    )

    asset_repo = AssetRepository(session)
    latest = await asset_repo.latest(
        user_id, definition_version=definition_version, on_or_before=today
    )
    series = await asset_repo.series(user_id, definition_version=definition_version)
    trades = list(await TradeRepository(session).balances_ordered(user_id, period_end=today))
    # 货币基金按现金等价物处理：不参与历史概览/交易次数等「证券」口径统计。
    fund_codes = money_fund_codes(trades)
    rounds = [
        round_
        for round_ in await RoundRepository(session).closed_rounds(user_id)
        if round_.security_code not in fund_codes
    ]
    all_rounds = [
        round_
        for round_ in await RoundRepository(session).all_rounds(user_id)
        if round_.security_code not in fund_codes
    ]
    # 可转债发债/上市代码映射（持仓聚合与 TopN 共用）。
    bond_alias, _unresolved = build_bond_alias(
        (trade.security_code, trade.security_name) for trade in trades
    )

    fallback_as_of = build_view.data_as_of if isinstance(build_view.data_as_of, date) else today
    as_of = latest.trade_date if latest is not None else fallback_as_of
    legacy_period = _legacy_period(trades, rounds, clock)
    metrics_period, metrics_period_start, metrics_period_end = _annual_period(as_of)
    missing: list[DashboardMissing] = []

    # ── 资产概览 ─────────────────────────────────────────────
    asset_blocked = build_view.state in {STATE_MISSING, STATE_BLOCKED} or (
        latest is not None and latest.status == "blocked"
    )
    if build_view.state == STATE_MISSING:
        missing.append(
            DashboardMissing(
                field="asset_overview",
                code=MISSING_BUILD,
                reason="资产表尚未构建，没有当前持仓/资产快照。",
                what_to_do="到资产页构建资产表（或先导入账单）。",
            )
        )
    elif build_view.state == STATE_BLOCKED:
        missing.append(
            DashboardMissing(
                field="asset_overview",
                code=MISSING_BLOCKED,
                reason=build_view.status_reason or "资产表被阻断：缺少期初锚点或行情。",
                what_to_do="到资产页查看阻断原因并修复后重新构建。",
            )
        )
    elif latest is None:
        missing.append(
            DashboardMissing(
                field="asset_overview",
                code=MISSING_BUILD,
                reason="没有可用资产快照。",
                what_to_do="到资产页构建资产表。",
            )
        )

    # 峰值转入成本 = 资金划转累计净转入的历史峰值（原「历史峰值持仓成本」口径已弃用）；
    # 峰值成本收益率 = 当前收益额 / 峰值转入成本。
    max_invested = _peak_transfer_cost(trades)
    if max_invested is None:
        missing.append(
            DashboardMissing(
                field="asset_overview.max_invested_cost",
                code=MISSING_MAX_INVESTED,
                reason="没有资金划转转入记录，无法计算峰值转入成本。",
                what_to_do="导入含资金划转流水的账单后重新构建资产表。",
            )
        )

    if asset_blocked or latest is None:
        holdings: list[DashboardHolding] = []
        market_value_units = None
        cash_units = None
        total_assets_units = None
        position_ratio_units = None
    else:
        # 成本口径：移动加权平均，与资产表 holding_cost 同源（避免 Dashboard 持仓概览
        # 与资产表汇总浮盈因 FIFO/移动加权不同而对不上）。
        holdings, missing_prices, cost_fallback, truncated = await holdings_at(
            trades,
            as_of=latest.trade_date,
            market_data=market_data,
        )
        market_value_units = latest.market_value_units
        cash_units = latest.cash_units
        total_assets_units = latest.total_assets_units
        position_ratio_units = ratio_units(market_value_units, total_assets_units)
        if truncated:
            missing.append(
                DashboardMissing(
                    field="asset_overview.holdings",
                    code=MISSING_HOLDINGS_TRUNCATED,
                    reason=f"持仓超过 {HOLDINGS_MAX} 行，已按市值截断。",
                    what_to_do="到资产页查看或导出完整持仓。",
                )
            )
        if missing_prices:
            missing.append(
                DashboardMissing(
                    field="asset_overview.holdings.market_value",
                    code=MISSING_HOLDING_PRICE,
                    reason="部分持仓缺少行情：" + "、".join(missing_prices),
                    what_to_do="检查行情数据覆盖后重新构建资产表。",
                )
            )
        # 监控点：看板持仓降级时输出原因（缺行情 / 成本兜底 + 资产行自身原因），
        # 便于不回库直接定位（如发债代码未归并、待上市新股）。
        if missing_prices or cost_fallback:
            log.warning(
                "dashboard.holdings_degraded",
                user_id=str(user_id),
                as_of=latest.trade_date.isoformat(),
                asset_status=latest.status,
                asset_status_reason=latest.status_reason,
                missing_price_symbols=missing_prices,
                cost_fallback_symbols=cost_fallback,
            )
        holdings_total = sum(item.market_value_units or 0 for item in holdings)
        # stale 时快照落后于当前流水/行情：holdings 是按最新输入重算的，与旧快照本就
        # 不可比；统一由 DASHBOARD_STALE 提示，不叠加伪「市值不一致」错误。
        if (
            build_view.state != STATE_STALE
            and not missing_prices
            and abs(holdings_total - market_value_units) > 1
        ):
            missing.append(
                DashboardMissing(
                    field="asset_overview.holdings",
                    code=MISSING_HOLDINGS_MISMATCH,
                    reason="持仓市值合计与最新资产快照不一致。",
                    what_to_do="到资产页重新构建资产表后再刷新。",
                )
            )
        # 持仓交易日数：与回合洞察 holding_trading_days 同口径（真实基准日历，
        # (首买, 快照日] 计数、同日=1）；首买从流水推导、不依赖回合重建。
        # 日历/首买缺失 → None（不伪造 0）。
        holdings = await _enrich_holding_days(
            holdings,
            trades=trades,
            bond_alias=bond_alias,
            as_of=latest.trade_date,
            market_data=market_data,
        )

    total_fees_units: int | None = None
    if not asset_blocked:
        trade_slice = [
            trade
            for trade in trades
            if trade.trade_date <= as_of and trade.security_code not in fund_codes
        ]
        total_fees_units = fee_breakdown(cast("list[TradeView]", trade_slice)).fee_amount

    total_profit_units: int | None = None
    initial_capital_units: int | None = None
    bridge = None
    if not asset_blocked and latest is not None and trades:
        bridge = await bridge_for_period(
            session,
            user_id=user_id,
            period_start=trades[0].trade_date,
            period_end=latest.trade_date,
            clock=clock,
        )
        if bridge.status != STATUS_BLOCKED:
            # 期初资金 = 期初现金 + 期初持仓成本（与桥接总收益公式同源）。
            initial_capital_units = bridge.initial_cash_units + bridge.initial_open_cost_units
        bridge_ok = (
            bridge.status == STATUS_OK
            and bridge.balanced
            and abs(bridge.residual_units) <= bridge.tolerance_units
        )
        if bridge_ok and build_view.state != STATE_STALE:
            total_profit_units = (
                latest.total_assets_units
                - bridge.initial_cash_units
                - bridge.initial_open_cost_units
                - bridge.cashflows_units
                - bridge.other_units
            )
    if total_profit_units is None:
        reason = "全历史桥接不平或资产表过期，不硬算总收益。"
        what_to_do = "到资产页更新资产表；若仍不平，到导入记录页检查隔离行。"
        # 桥接确实有残差时把「差多少 + 哪天断」直接写进提示：用户不必再翻
        # /reconciliation/bridge 与隔离区接口就能定位。金额在应用层格式化成定点字符串
        # （标度整数不出后端），零残差不报金额、不伪造 0。
        if (
            bridge is not None
            and build_view.state != STATE_STALE
            and abs(bridge.residual_units) > bridge.tolerance_units
        ):
            amount = f"{Money(bridge.residual_units)} 元"
            gap = _first_cash_gap(series, trades)
            break_date = None
            gap_text: str | None = None
            if gap is not None:
                gap_day, last_flow_day, _gap_units = gap
                gap_text = gap_day.isoformat()
                break_date = await QuarantineRepository(session).earliest_unresolved_break_date(
                    user_id, after=last_flow_day, on_or_before=gap_day
                )
            if gap_text is not None and break_date is not None:
                break_text = break_date.isoformat()
                reason = (
                    f"全历史桥接残差 {amount}：{break_text} 起有流水未入账，"
                    f"{gap_text} 现金余额跳变把缺口留在账上。"
                )
                what_to_do = (
                    f"到导入记录页查看 {break_text} 起的隔离行（断链/无效行），"
                    "处理后重新导入并构建资产表。"
                )
            elif gap_text is not None:
                reason = f"全历史桥接残差 {amount}：{gap_text} 现金余额与已入账流水对不上。"
                what_to_do = "到导入记录页检查该日前后的隔离行，重新导入后构建资产表。"
            else:
                reason = f"全历史桥接残差 {amount}，未定位到具体日期。"
                what_to_do = "到导入记录页检查隔离行后重新导入并构建资产表。"
        missing.append(
            DashboardMissing(
                field="asset_overview.total_profit",
                code=MISSING_TOTAL_PROFIT,
                reason=reason,
                what_to_do=what_to_do,
            )
        )

    # 账单覆盖区间：已导入流水的首末交易日（全历史）。
    bill_start_date = trades[0].trade_date if trades else None
    bill_end_date = trades[-1].trade_date if trades else None
    if bill_start_date is None:
        missing.append(
            DashboardMissing(
                field="asset_overview.bill_range",
                code=MISSING_BILL_RANGE,
                reason="暂无账单流水，无法确定账单起止时间。",
                what_to_do="先到导入页导入账单。",
            )
        )
    if initial_capital_units is None:
        missing.append(
            DashboardMissing(
                field="asset_overview.initial_capital",
                code=MISSING_INITIAL_CAPITAL,
                reason="没有可用的期初现金/持仓锚点，无法确定期初资金。",
                what_to_do="导入含期初余额或资金划转的账单后重新构建资产表。",
            )
        )

    # 全历史峰值成本 CAGR：(1 + 总收益/峰值转入成本)^(365/自然日数) - 1。
    annualized_return_units = (
        None if asset_blocked else _annualized_cagr(series, total_profit_units, max_invested)
    )
    if annualized_return_units is None:
        missing.append(
            DashboardMissing(
                field="asset_overview.annualized_return",
                code=MISSING_ANNUALIZED_RETURN,
                reason="资产表有效观测不足或存在阻断，无法计算年化收益率。",
                what_to_do="补充更长历史账单并构建资产表后重试。",
            )
        )

    max_cost_return = (
        ratio_units(total_profit_units, max_invested)
        if total_profit_units is not None and max_invested
        else None
    )

    if build_view.state == STATE_STALE:
        missing.append(
            DashboardMissing(
                field="asset_overview",
                code=MISSING_STALE,
                reason="有新流水/新行情，当前快照非最新。",
                what_to_do="到资产页更新资产表。",
            )
        )

    # 只看最新快照的估值状态：历史行降级（新股按成本、债券缺行情）不应把当前资产概览
    # 标成 degraded，也不应影响回撤/总收益。
    degraded_asset = (latest is not None and latest.status != "ok") or any(
        item.code in {MISSING_HOLDINGS_MISMATCH, MISSING_TOTAL_PROFIT} for item in missing
    )
    if build_view.state == STATE_BLOCKED or (latest is not None and latest.status == "blocked"):
        asset_status = STATUS_BLOCKED
    elif build_view.state == STATE_MISSING or latest is None:
        asset_status = STATUS_MISSING
    elif build_view.state == STATE_STALE:
        asset_status = STATUS_STALE
    elif degraded_asset:
        asset_status = STATUS_DEGRADED
    else:
        asset_status = STATUS_OK

    # ── 历史概览 ─────────────────────────────────────────────
    closed_count = len(rounds)
    win_count = sum(1 for round_ in rounds if round_.pnl_units > 0)
    loss_count = sum(1 for round_ in rounds if round_.pnl_units < 0)
    flat_count = closed_count - win_count - loss_count
    win_ratio = ratio_units(win_count, closed_count) if closed_count else None
    loss_ratio = ratio_units(loss_count, closed_count) if closed_count else None
    flat_ratio = ratio_units(flat_count, closed_count) if closed_count else None
    if closed_count == 0:
        missing.append(
            DashboardMissing(
                field="history_overview",
                code=MISSING_NO_CLOSED_ROUNDS,
                reason="暂无已平仓回合。",
                what_to_do="先导入账单并构建回合。",
            )
        )

    def sort_key(round_: Round) -> tuple[int, date, str]:
        return (-round_.pnl_units, round_.close_date or round_.open_date, round_.id)

    ranked = sorted(rounds, key=sort_key)
    max_profit_round = _round_brief(ranked[0]) if ranked else None
    max_profit = ranked[0].pnl_units if ranked else None
    top_rounds = [_round_brief(item) for item in ranked[:3]]
    bottom_rounds = [
        _round_brief(item)
        for item in sorted(rounds, key=lambda r: (r.pnl_units, r.close_date or r.open_date, r.id))[
            :3
        ]
    ]
    max_profit_cost = (
        ratio_units(max_profit, max_invested) if max_profit is not None and max_invested else None
    )

    # 持仓时长 Top3：已平仓回合按持有天数降序（同长按平仓日/回合 id 稳定排序）。
    top_holding_rounds = [
        _round_brief(item)
        for item in sorted(
            rounds,
            key=lambda item: (-item.holding_days, item.close_date or item.open_date, item.id),
        )[:3]
    ]

    # 交易次数 Top3：按证券代码（可转债归并上市代码）统计流水 buy/sell 行数
    # （买入/卖出分别计一次交易）；同时聚合个股累计收益（全部回合 pnl）与个股总费用。
    # 现金类/货币基金不计。
    buy_counts: dict[str, int] = {}
    sell_counts: dict[str, int] = {}
    fee_by_code: dict[str, int] = {}
    trade_names: dict[str, str] = {}
    for trade in trades:
        code = canonical_code(bond_alias, trade.security_code)
        if not code or trade.security_code in fund_codes or category(trade) in CASHFLOW_CATEGORIES:
            continue
        if code not in trade_names and trade.security_name:
            trade_names[code] = trade.security_name
        trade_category = category(trade)
        if trade_category == "buy":
            buy_counts[code] = buy_counts.get(code, 0) + 1
        elif trade_category == "sell":
            sell_counts[code] = sell_counts.get(code, 0) + 1
        fee = trade.commission_units + trade.stamp_tax_units + trade.other_fee_units
        if trade_category == "fee" and fee == 0:
            fee = abs(trade.amount_units)
        fee_by_code[code] = fee_by_code.get(code, 0) + fee

    # 个股累计收益：全部回合（含未平仓回合的已实现卖出部分；data_error 剔除）。
    pnl_by_code: dict[str, int] = {}
    for round_ in all_rounds:
        if round_.data_error:
            continue
        pnl_by_code[round_.security_code] = (
            pnl_by_code.get(round_.security_code, 0) + round_.pnl_units
        )

    ranked_codes = sorted(
        (code for code in buy_counts.keys() | sell_counts.keys()),
        key=lambda code: (
            -(buy_counts.get(code, 0) + sell_counts.get(code, 0)),
            code,
        ),
    )
    top_trade_counts = [
        DashboardTradeCountBrief(
            security_code=code,
            security_name=trade_names.get(code, code),
            buy_count=buy_counts.get(code, 0),
            sell_count=sell_counts.get(code, 0),
            trade_count=buy_counts.get(code, 0) + sell_counts.get(code, 0),
            pnl_units=pnl_by_code.get(code),
            total_fees_units=fee_by_code.get(code, 0),
        )
        for code in ranked_codes[:3]
    ]

    max_drawdown, mdd_missing, mdd_gaps = _max_drawdown(series)
    missing.extend(mdd_missing)

    if not series and not rounds:
        history_status = STATUS_MISSING
    elif max_drawdown.sample_status in {STATUS_INSUFFICIENT, "unreliable"} or mdd_gaps:
        history_status = STATUS_DEGRADED
    else:
        history_status = STATUS_OK

    overall = _overall_status(asset_status, history_status)
    if max_drawdown.sample_status == STATUS_INSUFFICIENT:
        overall = _overall_status(overall, STATUS_INSUFFICIENT)

    inputs_hash = _inputs_hash(
        as_of=as_of,
        data_as_of=build_view.data_as_of,
        definition_version=definition_version,
        latest_id=latest.id if latest is not None else None,
        closed_count=closed_count,
        closed_pnl=sum(round_.pnl_units for round_ in rounds),
        trade_fingerprint=(len(trades), sum(trade.version for trade in trades)),
    )

    return DashboardResult(
        as_of=as_of,
        data_as_of=build_view.data_as_of,
        legacy_period=legacy_period,
        metrics_period=metrics_period,
        metrics_period_start=metrics_period_start,
        metrics_period_end=metrics_period_end,
        status=overall,
        build_state=build_view.state,
        definition_version=definition_version,
        build=build_view,
        asset=DashboardAssetOverview(
            status=asset_status,
            holdings=holdings,
            market_value_units=market_value_units,
            cash_units=cash_units,
            total_assets_units=total_assets_units,
            position_ratio_units=position_ratio_units,
            total_profit_units=total_profit_units,
            max_invested_cost_units=max_invested,
            max_cost_return_ratio_units=max_cost_return,
            total_fees_units=total_fees_units,
            bill_start_date=bill_start_date,
            bill_end_date=bill_end_date,
            initial_capital_units=initial_capital_units,
            annualized_return_ratio_units=annualized_return_units,
        ),
        history=DashboardHistoryOverview(
            status=history_status,
            closed_security_count=len({round_.security_code for round_ in rounds}),
            closed_round_count=closed_count,
            win_count=win_count,
            loss_count=loss_count,
            flat_count=flat_count,
            win_ratio_units=win_ratio,
            loss_ratio_units=loss_ratio,
            flat_ratio_units=flat_ratio,
            max_profit_units=max_profit,
            max_profit_round=max_profit_round,
            max_profit_cost_ratio_units=max_profit_cost,
            top_rounds=top_rounds,
            bottom_rounds=bottom_rounds,
            top_holding_rounds=top_holding_rounds,
            top_trade_counts=top_trade_counts,
            max_drawdown=max_drawdown,
        ),
        missing=missing,
        inputs_hash=inputs_hash,
        assumptions={
            "calendar": "weekday_proxy",
            "cost_model": "moving_average",
            "total_profit_basis": "full_history_bridge",
            "mdd": "longest_valid_segment",
        },
    )


def _inputs_hash(
    *,
    as_of: date,
    data_as_of: date | None,
    definition_version: str,
    latest_id: str | None,
    closed_count: int,
    closed_pnl: int,
    trade_fingerprint: tuple[int, int],
) -> str:
    payload = {
        "schema_version": DASHBOARD_VERSION,
        "as_of": as_of.isoformat(),
        "data_as_of": data_as_of.isoformat() if data_as_of is not None else None,
        "definition_version": definition_version,
        "latest_id": latest_id,
        "closed_count": closed_count,
        "closed_pnl": closed_pnl,
        "trade_count": trade_fingerprint[0],
        "trade_version_sum": trade_fingerprint[1],
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


__all__ = [
    "DASHBOARD_VERSION",
    "DashboardAssetOverview",
    "DashboardHistoryOverview",
    "DashboardHolding",
    "DashboardMaxDrawdown",
    "DashboardMissing",
    "DashboardResult",
    "DashboardRoundBrief",
    "DashboardTradeCountBrief",
    "build_dashboard",
]
