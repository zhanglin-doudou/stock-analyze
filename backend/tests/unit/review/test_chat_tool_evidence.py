"""助手工具证据包：指标口径标签 / 净值交易日拆分 / 报告视图裁剪（no_db）。"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from stock_contracts.clock import FrozenClock
from stock_review.application.chat import metrics as metrics_module
from stock_review.application.chat import nav as nav_module
from stock_review.application.chat import portfolio as portfolio_module
from stock_review.application.chat import rounds as rounds_module
from stock_review.application.chat._common import ToolContext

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
