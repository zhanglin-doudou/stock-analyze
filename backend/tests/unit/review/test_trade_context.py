"""T-CS-09/10 纯函数单测：入场/退出特征、缺失码、权重回填与前瞻留值。"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from stock_ledger.models import Trade
from stock_review.application.trade_context import (
    CORPORATE_ACTION,
    DEFAULT_SCENARIO_HASH,
    FORWARD_PENDING,
    HOLDING_VALUATION_BLOCKED,
    NO_COST_BASIS,
    PRICE_JUMP_REVIEW,
    SECTOR_SYMBOL_NOT_MAPPED,
    ZERO_COST_BASIS,
    bars_fingerprint,
    build_context_row,
    scenario_hash,
)
from stock_review.models import TradeForwardReturn, TradePositionSnapshot

USER_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
COMPUTED_AT = datetime.fromisoformat("2026-06-30T17:00:00+08:00")


def _business_days(start: date, count: int) -> list[date]:
    days: list[date] = []
    day = start
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def _trade(*, side: str = "buy", trade_date: date, code: str = "300001") -> Trade:
    quantity = 100 * 10_000
    price = 10 * 10**6
    amount = -(quantity * price // 10**8) if side == "buy" else quantity * price // 10**8
    return Trade(
        id=f"trd_{side}",
        user_id=USER_ID,
        trade_date=trade_date,
        security_code=code,
        security_name="测试股份",
        summary="证券买入" if side == "buy" else "证券卖出",
        side=side,
        quantity_units=quantity,
        price_units=price,
        amount_units=amount,
        commission_units=500,
        stamp_tax_units=0,
        other_fee_units=0,
        category="buy" if side == "buy" else "sell",
        dedupe_key=f"dk-{side}",
        version=1,
        line_no=1,
    )


def _snapshot(
    *,
    side: str = "buy",
    trade_date: date,
    code: str = "300001",
    status: str = "ok",
    avg_cost: int | None = 9 * 10**6,
    streak_start: date | None = None,
    streak_first_net: int | None = 10 * 10**6,
) -> TradePositionSnapshot:
    qty = 100 * 10_000
    return TradePositionSnapshot(
        id=f"tps_{side}",
        user_id=USER_ID,
        trade_dedupe_key=f"dk-{side}",
        trade_id=f"trd_{side}",
        trade_version=1,
        trade_date=trade_date,
        side=side,
        security_code=code,
        quantity_before_units=qty if side == "sell" else 0,
        quantity_after_units=0 if side == "sell" else qty,
        cost_before_units=900 * 100,
        cost_after_units=0 if side == "sell" else 1000 * 100,
        avg_cost_before_units=avg_cost,
        avg_cost_after_units=None,
        weight_mv_total_before_units=10_000_000,
        weight_mv_total_after_units=12_000_000,
        weight_cost_total_before_units=9_000_000,
        weight_cost_total_after_units=11_000_000,
        weight_mv_equity_before_units=20_000_000,
        weight_mv_equity_after_units=22_000_000,
        weight_cost_equity_before_units=19_000_000,
        weight_cost_equity_after_units=21_000_000,
        industry_weight_before_units=30_000_000,
        industry_weight_after_units=31_000_000,
        industry_status_before="pit",
        industry_status_after="pit",
        streak_start_date=streak_start,
        streak_first_buy_net_units=streak_first_net,
        status=status,
        missing=[],
        holding_definition_version="1.0|2.9",
        asset_definition_version="2.9",
        holdings_built_through=trade_date,
        data_as_of=trade_date,
        sector_as_of=trade_date,
        rebuilt_at=COMPUTED_AT,
    )


def _forward(
    *, horizon: int, status: str = "ok", ret_b2: int | None = 123_000_000
) -> TradeForwardReturn:
    return TradeForwardReturn(
        id=f"fwd_{horizon}",
        user_id=USER_ID,
        trade_dedupe_key="dk-buy",
        trade_id="trd_buy",
        side="buy",
        d0=date(2026, 1, 5),
        horizon=horizon,
        status=status,
        base_shifted=False,
        data_as_of=None,
        calendar_basis="benchmark",
        benchmark_id="hs300_tr",
        definition_version="1.2",
        trade_version=1,
        ret_b2_units=ret_b2,
        max_close_units=11 * 10**6,
        bars_fingerprint="x",
        computed_at=COMPUTED_AT,
    )


def _market(
    days: list[date],
    closes: list[int],
    *,
    corporate_dates: dict[str, list[date]] | None = None,
    data_as_of: date | None = None,
) -> Any:
    bars = tuple(zip(days, closes, strict=True))
    return SimpleNamespace(
        calendar=tuple(days),
        bars_by_symbol={"300001": bars},
        data_as_of=data_as_of or days[-1],
        corporate_dates=corporate_dates or {},
    )


def test_entry_features_and_forward_horizon_independent() -> None:
    days = _business_days(date(2025, 9, 1), 120)
    trade_index = 80
    trade_date = days[trade_index]
    closes = [10 * 10**6] * 120
    closes[trade_index + 1] = 10 * 10**6
    closes[trade_index + 2] = 9 * 10**6
    closes[trade_index + 3] = 112 * 10**5
    for index in range(trade_index + 4, 120):
        closes[index] = 105 * 10**5
    market = _market(days, closes)
    trade = _trade(trade_date=trade_date)
    snapshot = _snapshot(trade_date=trade_date)
    forwards = {
        5: _forward(horizon=5, ret_b2=123_000_000),
        10: _forward(horizon=10, status="pending", ret_b2=None),
        20: _forward(horizon=20, status="divisor_missing", ret_b2=456_000_000),
    }
    row: Any = build_context_row(
        user_id=USER_ID,
        snapshot=snapshot,
        trade=trade,
        market=market,
        forwards=forwards,
        close_date=None,
        stale=False,
        computed_at=COMPUTED_AT,
    )
    assert row["ret_5d_pre_units"] == 0
    assert row["ret_20d_pre_units"] == 0
    assert row["up_streak_pre"] == 0
    assert row["dist_high_20_units"] == 0
    assert row["fee_bps_units"] == 50 * 10**8
    assert row["mfe_pct_units"] == 12_000_000
    assert row["mae_pct_units"] == -10_000_000
    assert row["mfe_day_index"] == 3
    assert row["mae_day_index"] == 2
    assert row["days_to_stop"] == 2
    assert row["days_to_target"] == 3
    assert row["first_hit"] == "stop"
    assert row["post_buy_5_units"] == 123_000_000
    assert row["post_buy_10_units"] is None
    assert row["post_buy_20_units"] == 456_000_000
    assert row["forward_status"]["10"] == "pending"
    assert row["weight_mv_total_after_units"] == 12_000_000
    assert row["industry_weight_after_units"] == 31_000_000
    assert row["status"] == "degraded"
    assert {"field": "post_buy_10", "code": FORWARD_PENDING} in row["missing"]
    assert row["id"].startswith("tcx_")


def test_sell_exit_features_use_streak_first_buy() -> None:
    start = date(2026, 1, 5)
    sell_date = date(2026, 1, 9)
    days = [start, date(2026, 1, 6), date(2026, 1, 7), date(2026, 1, 8), sell_date]
    closes = [10 * 10**6, 9 * 10**6, 11 * 10**6, 10 * 10**6, 108 * 10**5]
    market = _market(days, closes)
    trade = _trade(side="sell", trade_date=sell_date)
    snapshot = _snapshot(
        side="sell",
        trade_date=sell_date,
        avg_cost=9 * 10**6,
        streak_start=start,
        streak_first_net=10 * 10**6,
    )
    row: Any = build_context_row(
        user_id=USER_ID,
        snapshot=snapshot,
        trade=trade,
        market=market,
        forwards={5: _forward(horizon=5, ret_b2=7_000_000)},
        close_date=None,
        stale=False,
        computed_at=COMPUTED_AT,
    )
    assert row["entry_net_price_units"] == 10 * 10**6
    assert row["ret_vs_cost_units"] == 11_111_111
    assert row["holding_trading_days"] == 4
    assert row["mfe_pct_units"] == 10_000_000
    assert row["mae_pct_units"] == -10_000_000
    assert row["days_to_stop"] == 1
    assert row["days_to_target"] == 2
    assert row["first_hit"] == "stop"
    assert row["post_sell_5_units"] == 7_000_000
    assert row["feature_status"]["ret_5d_pre"] == "not_applicable"
    assert row["status"] in {"ok", "degraded"}


def test_corporate_action_nulls_shared_features() -> None:
    start = date(2026, 1, 5)
    sell_date = date(2026, 1, 8)
    days = [start, date(2026, 1, 6), date(2026, 1, 7), sell_date]
    market = _market(
        days,
        [10 * 10**6, 10 * 10**6, 10 * 10**6, 10 * 10**6],
        corporate_dates={"300001": [date(2026, 1, 7)]},
    )
    row: Any = build_context_row(
        user_id=USER_ID,
        snapshot=_snapshot(side="sell", trade_date=sell_date, streak_start=start),
        trade=_trade(side="sell", trade_date=sell_date),
        market=market,
        forwards={},
        close_date=None,
        stale=False,
        computed_at=COMPUTED_AT,
    )
    for field in (
        "mfe_pct_units",
        "mae_pct_units",
        "mfe_day_index",
        "mae_day_index",
        "days_to_stop",
        "days_to_target",
    ):
        assert row[field] is None
    assert row["first_hit"] is None
    assert {"field": "mfe_pct", "code": CORPORATE_ACTION} in row["missing"]


def test_price_jump_nulls_shared_features() -> None:
    start = date(2026, 1, 5)
    sell_date = date(2026, 1, 8)
    days = [start, date(2026, 1, 6), date(2026, 1, 7), sell_date]
    market = _market(days, [10 * 10**6, 10 * 10**6, 13 * 10**6, 13 * 10**6])
    row: Any = build_context_row(
        user_id=USER_ID,
        snapshot=_snapshot(side="sell", trade_date=sell_date, streak_start=start),
        trade=_trade(side="sell", trade_date=sell_date),
        market=market,
        forwards={},
        close_date=None,
        stale=False,
        computed_at=COMPUTED_AT,
    )
    assert row["mfe_pct_units"] is None
    assert {"field": "mfe_pct", "code": PRICE_JUMP_REVIEW} in row["missing"]


def test_zero_cost_and_no_cost_basis_are_distinct() -> None:
    start = date(2026, 1, 5)
    sell_date = date(2026, 1, 6)
    market = _market([start, sell_date], [10 * 10**6, 10 * 10**6])
    zero: Any = build_context_row(
        user_id=USER_ID,
        snapshot=_snapshot(side="sell", trade_date=sell_date, avg_cost=0, streak_start=start),
        trade=_trade(side="sell", trade_date=sell_date),
        market=market,
        forwards={},
        close_date=None,
        stale=False,
        computed_at=COMPUTED_AT,
    )
    assert zero["ret_vs_cost_units"] is None
    assert {"field": "ret_vs_cost", "code": ZERO_COST_BASIS} in zero["missing"]
    assert zero["status"] == "degraded"

    missing: Any = build_context_row(
        user_id=USER_ID,
        snapshot=_snapshot(side="sell", trade_date=sell_date, avg_cost=None, streak_start=start),
        trade=_trade(side="sell", trade_date=sell_date),
        market=market,
        forwards={},
        close_date=None,
        stale=False,
        computed_at=COMPUTED_AT,
    )
    assert {"field": "ret_vs_cost", "code": NO_COST_BASIS} in missing["missing"]
    assert missing["status"] == "insufficient"


def test_blocked_snapshot_keeps_qty_but_nulls_weights() -> None:
    trade_date = date(2026, 1, 5)
    market = _market([trade_date], [10 * 10**6])
    snapshot = _snapshot(trade_date=trade_date, status="blocked")
    snapshot.weight_mv_total_before_units = None
    snapshot.weight_mv_total_after_units = None
    snapshot.weight_cost_total_before_units = None
    snapshot.weight_cost_total_after_units = None
    snapshot.weight_mv_equity_before_units = None
    snapshot.weight_mv_equity_after_units = None
    snapshot.weight_cost_equity_before_units = None
    snapshot.weight_cost_equity_after_units = None
    snapshot.industry_weight_before_units = None
    snapshot.industry_weight_after_units = None
    row: Any = build_context_row(
        user_id=USER_ID,
        snapshot=snapshot,
        trade=_trade(trade_date=trade_date),
        market=market,
        forwards={},
        close_date=None,
        stale=False,
        computed_at=COMPUTED_AT,
    )
    assert row["status"] == "blocked"
    assert row["position_before_units"] == 0
    assert row["position_after_units"] == 100 * 10_000
    assert row["weight_mv_total_after_units"] is None
    assert {"field": "weights", "code": HOLDING_VALUATION_BLOCKED} in row["missing"]


def test_entry_bar_features_null_on_corporate_action() -> None:
    days = _business_days(date(2025, 9, 1), 90)
    trade_date = days[80]
    market = _market(
        days,
        [10 * 10**6] * 90,
        corporate_dates={"300001": [days[60]]},
    )
    row: Any = build_context_row(
        user_id=USER_ID,
        snapshot=_snapshot(trade_date=trade_date),
        trade=_trade(trade_date=trade_date),
        market=market,
        forwards={},
        close_date=None,
        stale=False,
        computed_at=COMPUTED_AT,
    )
    for field in (
        "ret_5d_pre_units",
        "ret_20d_pre_units",
        "up_streak_pre",
        "dist_high_20_units",
        "dist_high_60_units",
    ):
        assert row[field] is None
    assert {"field": "ret_5d_pre", "code": CORPORATE_ACTION} in row["missing"]


def test_industry_missing_and_scenario_hash() -> None:
    trade_date = date(2026, 1, 5)
    market = _market([trade_date], [10 * 10**6])
    snapshot = _snapshot(trade_date=trade_date)
    snapshot.industry_status_after = "missing"
    row: Any = build_context_row(
        user_id=USER_ID,
        snapshot=snapshot,
        trade=_trade(trade_date=trade_date),
        market=market,
        forwards={},
        close_date=None,
        stale=False,
        computed_at=COMPUTED_AT,
    )
    assert {"field": "industry_status_after", "code": SECTOR_SYMBOL_NOT_MAPPED} in row["missing"]
    assert scenario_hash() == DEFAULT_SCENARIO_HASH
    assert len(DEFAULT_SCENARIO_HASH) == 64
    assert bars_fingerprint(((trade_date, 10 * 10**6),)) != bars_fingerprint(
        ((trade_date, 11 * 10**6),)
    )
