"""Dashboard 当前持仓（`_holdings_at`）口径单测：必须与资产表逐项一致。

回归 `DASHBOARD_HOLDING_PRICE_MISSING` 误报（2026-10-29 线上问题）：
货基行被当成持仓 → 请求行情必然缺失 → 看板报一串「部分持仓缺少行情」。同源口径还有
可转债发债代码未归并、债券/待上市新股缺行情未按成本兜底，本文件逐项锁定。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal

from stock_ledger.models import Trade
from stock_platform.ports import Bar, MarketCapabilities, Quote
from stock_review.application.bond_alias import build_bond_alias
from stock_review.application.dashboard import (
    _annualized_cagr,
    _drawdown_segments,
    _first_cash_gap,
    _holdings_at,
)
from stock_review.application.portfolio import current_streak_first_buys
from stock_review.models import AssetDaily

_USER = uuid.uuid4()


def cents(value: str) -> int:
    return int(Decimal(value) * Decimal(100))


def price(value: str) -> int:
    return int(Decimal(value) * Decimal(10**6))


def shares(value: str) -> int:
    return int(Decimal(value) * Decimal(10**4))


def _trade(
    *,
    trade_date: date,
    category: str,
    quantity_units: int = 0,
    amount_units: int = 0,
    security_code: str = "600519",
    security_name: str = "贵州茅台",
    side: str = "buy",
    price_units: int = 0,
    cash_balance_units: int | None = None,
) -> Trade:
    return Trade(
        id=f"trd_{uuid.uuid4().hex[:12]}",
        user_id=_USER,
        batch_id=None,
        trade_date=trade_date,
        security_code=security_code,
        security_name=security_name,
        side=side,
        quantity_units=quantity_units,
        price_units=price_units,
        amount_units=amount_units,
        commission_units=0,
        stamp_tax_units=0,
        other_fee_units=0,
        cash_balance_units=cash_balance_units,
        cash_balance_available=cash_balance_units is not None,
        category=category,
        occurrence_idx=0,
        line_no=0,
        source="import",
        version=1,
        summary=category,
    )


def _anchor(**overrides: object) -> Trade:
    base: dict[str, object] = {
        "trade_date": date(2026, 1, 2),
        "category": "interest",
        "amount_units": 0,
        "cash_balance_units": cents("100000.00"),
        "security_code": "",
        "security_name": "",
    }
    base.update(overrides)
    return _trade(**base)  # type: ignore[arg-type]


class StubMarketData:
    """只回放给定 bar 的行情桩，并记录被请求的标的（货基不得出现在请求里）。"""

    def __init__(self, bars: dict[str, list[Bar]] | None = None) -> None:
        self.requested: list[str] = []
        self._bars = bars or {}

    @property
    def capabilities(self) -> MarketCapabilities:
        return MarketCapabilities(mode="live")

    @property
    def as_of(self) -> date:
        return date(2026, 10, 29)

    @property
    def provenance(self) -> str:
        return "stub:market"

    async def get_latest_quotes(self, symbols: Sequence[str]) -> Sequence[Quote]:
        return ()

    async def get_daily_bars(self, symbols: Sequence[str], start: date, end: date) -> Sequence[Bar]:
        self.requested.extend(symbols)
        return tuple(
            bar
            for symbol in symbols
            for bar in self._bars.get(symbol, ())
            if start <= bar.trade_date <= end
        )


def _bar(symbol: str, trade_date: date, close: str) -> Bar:
    return Bar(symbol=symbol, trade_date=trade_date, close_units=price(close), return_units=0)


_AS_OF = date(2026, 10, 19)


async def test_holdings_treat_fund_as_ordinary_holding() -> None:
    """货基按普通持仓处理：与普通标的同口径请求行情并计入持仓。"""
    market = StubMarketData(
        {
            "600519": [_bar("600519", date(2026, 10, 19), "1700.00")],
            "511880": [_bar("511880", date(2026, 10, 19), "100.00")],
        }
    )
    trades = [
        _anchor(),
        _trade(
            trade_date=date(2026, 3, 2),
            category="buy",
            security_code="600519",
            security_name="贵州茅台",
            quantity_units=shares("100"),
            price_units=price("1700.00"),
            amount_units=cents("-170000.00"),
        ),
        _trade(
            trade_date=date(2026, 9, 30),
            category="buy",
            security_code="511880",
            security_name="银华日利货币ETF",
            quantity_units=shares("100"),
            price_units=price("100.00"),
            amount_units=cents("-10000.00"),
        ),
    ]

    holdings, missing, fallback, truncated = await _holdings_at(
        trades, as_of=_AS_OF, market_data=market
    )

    # 按市值降序：600519 17 万 > 511880 1 万。
    assert [item.security_code for item in holdings] == ["600519", "511880"]
    assert missing == []
    assert fallback == []
    assert truncated is False
    assert market.requested == ["511880", "600519"]


async def test_holdings_merge_cbond_issue_code_into_listed_code() -> None:
    """发债代码（754019 曙26发债）归并到上市代码；债券按含费成本估值、不读行情。"""
    market = StubMarketData({"113708": [_bar("113708", date(2026, 10, 19), "110.00")]})
    trades = [
        _anchor(),
        _trade(
            trade_date=date(2026, 7, 1),
            category="new_stock",
            security_code="754019",
            security_name="曙26发债",
            quantity_units=0,
            amount_units=cents("-1000.00"),
        ),
        # 上市代码出现即建立名称 stem（发债 → 上市）唯一映射。
        _trade(
            trade_date=date(2026, 7, 20),
            category="transfer",
            security_code="113708",
            security_name="曙26转债",
        ),
        _trade(
            trade_date=date(2026, 7, 20),
            category="buy",
            security_code="754019",
            security_name="曙26发债",
            quantity_units=shares("1"),
            price_units=price("100.00"),
            # 上市入账行金额为 0：成本只来自 7-1 的申购缴款 1000，避免重复计成本。
            amount_units=cents("0.00"),
        ),
    ]

    holdings, missing, fallback, _truncated = await _holdings_at(
        trades, as_of=_AS_OF, market_data=market
    )

    assert [item.security_code for item in holdings] == ["113708"]
    # 名称取最后一条成交行（发债行），代码已归并到上市代码。
    assert holdings[0].security_name in {"曙26发债", "曙26转债"}
    # 债券不读行情：即使缓存有 110.00 的 bar，也按含费成本 1000.00 估值。
    assert holdings[0].market_value_units == cents("1000.00")
    assert missing == []
    assert fallback == ["113708"]
    assert market.requested == []


async def test_holdings_bond_and_pending_new_stock_fall_back_to_cost() -> None:
    """债券 / 待上市新股缺行情 → 按买入成本估值，不算「缺行情」。"""
    market = StubMarketData()
    trades = [
        _anchor(),
        _trade(
            trade_date=date(2026, 6, 1),
            category="buy",
            security_code="019547",
            security_name="16国债19",
            quantity_units=shares("100"),
            price_units=price("100.00"),
            amount_units=cents("-100000.00"),
        ),
        _trade(
            trade_date=date(2026, 5, 18),
            category="new_stock",
            security_code="001237",
            security_name="惠康科技",
            quantity_units=shares("500"),
            price_units=price("135.00"),
            amount_units=cents("-67500.00"),
        ),
    ]

    holdings, missing, fallback, _truncated = await _holdings_at(
        trades, as_of=_AS_OF, market_data=market
    )

    by_code = {item.security_code: item for item in holdings}
    assert by_code["019547"].market_value_units == cents("100000.00")
    assert by_code["001237"].market_value_units == cents("67500.00")
    assert missing == []
    # 按成本估值清单（仅监控日志用）：待上市新股 + 按成本常态估值的债券。
    assert fallback == ["001237", "019547"]
    # 债券不发起行情请求（待上市新股仍请求行情，只是当前无 bar）。
    assert market.requested == ["001237"]


async def test_holdings_report_missing_price_for_ordinary_stock() -> None:
    """普通股票真缺行情时仍要报 missing（不能把真缺口洗成 ok）。"""
    market = StubMarketData()
    trades = [
        _anchor(),
        _trade(
            trade_date=date(2026, 6, 1),
            category="buy",
            security_code="600519",
            security_name="贵州茅台",
            quantity_units=shares("100"),
            price_units=price("1700.00"),
            amount_units=cents("-170000.00"),
        ),
    ]

    _holdings, missing, fallback, _truncated = await _holdings_at(
        trades, as_of=_AS_OF, market_data=market
    )

    assert missing == ["600519"]
    assert fallback == []


def _asset_row(
    trade_date: date,
    *,
    status: str,
    daily_return_units: int | None,
    total_assets_units: int = 0,
    cashflow_units: int = 0,
    prev_total_assets_units: int | None = None,
) -> AssetDaily:
    return AssetDaily(
        id=f"ast_{trade_date.isoformat()}",
        user_id=_USER,
        trade_date=trade_date,
        cash_units=0,
        market_value_units=0,
        total_assets_units=total_assets_units,
        holding_cost_units=0,
        unrealized_pnl_units=0,
        holding_count=0,
        cashflow_units=cashflow_units,
        prev_total_assets_units=prev_total_assets_units,
        daily_pnl_units=None,
        daily_return_units=daily_return_units,
        status=status,
        status_reason="新股待上市，按认购价估值" if status == "degraded" else None,
        definition_version="1.7",
        rebuilt_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def test_annualized_cagr_uses_peak_cost_and_compounding() -> None:
    """两年资产相对峰值成本翻倍 → CAGR = sqrt(2)-1，而非简单年化 50%。"""
    series = [
        _asset_row(date(2021, 1, 1), status="ok", daily_return_units=0),
        _asset_row(date(2023, 1, 1), status="ok", daily_return_units=0),
    ]

    assert _annualized_cagr(series, total_profit_units=10000, peak_cost_units=10000) == 41421356


def test_annualized_cagr_supports_loss_and_zero_growth() -> None:
    series = [
        _asset_row(date(2019, 1, 1), status="ok", daily_return_units=0),
        _asset_row(date(2020, 1, 1), status="ok", daily_return_units=0),
    ]

    assert _annualized_cagr(series, total_profit_units=-5000, peak_cost_units=10000) == -50000000
    assert _annualized_cagr(series, total_profit_units=0, peak_cost_units=10000) == 0
    assert _annualized_cagr(series, total_profit_units=-10000, peak_cost_units=10000) == -100000000
    assert _annualized_cagr(series, total_profit_units=-10001, peak_cost_units=10000) is None


def test_annualized_cagr_requires_valid_period_and_positive_peak_cost() -> None:
    row = _asset_row(date(2020, 1, 2), status="ok", daily_return_units=0)
    assert _annualized_cagr([], total_profit_units=100, peak_cost_units=100) is None
    assert _annualized_cagr([row], total_profit_units=100, peak_cost_units=100) is None
    assert (
        _annualized_cagr(
            [row, _asset_row(date(2021, 1, 2), status="ok", daily_return_units=0)],
            total_profit_units=100,
            peak_cost_units=0,
        )
        is None
    )
    assert (
        _annualized_cagr(
            [row, _asset_row(date(2021, 1, 2), status="ok", daily_return_units=0)],
            total_profit_units=None,
            peak_cost_units=100,
        )
        is None
    )


def test_first_cash_gap_keeps_money_fund_oversell_as_income() -> None:
    """货基超卖（赎回超余额、券商补记份额）是当日收益，不得被误判成漏记流水缺口。"""
    trades = [
        _trade(
            trade_date=date(2026, 9, 29),
            category="buy",
            security_code="940018",
            security_name="华泰紫金天天发货币",
            quantity_units=shares("106708.53"),
            amount_units=-cents("106708.53"),
            price_units=price("1"),
        ),
        _trade(
            trade_date=date(2026, 9, 30),
            category="sell",
            side="sell",
            security_code="940018",
            security_name="华泰紫金天天发货币",
            quantity_units=shares("106720.80"),
            amount_units=cents("106720.80"),
            price_units=price("1"),
        ),
    ]
    rows = []
    for day, cash in (
        (date(2026, 9, 29), cents("106809.68")),
        (date(2026, 9, 30), cents("106821.95")),
    ):
        row = _asset_row(day, status="ok", daily_return_units=0)
        row.cash_units = cash
        rows.append(row)
    # 09-30 现金多出 12.27（超卖份额的赎回款）；旧逻辑会把它当缺口。
    assert _first_cash_gap(rows, trades) is None


def test_degraded_rows_do_not_break_drawdown_segments() -> None:
    """历史 degraded 行（新股/债券按成本估值）日收益仍有效，不得报 MDD_GAPS。"""
    # 资产表周末不写行：01-01 周四、01-02 周五，下一工作日是 01-05。
    days = [date(2026, 1, day) for day in (1, 2, 5, 6, 7, 8)]
    rows = [
        _asset_row(days[0], status="ok", daily_return_units=None),  # 首日锚点
        _asset_row(days[1], status="ok", daily_return_units=100),
        _asset_row(days[2], status="degraded", daily_return_units=200),
        _asset_row(days[3], status="degraded", daily_return_units=300),
        _asset_row(days[4], status="ok", daily_return_units=400),
        _asset_row(days[5], status="ok", daily_return_units=500),
    ]

    segments, has_gaps, valid_obs = _drawdown_segments(rows)

    assert has_gaps is False
    assert valid_obs == 5
    assert len(segments) == 1
    assert len(segments[0][1]) == 5


def test_blocked_row_still_breaks_drawdown_segments() -> None:
    """blocked 行（真实断链）必须继续断链，不能因放宽 degraded 而吞掉。"""
    days = [date(2026, 1, day) for day in (1, 2, 5, 6, 7)]
    rows = [
        _asset_row(days[0], status="ok", daily_return_units=None),
        _asset_row(days[1], status="ok", daily_return_units=100),
        _asset_row(days[2], status="blocked", daily_return_units=None),
        _asset_row(days[3], status="ok", daily_return_units=300),
        _asset_row(days[4], status="ok", daily_return_units=400),
    ]

    segments, has_gaps, valid_obs = _drawdown_segments(rows)

    assert has_gaps is True
    assert valid_obs == 3
    assert [len(returns) for _, returns in segments] == [1, 2]


def test_current_streak_first_buys_resets_after_full_close() -> None:
    """当前持仓首买日：与 holdings_at 同口径 walk；清仓后重新建仓以新买入日为准。"""
    trades = [
        _anchor(),
        _trade(
            trade_date=date(2026, 3, 2),
            category="buy",
            security_code="600519",
            security_name="贵州茅台",
            quantity_units=shares("100"),
            amount_units=cents("-170000.00"),
        ),
        # 部分卖出（仍持仓）→ 首买不变。
        _trade(
            trade_date=date(2026, 5, 6),
            category="sell",
            side="sell",
            security_code="600519",
            security_name="贵州茅台",
            quantity_units=shares("40"),
            amount_units=cents("72000.00"),
        ),
        # 全部清仓（回到 0）→ streak 重置。
        _trade(
            trade_date=date(2026, 6, 1),
            category="sell",
            side="sell",
            security_code="600519",
            security_name="贵州茅台",
            quantity_units=shares("60"),
            amount_units=cents("108000.00"),
        ),
        # 重新建仓 → 首买 = 07-01。
        _trade(
            trade_date=date(2026, 7, 1),
            category="buy",
            security_code="600519",
            security_name="贵州茅台",
            quantity_units=shares("100"),
            amount_units=cents("-170000.00"),
        ),
        # 另一只标的首买各自独立。
        _trade(
            trade_date=date(2026, 4, 1),
            category="buy",
            security_code="000001",
            security_name="平安银行",
            quantity_units=shares("1000"),
            amount_units=cents("-11000.00"),
        ),
    ]
    # 镜像 balances_ordered：按交易日升序（函数在 trade_date > as_of 处 break，依赖此序）。
    trades.sort(key=lambda t: (t.trade_date, t.occurrence_idx))
    bond_alias, _ = build_bond_alias((t.security_code, t.security_name) for t in trades)
    result = current_streak_first_buys(trades, as_of=date(2026, 10, 19), bond_alias=bond_alias)

    assert result == {"600519": date(2026, 7, 1), "000001": date(2026, 4, 1)}


def test_current_streak_first_buys_excludes_fully_closed_and_future_trades() -> None:
    """已清仓标的不出现；as_of 之后的买入不计入首买；不计持仓的类别不开 streak。"""
    trades = [
        _anchor(),
        # 000002 已全部清仓 → 不应出现在结果里。
        _trade(
            trade_date=date(2026, 3, 2),
            category="buy",
            security_code="000002",
            security_name="万科A",
            quantity_units=shares("100"),
            amount_units=cents("-10000.00"),
        ),
        _trade(
            trade_date=date(2026, 5, 6),
            category="sell",
            side="sell",
            security_code="000002",
            security_name="万科A",
            quantity_units=shares("100"),
            amount_units=cents("12000.00"),
        ),
        # 600519 的买入在 as_of 之后 → 不计入（holdings_at 也会截断）。
        _trade(
            trade_date=date(2026, 11, 2),
            category="buy",
            security_code="600519",
            security_name="贵州茅台",
            quantity_units=shares("100"),
            amount_units=cents("-170000.00"),
        ),
        # transfer 不计持仓 → 即使先于 buy 出现也不开 streak。
        _trade(
            trade_date=date(2026, 6, 1),
            category="transfer",
            security_code="600519",
            security_name="贵州茅台",
        ),
        _trade(
            trade_date=date(2026, 7, 1),
            category="buy",
            security_code="600519",
            security_name="贵州茅台",
            quantity_units=shares("100"),
            amount_units=cents("-170000.00"),
        ),
    ]
    trades.sort(key=lambda t: (t.trade_date, t.occurrence_idx))
    bond_alias, _ = build_bond_alias((t.security_code, t.security_name) for t in trades)
    result = current_streak_first_buys(trades, as_of=date(2026, 10, 19), bond_alias=bond_alias)

    assert result == {"600519": date(2026, 7, 1)}
