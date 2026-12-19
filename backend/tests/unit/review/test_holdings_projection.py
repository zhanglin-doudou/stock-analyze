"""认知策略 P0（T-CS-03）：holding / exposure / snapshot 投影单测。

纯计算：`project_day` 不读库、不读时钟；数量/成本来自 `PositionReplay`。
金标 G1/G2a、行业 PIT 四态、blocked 日、snapshot 行域与 before/after 权重。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from stock_ledger.models import Trade
from stock_review.application.holdings import (
    INDUSTRY_MISSING,
    INDUSTRY_NOT_APPLICABLE,
    INDUSTRY_NOT_COVERED,
    INDUSTRY_PIT,
    SECTOR_DATA_MISSING,
    SECTOR_HISTORY_NOT_COVERED,
    SECTOR_MEMBERSHIP_MISSING,
    SECTOR_SYMBOL_NOT_MAPPED,
    IndustryResolver,
    project_day,
)
from stock_review.application.replay import PositionReplay
from stock_review.application.valuation import PositionValue

_USER = uuid.uuid4()
_REBUILT_AT = datetime.fromisoformat("2026-01-05T17:00:00+08:00")
_DAY = date(2026, 1, 5)


def _trade(
    trade_id: str,
    *,
    trade_date: date = _DAY,
    code: str,
    side: str = "buy",
    qty: int = 0,
    price_units: int = 0,
    amount_units: int = 0,
    category: str | None = None,
) -> Trade:
    return Trade(
        id=trade_id,
        user_id=_USER,
        batch_id=None,
        trade_date=trade_date,
        security_code=code,
        security_name=code,
        side=side,
        quantity_units=qty,
        price_units=price_units,
        amount_units=amount_units,
        commission_units=0,
        stamp_tax_units=0,
        other_fee_units=0,
        cash_balance_units=None,
        cash_balance_available=False,
        category=category or side,
        occurrence_idx=0,
        line_no=1,
        source="import",
        version=1,
        summary=category or side,
        dedupe_key=f"dedupe:{trade_id}",
    )


def _steps(trades: list[Trade]):
    return {step.trade_id: step for step in PositionReplay().run(trades)}


def _resolver(
    timeline: dict[str, list[tuple[date, date | None, str]]] | None = None,
    *,
    names: dict[str, str] | None = None,
    dataset_present: bool = True,
) -> IndustryResolver:
    return IndustryResolver(
        timeline or {},
        names or {},
        dataset_present=dataset_present,
        classification_version="THS",
    )


def _asset_row(
    *, cash: int, market_value: int, cost: int, total: int | None = None
) -> dict[str, object]:
    total_assets = cash + market_value if total is None else total
    return {
        "id": "ast_1",
        "cash_units": cash,
        "market_value_units": market_value,
        "total_assets_units": total_assets,
        "holding_cost_units": cost,
        "unrealized_pnl_units": market_value - cost,
    }


def _project(
    *,
    asset_row: dict[str, object],
    holdings: dict[str, int],
    cost_basis: dict[str, int],
    values: dict[str, PositionValue],
    trades: list[Trade],
    industry: IndustryResolver | None = None,
    prev_weights: dict[str, dict[str, int | None]] | None = None,
    prev_status: str | None = None,
    status: str = "ok",
    status_reason: str | None = None,
    equity_mv: int = 0,
    equity_cost: int = 0,
):
    return project_day(
        user_id=_USER,
        trade_date=_DAY,
        rebuilt_at=_REBUILT_AT,
        status=status,
        status_reason=status_reason,
        asset_row=asset_row,
        holdings=holdings,
        cost_basis=cost_basis,
        values=values,
        day_trades=trades,
        steps=_steps(trades),
        ladder={},
        industry=industry,
        security_names={},
        sector_as_of=date(2026, 1, 3),
        classification_version="THS",
        data_as_of=date(2026, 1, 5),
        holdings_built_through=_DAY,
        asset_definition_version="2.9",
        holding_def_version="1.0|2.9",
        total_assets=int(asset_row["total_assets_units"]),
        equity_market_value=equity_mv,
        equity_cost=equity_cost,
        mapped_market_value=0,
        prev_weights=prev_weights,
        prev_exposure_status=prev_status,
    )


def test_g1_g2a_weights_hhi_and_industry_coverage() -> None:
    """G1/G2a：四个权重分口径、HHI/覆盖率、E_map>0 仍出行业权重。"""
    a = _trade(
        "t_a", code="600000", qty=1000 * 10**4, price_units=10 * 10**6, amount_units=-500_000
    )
    b = _trade("t_b", code="300001", qty=1000 * 10**4, price_units=3 * 10**6, amount_units=-200_000)
    values = {
        "600000": PositionValue("600000", 1000 * 10**4, 12 * 10**6, 600_000, "market"),
        "300001": PositionValue("300001", 1000 * 10**4, 3 * 10**6, 300_000, "market"),
    }
    projection = _project(
        asset_row=_asset_row(cash=100_000, market_value=900_000, cost=700_000),
        holdings={"600000": 1000 * 10**4, "300001": 1000 * 10**4},
        cost_basis={"600000": 500_000, "300001": 200_000},
        values=values,
        trades=[a, b],
        industry=_resolver({"600000": [(date(2020, 1, 1), None, "I1")]}, names={"I1": "行业1"}),
        equity_mv=900_000,
        equity_cost=700_000,
    )
    rows = {row["security_code"]: row for row in projection.holding_rows}
    assert rows["600000"]["weight_mv_total_units"] == 60_000_000
    assert rows["600000"]["weight_cost_total_units"] == 50_000_000
    assert rows["600000"]["weight_mv_equity_units"] == 66_666_667
    assert rows["600000"]["weight_cost_equity_units"] == 71_428_571
    assert rows["600000"]["weight_industry_units"] == 100_000_000
    assert rows["300001"]["weight_mv_equity_units"] == 33_333_333
    assert rows["300001"]["weight_cost_equity_units"] == 28_571_429
    assert rows["300001"]["weight_industry_units"] is None
    assert rows["300001"]["industry_status"] == INDUSTRY_MISSING

    exposure = projection.exposure_row
    assert exposure is not None
    assert exposure["coverage_units"] == 66_666_667
    assert exposure["cash_ratio_units"] == 10_000_000
    assert exposure["hhi_total_units"] == 46_000_000
    assert exposure["hhi_equity_units"] == 55_555_556
    assert exposure["top1_mv_total_units"] == 60_000_000
    assert exposure["unclassified_market_value_units"] == 300_000
    assert {"field": "industry", "code": SECTOR_MEMBERSHIP_MISSING} in exposure["missing"]


def test_industry_pit_four_states_and_missing_codes() -> None:
    """pit / not_covered / missing / not_applicable + 数据集缺失码边界。"""
    resolver = _resolver(
        {
            "600000": [
                (date(2026, 1, 1), date(2026, 2, 1), "I1"),
                (date(2026, 2, 1), None, "I2"),
            ],
            "300001": [(date(2026, 3, 1), None, "I9")],
        },
        names={"I1": "行业1", "I2": "行业2", "I9": "行业9"},
    )
    assert resolver.resolve("600000", date(2026, 1, 15)).status == INDUSTRY_PIT
    assert resolver.resolve("600000", date(2026, 1, 15)).code == "I1"
    assert resolver.resolve("600000", date(2026, 2, 15)).code == "I2"
    assert resolver.resolve("300001", date(2026, 1, 15)).status == INDUSTRY_NOT_COVERED
    assert resolver.resolve("300001", date(2026, 1, 15)).missing_code == SECTOR_HISTORY_NOT_COVERED
    assert resolver.resolve("000001", date(2026, 1, 15)).status == INDUSTRY_MISSING
    assert resolver.resolve("000001", date(2026, 1, 15)).missing_code == SECTOR_SYMBOL_NOT_MAPPED
    assert resolver.resolve("510300", date(2026, 1, 15)).status == INDUSTRY_NOT_APPLICABLE

    missing_dataset = _resolver(dataset_present=False)
    match = missing_dataset.resolve("600000", date(2026, 1, 15))
    assert match.status == INDUSTRY_MISSING
    assert match.missing_code == SECTOR_DATA_MISSING


def test_blocked_day_zero_exposure_no_holding_and_null_weights() -> None:
    """blocked：exposure 0+blocked、无 holding、snapshot 权重 null（A5）。"""
    buy = _trade(
        "t_buy", code="600000", qty=100 * 10**4, price_units=10 * 10**6, amount_units=-100_000
    )
    projection = _project(
        asset_row=_asset_row(cash=0, market_value=0, cost=0, total=0),
        holdings={"600000": 100 * 10**4},
        cost_basis={"600000": 100_000},
        values={},
        trades=[buy],
        status="blocked",
        status_reason="缺行情数据",
    )
    assert projection.holding_rows == []
    exposure = projection.exposure_row
    assert exposure is not None
    assert exposure["status"] == "blocked"
    assert exposure["total_assets_units"] == 0
    assert exposure["missing"] == [{"field": "holding", "code": "HOLDING_VALUATION_BLOCKED"}]
    assert len(projection.snapshot_rows) == 1
    snapshot = projection.snapshot_rows[0]
    assert snapshot["status"] == "blocked"
    assert snapshot["quantity_after_units"] == 100 * 10**4
    assert snapshot["weight_mv_total_after_units"] is None
    assert snapshot["weight_mv_equity_after_units"] is None


def test_snapshot_row_domain_excludes_corporate_action_and_bond() -> None:
    """行域：仅 buy/sell、qty>0、非公司行动、stock/fund。"""
    trades = [
        _trade("t_bonus", code="600000", qty=10 * 10**4, category="bonus"),
        _trade("t_bond", code="113001", qty=10 * 10**4, amount_units=-10_000),
        _trade("t_fund", code="510300", qty=10 * 10**4, amount_units=-10_000),
    ]
    values = {
        "600000": PositionValue("600000", 10 * 10**4, 10 * 10**6, 10_000, "market"),
        "113001": PositionValue("113001", 10 * 10**4, None, 10_000, "cost"),
        "510300": PositionValue("510300", 10 * 10**4, 4 * 10**6, 10_000, "market"),
    }
    projection = _project(
        asset_row=_asset_row(cash=100_000, market_value=30_000, cost=30_000),
        holdings={"600000": 10 * 10**4, "113001": 10 * 10**4, "510300": 10 * 10**4},
        cost_basis={"600000": 10_000, "113001": 10_000, "510300": 10_000},
        values=values,
        trades=trades,
        equity_mv=10_000,
        equity_cost=10_000,
    )
    assert [row["security_code"] for row in projection.snapshot_rows] == ["510300"]


def test_weight_before_uses_previous_exposure_and_clear_is_zero() -> None:
    """before 取上一 exposure；清仓后 after 权重为 0。"""
    day1 = date(2026, 1, 5)
    day2 = date(2026, 1, 6)
    buy = _trade(
        "t_buy",
        trade_date=day1,
        code="600000",
        qty=100 * 10**4,
        price_units=10 * 10**6,
        amount_units=-100_000,
    )
    sell = _trade(
        "t_sell",
        trade_date=day2,
        code="600000",
        side="sell",
        qty=100 * 10**4,
        price_units=12 * 10**6,
        amount_units=120_000,
    )
    steps = _steps([buy, sell])

    first = project_day(
        user_id=_USER,
        trade_date=day1,
        rebuilt_at=_REBUILT_AT,
        status="ok",
        status_reason=None,
        asset_row=_asset_row(cash=0, market_value=100_000, cost=100_000),
        holdings={"600000": 100 * 10**4},
        cost_basis={"600000": 100_000},
        values={"600000": PositionValue("600000", 100 * 10**4, 10 * 10**6, 100_000, "market")},
        day_trades=[buy],
        steps=steps,
        ladder={"600000": [(day1, 10 * 10**6)]},
        industry=None,
        security_names={},
        sector_as_of=None,
        classification_version=None,
        data_as_of=day1,
        holdings_built_through=day2,
        asset_definition_version="2.9",
        holding_def_version="1.0|2.9",
        total_assets=100_000,
        equity_market_value=100_000,
        equity_cost=100_000,
        mapped_market_value=0,
        prev_weights=None,
        prev_exposure_status=None,
    )
    second = project_day(
        user_id=_USER,
        trade_date=day2,
        rebuilt_at=_REBUILT_AT,
        status="ok",
        status_reason=None,
        asset_row=_asset_row(cash=120_000, market_value=0, cost=0),
        holdings={"600000": 0},
        cost_basis={"600000": 0},
        values={},
        day_trades=[sell],
        steps=steps,
        ladder={"600000": [(day2, 12 * 10**6)]},
        industry=None,
        security_names={},
        sector_as_of=None,
        classification_version=None,
        data_as_of=day2,
        holdings_built_through=day2,
        asset_definition_version="2.9",
        holding_def_version="1.0|2.9",
        total_assets=120_000,
        equity_market_value=0,
        equity_cost=0,
        mapped_market_value=0,
        prev_weights=first.weights_by_code,
        prev_exposure_status=first.exposure_status,
    )
    sell_snapshot = second.snapshot_rows[0]
    assert sell_snapshot["weight_mv_total_before_units"] == 100_000_000
    assert sell_snapshot["weight_mv_total_after_units"] == 0
    assert second.holding_rows == []
    assert second.exposure_row is not None
    assert second.exposure_row["holding_count"] == 0
