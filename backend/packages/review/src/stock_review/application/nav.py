"""净值与收益应用层（Period2-03 / API-032）：ledger 明细 → 每日 NAV → 落库。

口径（INTERFACE §3.7 / PRD FR-R2.3）：
- 每日总资产 = 现金余额 + Σ(持仓数量 × 当日收盘价)；债券/伪代码无行情，按含费成本计入
  （与资产表/指标/归因同口径，`needs_quote` 之外不请求行情、不阻断）；
- 外部现金流 = `category=transfer` 的 amount 之和（入金正、出金负）；
- 份额法 TWR：shares_0=1，NAV_t = (V_t - CF_t) / shares_{t-1}，Δshares = CF_t / NAV_t；
- 期初资产用 bridge 的 `_initial_cash`（区间前最后余额 statement / 区间首条余额行反推 back_solved）+ 期初持仓市值；
- 阻断条件（任一即当日 `blocked`）：对账断链、缺行情数据、无期初资产锚点；
- FIFO `data_error` 降级为 `degraded`（仍输出资产值，但 status 降级）。

本模块不读系统时钟，时间一律从 `Clock` 注入。
"""

from __future__ import annotations

import hashlib
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import cast

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.clock import Clock
from stock_core.fifo import build_rounds
from stock_core.nav import CashflowPoint, NavSeries, build_nav_series, compute_xirr
from stock_ledger.models import Trade
from stock_ledger.repositories.trades import TradeRepository
from stock_platform.ports import MarketDataSource
from stock_platform.symbols import needs_quote

from stock_review.application.bond_alias import build_bond_alias, canonical_code
from stock_review.application.bridge import _initial_cash
from stock_review.application.money_fund import (
    money_fund_balances,
    money_fund_codes,
    money_fund_identity,
    money_fund_value_units,
)
from stock_review.application.rebuild import trades_to_events_with_rights
from stock_review.application.replay import stable_order
from stock_review.application.valuation import (
    CASHFLOW_CATEGORIES as _CASHFLOW_CATEGORIES,
)
from stock_review.application.valuation import (
    COST_ADD_CATEGORIES as _COST_ADD_CATEGORIES,
)
from stock_review.application.valuation import (
    PRICE_LOOKBACK as _PRICE_LOOKBACK,
)
from stock_review.application.valuation import (
    blocked_price_reason as _blocked_reason,
)
from stock_review.application.valuation import (
    close_on_or_before as _close_on_or_before,
)
from stock_review.application.valuation import (
    holding_delta as _holding_delta,
)
from stock_review.application.valuation import (
    is_cash_anchor as _is_cash_anchor,
)
from stock_review.application.valuation import (
    load_prices as _load_prices,
)
from stock_review.application.valuation import (
    new_stock_pending_codes as _new_stock_pending_codes,
)
from stock_review.application.valuation import (
    total_market_value as _total_market_value,
)
from stock_review.application.valuation import (
    valued_position_units as _valued_position_units,
)
from stock_review.models import NavDaily


@dataclass(slots=True)
class NavRow:
    """区间内某日的净值点（响应直接用本次计算结果，不回读数据库）。"""

    trade_date: date
    nav_units: int
    return_units: int
    total_value_units: int
    cashflow_units: int
    status: str
    blocked_reason: str | None


@dataclass(slots=True)
class NavComputeResult:
    """一次 NAV 计算的结果（落库前的内存表示）。"""

    series: NavSeries | None
    mwr_units: int
    blocked_reasons: list[str]
    degraded: bool
    holdings_by_date: dict[date, list[_HoldingSnapshot]]
    assumption: str | None  # 期初现金锚点来源：statement | back_solved；blocked 时 None
    # 月度首日的「昨日资产」= 期初现金 + 期初持仓按上一交易日收盘价估值（scale=2）；
    # 仅用于 API 展示首日昨日资产/日收益额，不进入 TWR 序列；行情不足时为 None。
    prev_day_value_units: int | None = None
    # 本次计算的区间内日点（按日期升序）：响应唯一数据源，禁止再回读 nav_daily。
    rows: list[NavRow] = field(default_factory=list)


@dataclass(slots=True)
class _DailyState:
    """逐日推演时的中间状态。"""

    cash_units: int
    holdings: dict[str, int]  # security_code → quantity_units (scale=4)
    cost_basis: dict[str, int]  # security_code → 累计成本 (scale=2)
    cashflow_units: int  # 当日外部现金流（scale=2）


@dataclass(slots=True)
class _HoldingSnapshot:
    """单只标的在某日的持仓快照（供 API 响应组装，不落库）。"""

    security_code: str
    security_name: str
    quantity_units: int  # scale=4
    cost_units: int  # 累计成本 (scale=2)，=0 且 qty>0 表示纯送转
    close_units: int  # 当日或之前最近收盘价 (scale=6)；按成本估值的标的为 0
    market_value_units: int  # 市值 (scale=2)


def _nav_id(user_id: uuid.UUID, trade_date: date) -> str:
    """确定性主键：`nav_` + sha256(user_id|trade_date)[:32]。"""
    digest = hashlib.sha256(f"{user_id}|{trade_date.isoformat()}".encode()).hexdigest()
    return f"nav_{digest[:32]}"


def _group_trades_by_date(trades: list[Trade]) -> dict[date, list[Trade]]:
    """按 trade_date 分组（trades 已按日期升序）。"""
    grouped: dict[date, list[Trade]] = defaultdict(list)
    for trade in trades:
        grouped[trade.trade_date].append(trade)
    return grouped


def investor_cashflows(series: NavSeries) -> list[CashflowPoint]:
    """NAV 序列 → 投资人视角现金流（XIRR 口径，PRD 附录 A6）。

    `Σ CF_i / (1+x)^((d_i−d_0)/365) = 0`，其中 CF **含期初投入（负）与期末市值（正）**；
    区间内资金划转按投资人方向取负号（转入 = 投资人出钱 = 流出）。
    少于 2 个点（无持有区间）时无法定义收益率，返回空。
    """
    points = series.points
    if len(points) < 2:
        return []
    flows: list[CashflowPoint] = []
    for idx, point in enumerate(points):
        amount = -point.cashflow_units
        if idx == 0:
            amount -= point.total_value_units  # 期初投入（负）
        flows.append(CashflowPoint(point.trade_date, amount))
    last = points[-1]
    flows[-1] = CashflowPoint(last.trade_date, flows[-1].amount_units + last.total_value_units)
    return flows


async def compute_nav_points(
    trades: list[Trade],
    period_start: date,
    period_end: date,
    market_data: MarketDataSource,
) -> tuple[
    list[tuple[date, int, int]],  # (date, total_value_units, cashflow_units)
    list[tuple[date, str]],  # blocked_points
    list[str],  # blocked_reasons (global)
    bool,  # degraded
    dict[date, list[_HoldingSnapshot]],  # holdings_by_date (非 blocked 日)
    str | None,  # assumption：期初现金锚点来源（statement | back_solved）
    int | None,  # prev_day_value_units：上一交易日收盘资产（首日「昨日资产」）
    dict[date, int],  # oversell_by_date：只在 TWR 口径剔除、不展示的金额
]:
    """计算区间内每日 NAV 输入 + 持仓快照。

    返回 (points, blocked_points, blocked_reasons, degraded, holdings_by_date, assumption,
    prev_day_value_units, oversell_by_date)。holdings_by_date 为 API 响应组装所需，不落库；
    assumption / prev_day_value_units 仅响应透出，不进入 TWR 序列或落库字段；
    oversell_by_date 为超卖净卖款（已含在总资产里），仅用于 TWR 剔除，不进 `cashflow_units`。
    """
    # 1. 期初现金锚点：区间前余额行直取（statement）或区间首条余额行反推（back_solved）；
    #    全历史无余额行 → 全局阻断。
    # holdings/成本域统一稳定序（与资产表同日买卖顺序一致）。
    trades = stable_order(trades)
    initial = _initial_cash(trades, period_start)
    if initial is None:
        return [], [], ["无现金余额锚点（无 cash_balance 行）"], False, {}, None, None, {}
    initial_cash, assumption = initial
    # 货币基金 = 现金等价物（2.3 口径）：余额并入现金，不进持仓/行情/成本。
    fund_codes = money_fund_codes(trades)
    # 同名不同代码的货基合并成同一身份键共享持仓（与余额/超卖口径一致）。
    fund_identity = money_fund_identity(trades)
    fund_balances: dict[str, int] = dict(money_fund_balances(trades, before=period_start))

    # 可转债发债→上市代码别名（设计 D3）：从全量明细派生，期初持仓/区间交易/行情统一
    # 用 canonical 代码，避免「754019 申购持仓 + 113xxx 上市卖出」被当成两只证券。
    bond_alias, _unresolved = build_bond_alias((t.security_code, t.security_name) for t in trades)

    # 配股前置校验 + FIFO 事件：一次映射同时得到（降级后的）事件与配股有效分类结论
    # （与 FIFO/资产表同源；避免对全量流水重复做两次 _base_events 映射）。
    events, rights = trades_to_events_with_rights(trades, bond_alias=bond_alias)

    # 2. FIFO 结果用于检测 data_error（降级）
    fifo_all = build_rounds(events)
    degraded = any(r.status == "data_error" for r in fifo_all.rounds)
    # 超卖净卖款已随卖出流水进入现金；从当日外部现金流中剔除，不计收益。
    oversell_proceeds = {
        e.trade_id: e.proceeds_units for e in fifo_all.data_errors if e.kind == "oversell"
    }
    initial_capital = initial_cash + sum(fund_balances.values())

    # 3. 期初持仓（区间前 open lots）+ 成本
    # 新股待上市（认购缴款已入库、尚无行情）：按认购成本兜底估值，不阻断（设计 D11）。
    pending_new_stock_codes = {
        canonical_code(bond_alias, code) for code in _new_stock_pending_codes(trades)
    }
    # 区间前持仓 = 同一事件序列的日期前缀（配股降级只看更早事件，前缀决策与全量一致）。
    fifo_before = build_rounds([e for e in events if e.trade_date < period_start])
    initial_holdings: dict[str, int] = defaultdict(int)
    initial_cost: dict[str, int] = defaultdict(int)
    code_names: dict[str, str] = {}
    for lot in fifo_before.open_lots:
        initial_holdings[lot.security_code] += lot.quantity_units
        initial_cost[lot.security_code] += lot.cost_units
    # 从所有 trades 构建 code → name 映射（覆盖期初持仓 + 区间内新买入）；
    # 发债代码归并到上市代码，名称取最新一行（上市后为「xx转债」）。
    for trade in trades:
        if trade.security_code and trade.security_name:
            code_names[canonical_code(bond_alias, trade.security_code)] = trade.security_name

    # 4. 按日分组 trades（只取区间内；区间前的持仓/现金已由 initial_holdings / initial_cash 承担）
    all_trades_in_range = [t for t in trades if period_start <= t.trade_date <= period_end]
    by_date = _group_trades_by_date(all_trades_in_range)

    # 5. 交易日序列：区间内所有有 trade 的日期 + period_end
    trade_dates = sorted(by_date.keys())
    if not trade_dates:
        trade_dates = [period_end]
    if trade_dates[-1] < period_end:
        trade_dates.append(period_end)

    # 6. 需要行情的标的：只取可能形成持仓、且**需要读取行情**的标的（A 股/场内基金；
    #    现金余额行、债券与伪代码不算）；发债代码归并为上市代码（申购代码无行情）。
    holding_symbols = {
        canonical_code(bond_alias, t.security_code)
        for t in all_trades_in_range
        if t.security_code
        and t.security_code not in fund_codes
        and _holding_delta(rights.category(t), t.quantity_units, amount_units=t.amount_units) != 0
    }
    all_symbols = sorted(
        code
        for code in holding_symbols | set(initial_holdings.keys())
        if needs_quote(code) and code not in fund_codes
    )
    # 回看窗口：期初基准需要「期初当日或之前」的收盘价，否则第一天就判缺行情。
    ladder, market_causes = await _load_prices(
        market_data, all_symbols, period_start - _PRICE_LOOKBACK, trade_dates[-1]
    )
    # 6a. 月度首日「昨日资产」：期初现金 + 期初持仓按上一交易日收盘价估值。
    #     仅用于展示首日的昨日资产/日收益额（不进入 TWR 序列）。
    (
        prev_day_value,
        prev_day_missing,
        _prev_day_cost_fallback,
        _prev_day_new_stock_fallback,
    ) = _total_market_value(
        dict(initial_holdings),
        ladder,
        period_start - timedelta(days=1),
        cost_basis=dict(initial_cost),
        new_stock_codes=pending_new_stock_codes,
    )
    prev_day_value_units: int | None = (
        None if prev_day_missing else initial_capital + prev_day_value
    )

    points: list[tuple[date, int, int]] = []
    holdings_by_date: dict[date, list[_HoldingSnapshot]] = {}
    # 超卖净卖款按日汇总：只从 TWR/日收益口径剔除，不进 `cashflow_units` 展示。
    oversell_by_date: dict[date, int] = {}

    # 6b. 期初基准点：区间首日之前的总资产（现金 + 期初持仓按市价）。
    #     没有它，TWR 只能从首个交易日算起，整段收益会漏掉首日涨跌。
    #     首日锚点恒取 period_start-1（值 = 上一交易日收盘估值，6a 已算好），只参与 TWR，
    #     不落库、不进响应——否则首日（无论当天有无成交）的涨跌会被吞掉：
    #       * 首日有成交 → 序列首点就是首日，其 return 会被 build_nav_series 强制为 0；
    #       * 首日无成交 → 下面的 period_start 基准点用的是首日收盘价，同样漏掉首日涨跌。
    anchor_date = period_start - timedelta(days=1)
    if prev_day_value_units is not None:
        points.append((anchor_date, prev_day_value_units, 0))

    baseline_date = period_start
    if trade_dates[0] > period_start:
        (
            baseline_value,
            baseline_missing,
            _baseline_cost_fallback,
            _baseline_new_stock_fallback,
        ) = _total_market_value(
            dict(initial_holdings),
            ladder,
            baseline_date,
            cost_basis=dict(initial_cost),
            new_stock_codes=pending_new_stock_codes,
        )
        if baseline_missing:
            return (
                [],
                [
                    (
                        baseline_date,
                        _blocked_reason("缺期初行情数据", baseline_missing, market_causes),
                    )
                ],
                [],
                degraded,
                {},
                assumption,
                prev_day_value_units,
                {},
            )
        points.append((baseline_date, initial_capital + baseline_value, 0))
        holdings_by_date[baseline_date] = _build_holding_snapshots(
            dict(initial_holdings),
            dict(initial_cost),
            ladder,
            baseline_date,
            code_names,
        )
    elif prev_day_value_units is None:
        # 首日即交易日，但上一交易日估值缺行情 → 无法锚定首日涨跌，整段阻断。
        return (
            [],
            [
                (
                    anchor_date,
                    _blocked_reason("缺期初行情数据", prev_day_missing, market_causes),
                )
            ],
            [],
            degraded,
            {},
            assumption,
            prev_day_value_units,
            {},
        )

    # 7. 逐日推演
    state = _DailyState(
        cash_units=initial_cash,
        holdings=dict(initial_holdings),
        cost_basis=dict(initial_cost),
        cashflow_units=0,
    )
    blocked_points: list[tuple[date, str]] = []

    for d in trade_dates:
        day_trades = by_date.get(d, [])
        cashflow = 0
        oversell_today = 0
        day_cash_delta = 0
        balance_override: int | None = None

        for trade in day_trades:
            category = rights.category(trade)
            code = trade.security_code
            if code and code in fund_codes:
                # 货基申赎：金额照常进出券商现金，余额单独累计后并入现金。
                # 余额按归并身份键累计：同名不同代码视为同一只货基共享持仓。
                fund_key = fund_identity.get(code, code)
                fund_balances[fund_key] = max(
                    0, fund_balances.get(fund_key, 0) + money_fund_value_units(trade)
                )
                day_cash_delta += trade.amount_units
                if category in _CASHFLOW_CATEGORIES:
                    cashflow += trade.amount_units
                if _is_cash_anchor(trade):
                    balance_override = int(trade.cash_balance_units or 0)
                continue
            if code:
                code = canonical_code(bond_alias, code)  # 发债代码归并上市代码（设计 D3）
                # 持仓数量变化
                delta = _holding_delta(
                    category, trade.quantity_units, amount_units=trade.amount_units
                )
                if delta:
                    # 超卖部分视同资金划转：持仓按 0 截断，不产生负持仓/负市值。
                    old_qty = state.holdings.get(code, 0)
                    new_qty = max(0, old_qty + delta)
                    delta = new_qty - old_qty
                    state.holdings[code] = new_qty
                # 成本变化：buy/rights/new_stock 增加成本，sell 按比例结转
                if category in _COST_ADD_CATEGORIES and trade.amount_units != 0:
                    state.cost_basis[code] = state.cost_basis.get(code, 0) + (-trade.amount_units)
                elif category == "sell":
                    old_qty = state.holdings.get(code, 0) - delta
                    if old_qty > 0 and delta < 0:
                        old_cost = state.cost_basis.get(code, 0)
                        state.cost_basis[code] = max(0, old_cost + (old_cost * delta) // old_qty)
                # 更新 code→name
                if trade.security_name:
                    code_names[code] = trade.security_name
            # 现金变化（所有 trade 的 amount 都影响现金）
            day_cash_delta += trade.amount_units
            # 外部现金流
            if category in _CASHFLOW_CATEGORIES:
                cashflow += trade.amount_units
            # 超卖净卖款：卖款已在现金/总资产里，不计收益，也不标成外部现金流。
            oversell_today += oversell_proceeds.get(trade.id, 0)
            # 余额行覆盖
            if _is_cash_anchor(trade):
                balance_override = int(trade.cash_balance_units or 0)

        state.cashflow_units = cashflow
        if balance_override is not None:
            state.cash_units = balance_override
        else:
            state.cash_units += day_cash_delta

        # 当日市值（债券/伪代码按含费成本估值，不请求行情、不阻断）
        market_value, missing, _cost_fallback, _new_stock_fallback = _total_market_value(
            state.holdings,
            ladder,
            d,
            cost_basis=state.cost_basis,
            new_stock_codes=pending_new_stock_codes,
        )
        if missing:
            # 缺行情 → 当日阻断（继续推演后续日，不中断整段）
            blocked_points.append((d, _blocked_reason("缺行情数据", missing, market_causes)))
            continue

        total_value = state.cash_units + sum(fund_balances.values()) + market_value
        points.append((d, total_value, cashflow))
        if oversell_today:
            oversell_by_date[d] = oversell_today
        holdings_by_date[d] = _build_holding_snapshots(
            dict(state.holdings),
            dict(state.cost_basis),
            ladder,
            d,
            code_names,
        )

    return (
        points,
        blocked_points,
        [],
        degraded,
        holdings_by_date,
        assumption,
        prev_day_value_units,
        oversell_by_date,
    )


def _build_holding_snapshots(
    holdings: dict[str, int],
    cost_basis: dict[str, int],
    ladder: dict[str, list[tuple[date, int]]],
    trade_date: date,
    code_names: dict[str, str],
) -> list[_HoldingSnapshot]:
    """根据某日推演结束后的 holdings/cost_basis + 价格阶梯，构建持仓快照列表。

    过滤 qty=0 的标的；按 security_code 排序，保证确定性。估值口径与资产表/净值同源
    （`valued_position_units`）：债券与伪代码不读行情、按含费成本计入，`close_units=0`；
    仍缺行情的行情品种跳过（该日已被判 blocked）。
    """
    snapshots: list[_HoldingSnapshot] = []
    for code in sorted(holdings):
        qty = holdings[code]
        if qty == 0:
            continue
        close = _close_on_or_before(ladder, code, trade_date) if needs_quote(code) else None
        market_value, _source = _valued_position_units(code, qty, close, cost_basis.get(code, 0))
        if market_value is None:
            continue  # 缺行情的行情品种当日被判 blocked，这里只是兜底过滤
        snapshots.append(
            _HoldingSnapshot(
                security_code=code,
                security_name=code_names.get(code, code),
                quantity_units=qty,
                cost_units=cost_basis.get(code, 0),
                close_units=close or 0,
                market_value_units=market_value,
            )
        )
    return snapshots


async def compute_and_store_nav(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period_start: date,
    period_end: date,
    market_data: MarketDataSource,
    clock: Clock,
) -> NavComputeResult:
    """计算区间 NAV 并落库 `review.nav_daily`（UPSERT）。

    阻断时不落库资产值（total_value/nav/return 均为 0，status=blocked）。
    逐日阻断（缺行情）的日期不计入 TWR/XIRR，只落 0 值 blocked 行。
    """
    trade_rows = await TradeRepository(session).balances_ordered_rows(
        user_id, period_end=period_end
    )
    trades = cast("list[Trade]", trade_rows)

    (
        points,
        blocked_points,
        blocked_reasons,
        degraded,
        holdings_by_date,
        assumption,
        prev_day_value_units,
        oversell_by_date,
    ) = await compute_nav_points(trades, period_start, period_end, market_data)

    rebuilt_at = clock.now()
    rows: list[dict[str, object]] = []
    views: list[NavRow] = []

    if blocked_reasons:
        # 全局阻断：用 period_end 作为唯一 blocked 行（API 层据此返回 blocked 状态）
        global_reason = "; ".join(blocked_reasons)
        rows.append(
            {
                "id": _nav_id(user_id, period_end),
                "user_id": user_id,
                "trade_date": period_end,
                "nav_units": 0,
                "return_units": 0,
                "total_value_units": 0,
                "cashflow_units": 0,
                "shares_units": 0,
                "status": "blocked",
                "blocked_reason": global_reason,
                "rebuilt_at": rebuilt_at,
            }
        )
        views.append(NavRow(period_end, 0, 0, 0, 0, "blocked", global_reason))
        series: NavSeries | None = None
        mwr_units = 0
    else:
        series = build_nav_series(points, excluded_cashflows=oversell_by_date) if points else None
        cashflow_points = investor_cashflows(series) if series is not None else []
        mwr_units = compute_xirr(cashflow_points) if cashflow_points else 0
        point_status = "degraded" if degraded else "ok"

        # 逐日阻断行（不计入 TWR）
        for blocked_date, reason in blocked_points:
            rows.append(
                {
                    "id": _nav_id(user_id, blocked_date),
                    "user_id": user_id,
                    "trade_date": blocked_date,
                    "nav_units": 0,
                    "return_units": 0,
                    "total_value_units": 0,
                    "cashflow_units": 0,
                    "shares_units": 0,
                    "status": "blocked",
                    "blocked_reason": reason[:256],
                    "rebuilt_at": rebuilt_at,
                }
            )
            views.append(NavRow(blocked_date, 0, 0, 0, 0, "blocked", reason[:256]))

        for p in series.points if series else []:
            # 首日前锚点只参与 TWR：不落库（避免覆盖真实日期行）、不进响应。
            if p.trade_date < period_start:
                continue
            rows.append(
                {
                    "id": _nav_id(user_id, p.trade_date),
                    "user_id": user_id,
                    "trade_date": p.trade_date,
                    "nav_units": p.nav_units,
                    "return_units": p.return_units,
                    "total_value_units": p.total_value_units,
                    "cashflow_units": p.cashflow_units,
                    "shares_units": p.shares_units,
                    "status": point_status,
                    "blocked_reason": None,
                    "rebuilt_at": rebuilt_at,
                }
            )
            views.append(
                NavRow(
                    p.trade_date,
                    p.nav_units,
                    p.return_units,
                    p.total_value_units,
                    p.cashflow_units,
                    point_status,
                    None,
                )
            )
        views.sort(key=lambda row: row.trade_date)

    # 写侧收敛：同一事务内先删掉区间内不属于本次点集的陈旧行（纯派生缓存），
    # 否则窄区间留下的合成行/旧结果会被后续宽区间请求拼回去。
    write_dates = sorted({row.trade_date for row in views})
    stale_stmt = delete(NavDaily).where(
        NavDaily.user_id == user_id,
        NavDaily.trade_date >= period_start,
        NavDaily.trade_date <= period_end,
    )
    if write_dates:
        stale_stmt = stale_stmt.where(NavDaily.trade_date.notin_(write_dates))
    await session.execute(stale_stmt)

    # UPSERT（on conflict (id) do update）
    if rows:
        stmt = pg_insert(NavDaily).values(rows)
        update_cols = {
            "nav_units": stmt.excluded.nav_units,
            "return_units": stmt.excluded.return_units,
            "total_value_units": stmt.excluded.total_value_units,
            "cashflow_units": stmt.excluded.cashflow_units,
            "shares_units": stmt.excluded.shares_units,
            "status": stmt.excluded.status,
            "blocked_reason": stmt.excluded.blocked_reason,
            "rebuilt_at": stmt.excluded.rebuilt_at,
            "updated_at": rebuilt_at,
        }
        stmt = stmt.on_conflict_do_update(index_elements=["id"], set_=update_cols)
        await session.execute(stmt)

    if blocked_reasons:
        return NavComputeResult(
            series=None,
            mwr_units=0,
            blocked_reasons=blocked_reasons,
            degraded=False,
            holdings_by_date={},
            assumption=None,
            prev_day_value_units=None,
            rows=views,
        )
    return NavComputeResult(
        series=series,
        mwr_units=mwr_units,
        blocked_reasons=[],
        degraded=degraded,
        holdings_by_date=holdings_by_date,
        assumption=assumption,
        prev_day_value_units=prev_day_value_units,
        rows=views,
    )
