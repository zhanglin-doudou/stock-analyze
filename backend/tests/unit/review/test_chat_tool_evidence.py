"""助手工具证据包：指标口径标签 / 净值交易日拆分 / 报告视图裁剪（no_db）。"""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from stock_contracts.clock import FrozenClock
from stock_contracts.errors import ApiError, ErrorCode
from stock_ledger.repositories.trades import TradeAggregate
from stock_review.application.chat import metrics as metrics_module
from stock_review.application.chat import nav as nav_module
from stock_review.application.chat import period_summary as period_summary_module
from stock_review.application.chat import portfolio as portfolio_module
from stock_review.application.chat import rounds as rounds_module
from stock_review.application.chat import trades as trades_module
from stock_review.application.chat._common import ToolContext
from stock_review.application.chat._flows import (
    PeriodCashFlows,
    compute_pnl_units,
    signs_consistent,
    summarize_period_flows,
)

pytestmark = pytest.mark.no_db


def _ctx(*, market_data: Any = None) -> ToolContext:
    return ToolContext(
        session=None,  # type: ignore[arg-type]
        user_id=uuid.uuid4(),
        clock=FrozenClock(datetime(2026, 7, 2, 10, 0, tzinfo=UTC)),
        market_data=market_data,  # type: ignore[arg-type]
        sector_data=None,  # type: ignore[arg-type]
        settings=SimpleNamespace(rf_annual=Decimal("0.02")),  # type: ignore[arg-type]
    )


def _metric_item(
    metric_id: str,
    *,
    period: str = "2026-06",
    value_units: int | None = 16_164_708,
    unit: str = "ratio",
    precision: int = 8,
) -> SimpleNamespace:
    return SimpleNamespace(
        metric_id=metric_id,
        domain=metric_id.split(".", 1)[0],
        period=period,
        status="ok",
        sample_status="ok",
        value_units=value_units,
        unit=unit,
        precision=precision,
        n=22,
        n_pending=0,
        ci_low_units=None,
        ci_high_units=None,
        reason=None,
        definition_version="1.0",
        data_as_of=date(2026, 6, 30),
    )


async def test_performance_metrics_exposes_window_labels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`timing.drawdown` 必须标成滚动窗口，`perf.win_rate` 标成本期。"""
    result = SimpleNamespace(
        period="2026-06",
        data_as_of=date(2026, 6, 30),
        definition_version="v1",
        assumptions={},
        items=[_metric_item("timing.drawdown"), _metric_item("perf.win_rate")],
    )

    async def _fake_batch(*args: Any, **kwargs: Any) -> Any:
        return result

    monkeypatch.setattr(metrics_module, "batch_metrics", _fake_batch)
    output = await metrics_module.run(_ctx(), {"period": "2026-06"}, prefix="c1_")

    drawdown, win_rate = output.data["items"]
    assert drawdown["display_zh"] == "最大回撤"
    assert drawdown["metric_hint_zh"]
    assert drawdown["window"]["kind"] == "trailing_60td"
    assert drawdown["window"]["days"] == 60
    assert drawdown["window_days"] == 60
    assert "60 个交易日" in drawdown["window"]["label_zh"]

    assert win_rate["display_zh"] == "胜率"
    assert win_rate["window"]["kind"] == "month"
    assert win_rate["window"]["label_zh"] == "本期（2026-06）"
    assert win_rate["window_days"] is None
    assert output.data["period_kind"] == "month"


async def test_nav_report_view_omits_points_and_splits_trading_days(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """报告视图只回摘要；交易日按真实日历拆分，休市日单独计数。"""

    def _row(day: date, total: int) -> SimpleNamespace:
        return SimpleNamespace(
            trade_date=day,
            total_assets_units=total,
            prev_total_assets_units=None,
            daily_return_units=None,
            daily_pnl_units=None,
            status="ok",
            definition_version="v1",
        )

    rows = [
        _row(date(2026, 6, 1), 100_000),
        _row(date(2026, 6, 2), 101_000),
        _row(date(2026, 6, 3), 102_000),
    ]

    class _FakeRepo:
        def __init__(self, session: Any) -> None:
            self.session = session

        async def series(self, user_id: Any, *, definition_version: str) -> list[Any]:
            return rows

        async def latest(self, user_id: Any, *, definition_version: str, on_or_before: date) -> Any:
            return None

    async def _fake_build_state(*args: Any, **kwargs: Any) -> tuple[Any, str]:
        return SimpleNamespace(data_as_of=date(2026, 6, 3)), "v1"

    class _FakeMarket:
        capabilities = SimpleNamespace(mode="live")

        async def get_daily_bars(self, symbols: Any, start: date, end: date) -> list[Any]:
            return [
                SimpleNamespace(trade_date=date(2026, 6, 1)),
                SimpleNamespace(trade_date=date(2026, 6, 3)),
            ]

    monkeypatch.setattr(nav_module, "AssetRepository", _FakeRepo)
    monkeypatch.setattr(nav_module, "get_asset_build_state", _fake_build_state)

    ctx = _ctx(market_data=_FakeMarket())
    report = await nav_module.run(ctx, {"period": "2026-06", "view": "report"}, prefix="c1_")
    assert "points" not in report.data
    assert report.data["summary"]["days"] == 3
    assert report.data["summary"]["trading_days"] == 2
    assert report.data["summary"]["non_trading_days"] == 1

    default = await nav_module.run(
        _ctx(market_data=_FakeMarket()), {"period": "2026-06"}, prefix="c2_"
    )
    assert len(default.data["points"]) == 3


def _flow_trade(
    day: date,
    *,
    category: str = "transfer",
    summary: str = "银证转入",
    amount: int = 0,
) -> SimpleNamespace:
    return SimpleNamespace(
        trade_date=day,
        category=category,
        summary=summary,
        amount_units=amount,
    )


def test_period_flows_classify_real_transfers_only() -> None:
    """窗口 (期初, 期末]：银证转账进 net_transfer，打新资金腿/券商回款进其他外部流。"""
    trades = [
        _flow_trade(date(2026, 5, 29), amount=999_999),  # 期初快照当日，在窗口外
        _flow_trade(date(2026, 6, 1), amount=500_000),
        _flow_trade(date(2026, 6, 2), summary="银证转出", amount=-200_000),
        _flow_trade(date(2026, 6, 3), summary="申购冻结", amount=-300_000),
        _flow_trade(date(2026, 6, 4), category="broker_action", summary="申购还款", amount=100_000),
        _flow_trade(date(2026, 6, 5), category="buy", summary="证券买入", amount=-888_888),
    ]
    flows = summarize_period_flows(trades, start=date(2026, 5, 29), end=date(2026, 6, 30))
    assert flows.available
    assert flows.net_transfer_units == 300_000
    assert flows.net_other_units == -200_000
    assert flows.transfer_rows == 4


@pytest.mark.parametrize(
    ("amount", "expected"),
    [(500_000, 500_000), (-200_000, -200_000), (0, 0)],
)
def test_period_flows_net_transfer_sign(amount: int, expected: int) -> None:
    """银证净转入正=转入、负=转出、零=本期无转账。"""
    trades = [_flow_trade(date(2026, 6, 3), amount=amount)]
    flows = summarize_period_flows(trades, start=date(2026, 5, 29), end=date(2026, 6, 30))
    assert flows.net_transfer_units == expected
    assert flows.net_other_units == 0


def test_period_flows_without_bills_is_missing() -> None:
    """全历史无任何流水：数据源缺失，返回 None 而不是伪造 0。"""
    flows = summarize_period_flows([], start=date(2026, 5, 29), end=date(2026, 6, 30))
    assert flows.available is False
    assert flows.net_transfer_units is None
    assert flows.net_other_units is None


async def test_load_period_flows_quiet_window_is_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """账本有流水但本期无资金腿：净转入是有效 0，不判数据源缺失。"""
    from stock_review.application.chat import _flows

    class _Repo:
        def __init__(self, session: Any) -> None:
            self.session = session

        async def balances_ordered(
            self, user_id: Any, *, period_start: Any = None, period_end: Any = None
        ) -> list[Any]:
            return []

        async def first_bill(self, user_id: Any, *, account: Any = None) -> Any:
            return object()

    monkeypatch.setattr(_flows, "TradeRepository", _Repo)
    flows = await _flows.load_period_flows(
        None,  # type: ignore[arg-type]
        user_id=uuid.uuid4(),
        start=date(2026, 5, 29),
        end=date(2026, 6, 30),
    )
    assert flows.available is True
    assert flows.net_transfer_units == 0
    assert flows.net_other_units == 0


async def test_load_period_flows_missing_when_no_bills(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stock_review.application.chat import _flows

    class _Repo:
        def __init__(self, session: Any) -> None:
            self.session = session

        async def balances_ordered(
            self, user_id: Any, *, period_start: Any = None, period_end: Any = None
        ) -> list[Any]:
            return []

        async def first_bill(self, user_id: Any, *, account: Any = None) -> Any:
            return None

    monkeypatch.setattr(_flows, "TradeRepository", _Repo)
    flows = await _flows.load_period_flows(
        None,  # type: ignore[arg-type]
        user_id=uuid.uuid4(),
        start=date(2026, 5, 29),
        end=date(2026, 6, 30),
    )
    assert flows.available is False
    assert flows.net_transfer_units is None


def test_pnl_formula_and_bridge_identity() -> None:
    """pnl = 期末 − 期初 − 银证净转入 − 其他外部资金流；三项之和回到期末。"""
    positive = PeriodCashFlows(500_000, 0, 1, "ledger")
    pnl = compute_pnl_units(begin_total_units=1_000_000, end_total_units=1_200_000, flows=positive)
    assert pnl == -300_000
    assert 1_000_000 + 500_000 + pnl == 1_200_000

    negative = PeriodCashFlows(-200_000, 0, 1, "ledger")
    assert (
        compute_pnl_units(begin_total_units=1_000_000, end_total_units=700_000, flows=negative)
        == -100_000
    )

    zero = PeriodCashFlows(0, 0, 0, "ledger")
    assert (
        compute_pnl_units(begin_total_units=1_000_000, end_total_units=1_100_000, flows=zero)
        == 100_000
    )
    assert compute_pnl_units(begin_total_units=None, end_total_units=1, flows=zero) is None
    assert (
        compute_pnl_units(
            begin_total_units=1,
            end_total_units=2,
            flows=PeriodCashFlows(None, None, 0, "missing"),
        )
        is None
    )


def test_pnl_twr_direction_flag() -> None:
    assert signs_consistent(100, 100) is True
    assert signs_consistent(-100, -100) is True
    assert signs_consistent(100, -100) is False
    assert signs_consistent(-100, 100) is False
    assert signs_consistent(0, 100) is True  # 0 视为中性
    assert signs_consistent(None, 100) is None


def _nav_row(
    day: date,
    total: int,
    prev: int | None,
    daily_return: int | None,
    *,
    status: str = "ok",
) -> SimpleNamespace:
    return SimpleNamespace(
        trade_date=day,
        total_assets_units=total,
        prev_total_assets_units=prev,
        daily_return_units=daily_return,
        daily_pnl_units=None,
        status=status,
        definition_version="v1",
    )


async def _nav_with_flows(
    monkeypatch: pytest.MonkeyPatch,
    *,
    rows: list[SimpleNamespace],
    begin_row: SimpleNamespace | None,
    flows: PeriodCashFlows,
) -> Any:
    class _FakeRepo:
        def __init__(self, session: Any) -> None:
            self.session = session

        async def series(self, user_id: Any, *, definition_version: str) -> list[Any]:
            return rows

        async def latest(self, user_id: Any, *, definition_version: str, on_or_before: date) -> Any:
            return begin_row

    async def _fake_build_state(*args: Any, **kwargs: Any) -> tuple[Any, str]:
        as_of = rows[-1].trade_date if rows else date(2026, 6, 30)
        return SimpleNamespace(data_as_of=as_of), "v1"

    async def _fake_flows(*args: Any, **kwargs: Any) -> PeriodCashFlows:
        return flows

    monkeypatch.setattr(nav_module, "AssetRepository", _FakeRepo)
    monkeypatch.setattr(nav_module, "get_asset_build_state", _fake_build_state)
    monkeypatch.setattr(nav_module, "load_period_flows", _fake_flows)
    return await nav_module.run(_ctx(), {"period": "2026-06", "view": "report"}, prefix="c1_")


async def test_nav_pnl_bridges_assets_and_net_transfer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """资产涨但净转入更大时 pnl 为负；与 TWR 方向不一致要显式降级标注。"""
    rows = [
        _nav_row(date(2026, 6, 1), 1_100_000, 1_000_000, 1_000_000),
        _nav_row(date(2026, 6, 2), 1_200_000, 1_100_000, 1_000_000),
    ]
    begin = SimpleNamespace(trade_date=date(2026, 5, 29), total_assets_units=1_000_000, status="ok")
    result = await _nav_with_flows(
        monkeypatch,
        rows=rows,
        begin_row=begin,
        flows=PeriodCashFlows(500_000, 0, 1, "ledger"),
    )
    summary = result.data["summary"]
    assert summary["pnl"] == "-3000.00"
    assert summary["net_transfer"] == "5000.00"
    assert summary["pnl_begin_source"] == "snapshot"
    assert summary["pnl_twr_consistent"] is False
    assert "NAV_PNL_TWR_DIVERGENCE" in [item.code for item in result.missing]


async def test_nav_pnl_consistent_with_twr(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_nav_row(date(2026, 6, 1), 1_100_000, 1_000_000, 1_000_000)]
    begin = SimpleNamespace(trade_date=date(2026, 5, 29), total_assets_units=1_000_000, status="ok")
    result = await _nav_with_flows(
        monkeypatch,
        rows=rows,
        begin_row=begin,
        flows=PeriodCashFlows(0, 0, 0, "ledger"),
    )
    summary = result.data["summary"]
    assert summary["pnl"] == "1000.00"
    assert summary["pnl_twr_consistent"] is True
    # 单行只有 1 个观测，回撤不足最小样本 → 整体降级并透出缺口语义。
    assert result.status.value == "degraded"
    assert "NAV_MDD_INSUFFICIENT" in [item.code for item in result.missing]


async def test_nav_pnl_falls_back_to_prev_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """期初无快照时用首行 prev_total 作为起点（与 TWR 复合起点一致）。"""
    rows = [_nav_row(date(2026, 6, 1), 1_050_000, 1_000_000, 5_000_000)]
    result = await _nav_with_flows(
        monkeypatch,
        rows=rows,
        begin_row=None,
        flows=PeriodCashFlows(0, 0, 0, "ledger"),
    )
    summary = result.data["summary"]
    assert summary["pnl"] == "500.00"
    assert summary["pnl_begin_source"] == "prev_row"
    assert result.status.value == "degraded"  # 单行不足以计算回撤


async def test_nav_pnl_missing_when_no_asset_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = await _nav_with_flows(
        monkeypatch,
        rows=[],
        begin_row=None,
        flows=PeriodCashFlows(None, None, 0, "missing"),
    )
    summary = result.data["summary"]
    assert summary["pnl"] is None
    codes = [item.code for item in result.missing]
    assert "NAV_PNL_BEGIN_MISSING" in codes
    assert "NAV_PNL_END_MISSING" in codes


async def test_nav_mdd_ignores_bank_transfer_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """银证转出腰斩总资产但日收益为 0：回撤必须是 0.00%，不得按资产水平算。"""
    rows = [
        _nav_row(date(2026, 6, 1), 1_000_000, 1_000_000, 0),
        _nav_row(date(2026, 6, 2), 500_000, 1_000_000, 0),  # 当日转出 50 万
        _nav_row(date(2026, 6, 3), 500_000, 500_000, 0),
    ]
    result = await _nav_with_flows(
        monkeypatch,
        rows=rows,
        begin_row=None,
        flows=PeriodCashFlows(-500_000, 0, 1, "ledger"),
    )
    summary = result.data["summary"]
    assert summary["max_drawdown_pct"] == "0.00%"
    assert summary["max_drawdown_peak_date"] is None
    assert summary["max_drawdown_trough_date"] is None
    assert not [item.code for item in result.missing if item.code.startswith("NAV_MDD")]


async def test_nav_mdd_matches_twr_after_transfer_in_and_drop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """转入 50 万后持仓跌 10%：回撤 10%（不是按膨胀后资产稀释的 6.67%），与 TWR 同源。"""
    rows = [
        _nav_row(date(2026, 6, 1), 1_000_000, 1_000_000, 0),
        _nav_row(date(2026, 6, 2), 1_500_000, 1_000_000, 0),  # 当日转入 50 万
        _nav_row(date(2026, 6, 3), 1_350_000, 1_500_000, -10_000_000),
    ]
    result = await _nav_with_flows(
        monkeypatch,
        rows=rows,
        begin_row=None,
        flows=PeriodCashFlows(500_000, 0, 1, "ledger"),
    )
    summary = result.data["summary"]
    assert summary["twr_pct"] == "-10.00%"
    assert summary["max_drawdown_pct"] == "10.00%"
    assert summary["max_drawdown_peak_date"] == "2026-06-02"
    assert summary["max_drawdown_trough_date"] == "2026-06-03"


async def test_nav_mdd_insufficient_without_usable_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """没有有效日收益：回撤显式为 null + NAV_MDD_INSUFFICIENT，不用 0 冒充。"""
    rows = [
        _nav_row(date(2026, 6, 1), 1_000_000, None, None),
        _nav_row(date(2026, 6, 2), 1_000_000, None, None),
    ]
    result = await _nav_with_flows(
        monkeypatch,
        rows=rows,
        begin_row=None,
        flows=PeriodCashFlows(0, 0, 0, "ledger"),
    )
    summary = result.data["summary"]
    assert summary["max_drawdown_pct"] is None
    assert summary["max_drawdown_peak_date"] is None
    assert summary["max_drawdown_trough_date"] is None
    assert "NAV_MDD_INSUFFICIENT" in [item.code for item in result.missing]


async def test_nav_mdd_reports_gaps_for_blocked_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """中途 blocked 断链：按段计算并透出 NAV_MDD_GAPS。"""
    rows = [
        _nav_row(date(2026, 6, 1), 1_000_000, 1_000_000, 0),
        _nav_row(date(2026, 6, 2), 1_000_000, 1_000_000, None, status="blocked"),
        _nav_row(date(2026, 6, 3), 1_000_000, 1_000_000, 0),
        _nav_row(date(2026, 6, 4), 1_000_000, 1_000_000, 0),
    ]
    result = await _nav_with_flows(
        monkeypatch,
        rows=rows,
        begin_row=None,
        flows=PeriodCashFlows(0, 0, 0, "ledger"),
    )
    assert result.data["summary"]["max_drawdown_pct"] == "0.00%"
    assert "NAV_MDD_GAPS" in [item.code for item in result.missing]


async def test_nav_mdd_flags_unreliable_but_keeps_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """|日收益| > 100%（极小分母等异常）返回数值并透出 NAV_MDD_UNRELIABLE。"""
    rows = [
        _nav_row(date(2026, 6, 1), 1_000_000, 1_000_000, 200_000_000),
        _nav_row(date(2026, 6, 2), 900_000, 1_000_000, -10_000_000),
    ]
    result = await _nav_with_flows(
        monkeypatch,
        rows=rows,
        begin_row=None,
        flows=PeriodCashFlows(0, 0, 0, "ledger"),
    )
    assert result.data["summary"]["max_drawdown_pct"] == "10.00%"
    assert "NAV_MDD_UNRELIABLE" in [item.code for item in result.missing]


async def test_nav_citations_point_to_asset_series(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """citations 不再错标 GET /nav 的 field=max_drawdown，改为资产序列真实端点。"""
    rows = [
        _nav_row(date(2026, 6, 1), 1_000_000, 1_000_000, 0),
        _nav_row(date(2026, 6, 2), 900_000, 1_000_000, -10_000_000),
    ]
    result = await _nav_with_flows(
        monkeypatch,
        rows=rows,
        begin_row=None,
        flows=PeriodCashFlows(0, 0, 0, "ledger"),
    )
    by_label = {item.label: item for item in result.citations}
    mdd = by_label["最大回撤"]
    assert mdd.source_endpoint == "GET /api/v1/assets/chart"
    assert mdd.source_params["field"] == "max_drawdown"
    assert mdd.source_params["basis"] == "daily_return_units"
    assert by_label["区间 TWR"].source_endpoint == "GET /api/v1/assets/chart"
    assert by_label["期间银证净转入"].source_endpoint == "GET /api/v1/trades"


async def test_nav_queries_build_definition_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """资产序列只取当前构建口径版本，旧版本行不得混入回撤。"""
    seen: list[str] = []

    class _FakeRepo:
        def __init__(self, session: Any) -> None:
            self.session = session

        async def series(self, user_id: Any, *, definition_version: str) -> list[Any]:
            seen.append(definition_version)
            return [_nav_row(date(2026, 6, 1), 1_000_000, 1_000_000, 0)]

        async def latest(self, user_id: Any, *, definition_version: str, on_or_before: date) -> Any:
            return None

    async def _fake_build_state(*args: Any, **kwargs: Any) -> tuple[Any, str]:
        return SimpleNamespace(data_as_of=date(2026, 6, 1)), "2.9"

    async def _fake_flows(*args: Any, **kwargs: Any) -> PeriodCashFlows:
        return PeriodCashFlows(0, 0, 0, "ledger")

    monkeypatch.setattr(nav_module, "AssetRepository", _FakeRepo)
    monkeypatch.setattr(nav_module, "get_asset_build_state", _fake_build_state)
    monkeypatch.setattr(nav_module, "load_period_flows", _fake_flows)

    result = await nav_module.run(_ctx(), {"period": "2026-06", "view": "report"}, prefix="c1_")

    assert seen == ["2.9"]
    assert result.data["definition_version"] == "2.9"


# ── period_summary：net_transfer / pnl / 数据源缺失 ───────────────


def _asset_row(day: date, total: int, *, status: str = "ok") -> SimpleNamespace:
    return SimpleNamespace(
        trade_date=day,
        total_assets_units=total,
        cash_units=total // 2,
        market_value_units=total - total // 2,
        status=status,
    )


async def _period_summary_with_trades(
    monkeypatch: pytest.MonkeyPatch,
    *,
    trades: list[SimpleNamespace],
    end_total: int,
) -> Any:
    begin_row = _asset_row(date(2026, 5, 29), 1_000_000)
    end_row = _asset_row(date(2026, 6, 30), end_total)

    class _FakeAssets:
        def __init__(self, session: Any) -> None:
            self.session = session

        async def latest(self, user_id: Any, *, definition_version: str, on_or_before: date) -> Any:
            return begin_row if on_or_before < end_row.trade_date else end_row

    class _FakeTrades:
        def __init__(self, session: Any) -> None:
            self.session = session

        async def balances_ordered(
            self, user_id: Any, *, period_end: date | None = None
        ) -> list[Any]:
            return trades

    async def _fake_holdings(*args: Any, **kwargs: Any) -> tuple[Any, Any, Any, Any]:
        return [], [], [], False

    async def _fake_build_state(*args: Any, **kwargs: Any) -> tuple[Any, str]:
        return SimpleNamespace(state="ok", status_reason=None, data_as_of=end_row.trade_date), "v1"

    monkeypatch.setattr(period_summary_module, "AssetRepository", _FakeAssets)
    monkeypatch.setattr(period_summary_module, "TradeRepository", _FakeTrades)
    monkeypatch.setattr(period_summary_module, "holdings_at", _fake_holdings)
    monkeypatch.setattr(period_summary_module, "get_asset_build_state", _fake_build_state)
    return await period_summary_module.run(_ctx(), {"period": "2026-06"}, prefix="c1_")


@pytest.mark.parametrize(
    ("transfer_units", "end_total", "expected_transfer", "expected_pnl"),
    [
        (500_000, 1_200_000, "5000.00", "-3000.00"),
        (-200_000, 700_000, "-2000.00", "-1000.00"),
        (0, 1_100_000, "0.00", "1000.00"),
    ],
)
async def test_period_summary_exposes_net_transfer_and_pnl(
    monkeypatch: pytest.MonkeyPatch,
    transfer_units: int,
    end_total: int,
    expected_transfer: str,
    expected_pnl: str,
) -> None:
    """正/负/零净转入都落到 net_transfer，并用同一公式给出 pnl。"""
    trades = [
        _flow_trade(date(2026, 6, 2), category="buy", summary="证券买入", amount=-10_000),
        _flow_trade(date(2026, 6, 3), amount=transfer_units),
    ]
    result = await _period_summary_with_trades(monkeypatch, trades=trades, end_total=end_total)
    assert result.data["net_transfer"] == expected_transfer
    assert result.data["pnl"] == expected_pnl
    assert result.data["net_other_cashflow"] == "0.00"


async def test_period_summary_reports_missing_transfer_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """账本完全无流水：net_transfer/pnl 返回 null 并给 missing code，不伪造 0。"""
    result = await _period_summary_with_trades(monkeypatch, trades=[], end_total=1_100_000)
    assert result.data["net_transfer"] is None
    assert result.data["pnl"] is None
    assert "PERIOD_SUMMARY_TRANSFER_SOURCE_MISSING" in [item.code for item in result.missing]


async def test_portfolio_report_view_closes_cross_period_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """报告视图关闭跨期回合榜单与重复持仓表，但保留全历史最大回撤。"""
    holding = SimpleNamespace(
        security_code="600000",
        security_name="浦发银行",
        quantity_units=100,
        cost_units=1_000,
        market_value_units=1_100,
        weight_ratio_units=10_000_000,
    )
    round_item = SimpleNamespace(
        round_id="rnd_1",
        security_code="600000",
        security_name="浦发银行",
        close_date=date(2026, 6, 20),
        pnl_units=1_000,
        return_rate_units=1_000_000,
        holding_days=3,
    )
    result = SimpleNamespace(
        asset=SimpleNamespace(
            status="ok",
            market_value_units=1_100,
            cash_units=900,
            total_assets_units=2_000,
            position_ratio_units=55_000_000,
            total_profit_units=100,
            max_invested_cost_units=1_000,
            total_fees_units=1,
            bill_start_date=date(2026, 1, 1),
            bill_end_date=date(2026, 6, 30),
            initial_capital_units=1_000,
            annualized_return_ratio_units=6_000_000,
            holdings=[holding],
        ),
        history=SimpleNamespace(
            status="ok",
            closed_security_count=1,
            closed_round_count=1,
            win_count=1,
            loss_count=0,
            flat_count=0,
            win_ratio_units=100_000_000,
            loss_ratio_units=0,
            flat_ratio_units=0,
            max_profit_units=1_000,
            max_profit_round=round_item,
            top_rounds=[round_item],
            bottom_rounds=[round_item],
            top_holding_rounds=[round_item],
            max_drawdown=SimpleNamespace(
                from_date=date(2026, 5, 1),
                to_date=date(2026, 5, 10),
                duration_days=9,
                recovery_days=3,
                mdd_units=12_000_000,
                sample_status="ok",
                reason=None,
            ),
        ),
        as_of=date(2026, 6, 30),
        data_as_of=date(2026, 6, 30),
        legacy_period="2026-06",
        metrics_period="2026-06",
        status="ok",
        build_state="current",
        definition_version="v1",
        missing=[],
    )

    async def _fake_dashboard(*args: Any, **kwargs: Any) -> Any:
        return result

    monkeypatch.setattr(portfolio_module, "build_dashboard", _fake_dashboard)

    report = await portfolio_module.run(_ctx(), {"view": "report"}, prefix="c1_")
    assert "holdings" not in report.data["asset"]
    assert "top_rounds" not in report.data["history"]
    assert "bottom_rounds" not in report.data["history"]
    assert report.data["history"]["max_drawdown"]["mdd_pct"] == "12.00%"
    assert report.data["history"]["win_ratio_pct"] == "100.00%"

    default = await portfolio_module.run(_ctx(), {}, prefix="c2_")
    assert default.data["asset"]["holdings"]
    assert default.data["history"]["top_rounds"]


async def test_rounds_glossary_only_keeps_hit_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回合词表只留本页命中 code；零结果不带词表。"""

    def _page(items: list[Any]) -> SimpleNamespace:
        return SimpleNamespace(
            items=items,
            period="2026-06",
            definition_version="v1",
            bucket_basis="days",
            data_as_of=date(2026, 6, 30),
            flag_glossary=[
                SimpleNamespace(
                    code="first_entry",
                    label_zh="首次建仓",
                    label_en="First entry",
                    description_zh="首次买入",
                    description_en="First buy",
                ),
                SimpleNamespace(
                    code="chase",
                    label_zh="追涨",
                    label_en="Chase",
                    description_zh="高位追买",
                    description_en="Buy high",
                ),
            ],
            flag_config=None,
            summary=None,
            next_cursor=None,
            has_more=False,
            missing=[],
        )

    item = SimpleNamespace(
        round_id="rnd_1",
        security_code="600000",
        security_name="浦发银行",
        status="closed",
        open_date=date(2026, 6, 1),
        close_date=date(2026, 6, 10),
        holding_trading_days=6,
        bucket="short",
        pnl_units=12_345,
        return_rate_units=1_234_567,
        flags=["first_entry"],
        status_counts={"hit": 1},
        quality=None,
        rank=1,
    )

    async def _fake_page_with_item(*args: Any, **kwargs: Any) -> Any:
        return _page([item])

    monkeypatch.setattr(rounds_module, "get_insights_page", _fake_page_with_item)
    output = await rounds_module.run_list(_ctx(), {"period": "2026-06"}, prefix="c1_")
    assert [entry["code"] for entry in output.data["flag_glossary"]] == ["first_entry"]

    async def _fake_empty_page(*args: Any, **kwargs: Any) -> Any:
        return _page([])

    monkeypatch.setattr(rounds_module, "get_insights_page", _fake_empty_page)
    empty = await rounds_module.run_list(_ctx(), {"period": "2026-06"}, prefix="c2_")
    assert empty.data["flag_glossary"] == []
    assert empty.data["items"] == []


# ── trades_query：mode=summary / full ─────────────────────────────


def _trade_row(
    *,
    category: str | None,
    side: str = "buy",
    code: str = "600000",
    name: str = "浦发银行",
    amount_units: int = -100_100,
    day: date = date(2026, 6, 3),
    dedupe_key: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        dedupe_key=dedupe_key or f"{code}-{day}-{category}-{side}",
        trade_date=day,
        security_code=code,
        security_name=name,
        side=side,
        category=category,
        quantity_units=10_000,
        price_units=10_010_000,
        amount_units=amount_units,
    )


def _trade_config() -> SimpleNamespace:
    return SimpleNamespace(
        window_trading_days=5,
        near_equal_tolerance_bps=50,
        chase_margin_bps=300,
        stop_loss_margin_bps=-500,
        short_term_margin_bps=200,
    )


def _patch_trades(
    monkeypatch: pytest.MonkeyPatch,
    *,
    rows: list[SimpleNamespace],
    count: int,
    category_counts: dict[str, int] | None = None,
) -> None:
    """把 trades.run 的 DB 依赖替换成内存假实现（no_db）。"""

    class _Repo:
        def __init__(self, session: Any) -> None:
            self.session = session

        async def page(self, *args: Any, **kwargs: Any) -> tuple[list[Any], None]:
            return list(rows), None

        async def aggregate(self, *args: Any, **kwargs: Any) -> TradeAggregate:
            return TradeAggregate(
                count=count,
                buy_count=count,
                sell_count=0,
                buy_amount_units=abs(sum(row.amount_units for row in rows)),
                sell_amount_units=0,
                net_amount_units=sum(row.amount_units for row in rows),
            )

        async def category_counts(self, *args: Any, **kwargs: Any) -> dict[str, int]:
            return dict(category_counts or {})

    async def _fake_config(*args: Any, **kwargs: Any) -> tuple[Any, str]:
        return _trade_config(), "hash_1"

    async def _fake_flags(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {}

    async def _fake_stale(*args: Any, **kwargs: Any) -> bool:
        return False

    monkeypatch.setattr(trades_module, "TradeRepository", _Repo)
    monkeypatch.setattr(trades_module, "load_flag_config", _fake_config)
    monkeypatch.setattr(trades_module, "trade_flag_glossary", lambda config: [])
    monkeypatch.setattr(trades_module, "load_trade_flags", _fake_flags)
    monkeypatch.setattr(trades_module, "has_stale_flags", _fake_stale)


async def test_trades_query_defaults_to_summary_without_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """默认 summary：无 items/citations，保留汇总并给出 category_label_summary。"""
    rows = [
        _trade_row(category="buy"),
        _trade_row(category="buy", side="sell", dedupe_key="k2"),
        _trade_row(category="sell", side="sell", dedupe_key="k3"),
        _trade_row(category=None, side="transfer", dedupe_key="k4"),
    ]
    _patch_trades(
        monkeypatch,
        rows=rows,
        count=4,
        category_counts={"buy": 2, "sell": 1, "": 1},
    )

    result = await trades_module.run(_ctx(), {"period": "2026-06"}, prefix="c1_")

    data = result.data
    assert "items" not in data
    assert result.citations == ()
    assert result.row_count == 4
    assert data["period"] == "2026-06"
    assert data["summary"]["count"] == 4
    assert data["category_label_summary"] == [
        {"category": "buy", "category_label": "买入", "count": 2},
        {"category": "", "category_label": "未分类", "count": 1},
        {"category": "sell", "category_label": "卖出", "count": 1},
    ]
    # summary 只回必要汇总，不重复输出阈值配置。
    assert "flag_config" not in data


async def test_trades_query_full_keeps_items_and_citations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """mode=full 保持原结构：逐笔 items + citations + flag_config。"""
    rows = [
        _trade_row(category="buy"),
        _trade_row(category="sell", side="sell", dedupe_key="k2"),
    ]
    _patch_trades(monkeypatch, rows=rows, count=2, category_counts={"buy": 1, "sell": 1})

    result = await trades_module.run(_ctx(), {"period": "2026-06", "mode": "full"}, prefix="c1_")

    data = result.data
    assert len(data["items"]) == 2
    assert len(result.citations) == 2
    assert result.row_count == 2
    assert "category_label_summary" not in data
    assert "flag_config" in data
    assert set(data["items"][0]) == {
        "trade_date",
        "security_code",
        "security_name",
        "side",
        "category_label",
        "quantity",
        "price",
        "amount",
        "flags",
    }


async def test_trades_query_summary_category_counts_ignore_item_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """类别计数来自 SQL 聚合，不随 items 是否截断而变化。"""
    # page 只回 1 条（模拟明细侧截断），但聚合口径仍是 50 条。
    _patch_trades(
        monkeypatch,
        rows=[_trade_row(category="buy")],
        count=50,
        category_counts={"buy": 50},
    )

    result = await trades_module.run(_ctx(), {"period": "2026-06"}, prefix="c1_")

    assert result.row_count == 50
    assert result.data["summary"]["count"] == 50
    assert result.data["category_label_summary"] == [
        {"category": "buy", "category_label": "买入", "count": 50}
    ]


async def test_trades_query_summary_empty_result_has_zero_categories(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_trades(monkeypatch, rows=[], count=0, category_counts={})

    result = await trades_module.run(_ctx(), {"period": "2026-06"}, prefix="c1_")

    assert result.row_count == 0
    assert result.citations == ()
    assert result.data["summary"]["count"] == 0
    assert result.data["category_label_summary"] == []


async def test_trades_query_invalid_mode_is_parameter_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_trades(monkeypatch, rows=[], count=0, category_counts={})

    with pytest.raises(ApiError) as exc_info:
        await trades_module.run(_ctx(), {"period": "2026-06", "mode": "detail"}, prefix="c1_")

    assert exc_info.value.code is ErrorCode.VALIDATION_ERROR


async def test_trades_query_summary_cuts_payload_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """summary 的字符体积应明显低于 full（同一批 30 行流水）。"""
    rows = [_trade_row(category="buy", dedupe_key=f"buy-{index}") for index in range(30)]
    _patch_trades(
        monkeypatch,
        rows=rows,
        count=30,
        category_counts={"buy": 30},
    )

    summary = await trades_module.run(_ctx(), {"period": "2026-06"}, prefix="c1_")
    full = await trades_module.run(_ctx(), {"period": "2026-06", "mode": "full"}, prefix="c2_")

    summary_chars = len(json.dumps(summary.data, ensure_ascii=False))
    full_chars = len(json.dumps(full.data, ensure_ascii=False))
    full_payload_chars = len(
        json.dumps(
            {"data": full.data, "citations": [asdict(item) for item in full.citations]},
            ensure_ascii=False,
            default=str,
        )
    )

    assert summary_chars < full_chars * 0.4
    assert summary_chars < full_payload_chars * 0.2
