"""策略评估应用层纯逻辑单测（T-CS-16c）：R08 重算接线、R11/R12 期间规则、阈值换算。"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from stock_contracts.strategy_rules import RULE_BY_TYPE
from stock_core.strategy_eval import SAMPLE_STATUS_BLOCKED, SAMPLE_STATUS_OK
from stock_review.application.strategy_eval import (
    _evaluate,
    _holding_samples,
    _Inputs,
    _month_rule,
    _reason_rule,
    _stop_samples,
)


def _inputs(**overrides: object) -> _Inputs:
    base: dict[str, object] = {
        "holdings": (),
        "exposures": (),
        "buy_contexts": (),
        "sell_contexts": (),
        "snapshots": {},
        "rounds_by_close_trade": {},
        "buy_trades": (),
        "bars": {},
        "corporate_action_symbols": frozenset(),
        "data_as_of": date(2026, 3, 31),
    }
    base.update(overrides)
    return _Inputs(**base)  # type: ignore[arg-type]


def _rule(
    rule_type: str, *, threshold: int = 3, scale: int = 0, params: dict | None = None
) -> dict:
    return {
        "rule_type": rule_type,
        "threshold_units": threshold,
        "threshold_scale": scale,
        "threshold_max_units": None,
        "threshold_max_scale": None,
        "sample_min": 3,
        "rule_params": params or {},
    }


def _sell(**overrides: object) -> SimpleNamespace:
    base = {
        "id": "ctx-sell",
        "trade_dedupe_key": "k-sell",
        "trade_id": "t-sell",
        "trade_date": date(2026, 1, 20),
        "security_code": "600519",
        "security_name": "贵州茅台",
        "holding_trading_days": 3,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_stop_samples_recompute_with_rule_params() -> None:
    rule = _rule(
        "stop_loss_execution",
        params={"stop_pct": "-8", "target_pct": "20", "horizon_bars": "60"},
    )
    data = _inputs(
        sell_contexts=(_sell(),),
        snapshots={
            "k-sell": {
                "streak_start_date": date(2026, 1, 4),
                "streak_first_buy_net_units": 10000,
            }
        },
        bars={
            "600519": [
                (date(2026, 1, 5), 10000),
                (date(2026, 1, 6), 9100),
                (date(2026, 1, 7), 9000),
            ]
        },
    )
    samples = _stop_samples(data, rule, RULE_BY_TYPE["stop_loss_execution"])
    assert len(samples) == 1
    assert samples[0].status == SAMPLE_STATUS_OK
    assert samples[0].value_units == 1


def test_stop_samples_missing_snapshot_and_blocked_corporate_action() -> None:
    rule = _rule(
        "stop_loss_execution",
        params={"stop_pct": "-8", "target_pct": "20", "horizon_bars": "60"},
    )
    missing = _stop_samples(
        _inputs(sell_contexts=(_sell(),)),
        rule,
        RULE_BY_TYPE["stop_loss_execution"],
    )
    assert missing[0].status == "missing"
    assert missing[0].missing_code == "NO_BAR"

    blocked = _stop_samples(
        _inputs(
            sell_contexts=(_sell(),),
            snapshots={
                "k-sell": {
                    "streak_start_date": date(2026, 1, 4),
                    "streak_first_buy_net_units": 10000,
                }
            },
            bars={
                "600519": [
                    (date(2026, 1, 5), 10000),
                    (date(2026, 1, 6), 9900),
                    (date(2026, 1, 7), 9800),
                ]
            },
            corporate_action_symbols=frozenset({"600519"}),
        ),
        rule,
        RULE_BY_TYPE["stop_loss_execution"],
    )
    assert blocked[0].status == SAMPLE_STATUS_BLOCKED
    assert blocked[0].missing_code == "CORPORATE_ACTION"


def test_stop_samples_skip_target_hit() -> None:
    rule = _rule(
        "stop_loss_execution",
        params={"stop_pct": "-8", "target_pct": "20", "horizon_bars": "60"},
    )
    samples = _stop_samples(
        _inputs(
            sell_contexts=(_sell(),),
            snapshots={
                "k-sell": {
                    "streak_start_date": date(2026, 1, 4),
                    "streak_first_buy_net_units": 10000,
                }
            },
            bars={
                "600519": [
                    (date(2026, 1, 5), 12100),
                    (date(2026, 1, 6), 12200),
                    (date(2026, 1, 7), 12300),
                ]
            },
        ),
        rule,
        RULE_BY_TYPE["stop_loss_execution"],
    )
    assert samples == ()


def test_month_rule_max_count_and_complete_months() -> None:
    buys = (
        SimpleNamespace(trade_date=date(2026, 1, 5)),
        SimpleNamespace(trade_date=date(2026, 2, 5)),
        SimpleNamespace(trade_date=date(2026, 2, 6)),
        SimpleNamespace(trade_date=date(2026, 3, 5)),
        SimpleNamespace(trade_date=date(2026, 3, 6)),
        SimpleNamespace(trade_date=date(2026, 3, 7)),
    )
    evaluation, samples = _month_rule(
        _inputs(buy_trades=buys),
        _rule("max_trades_per_month", threshold=2),
        RULE_BY_TYPE["max_trades_per_month"],
        period_kind="quarter",
        period_start=date(2026, 1, 1),
        period_end=date(2026, 3, 31),
    )
    assert len(samples) == 3
    assert evaluation.verdict == "violation"
    assert evaluation.measured_units == 3

    partial = _month_rule(
        _inputs(buy_trades=()),
        _rule("max_trades_per_month", threshold=2),
        RULE_BY_TYPE["max_trades_per_month"],
        period_kind="quarter",
        period_start=date(2026, 1, 15),
        period_end=date(2026, 1, 31),
    )[0]
    assert partial.verdict == "insufficient"


def test_reason_rule_paths() -> None:
    spec = RULE_BY_TYPE["buy_reason_completeness"]
    rule = _rule("buy_reason_completeness", threshold=100, scale=2)
    trades = (
        SimpleNamespace(id="t1", trade_date=date(2026, 1, 5), security_name="A", note="突破买入"),
        SimpleNamespace(id="t2", trade_date=date(2026, 1, 6), security_name="B", note=""),
    )
    evaluation, _ = _reason_rule(_inputs(buy_trades=trades), rule, spec)
    assert evaluation.verdict == "violation"
    assert evaluation.measured_units == 50_000_000

    empty, _ = _reason_rule(
        _inputs(
            buy_trades=(
                SimpleNamespace(id="t3", trade_date=date(2026, 1, 7), security_name="C", note=None),
            )
        ),
        rule,
        spec,
    )
    assert empty.verdict == "insufficient"
    assert empty.missing[0]["code"] == "BUY_REASON_MISSING"

    none, _ = _reason_rule(_inputs(), rule, spec)
    assert none.verdict == "not_applicable"


def test_holding_threshold_rescaled_to_feature_scale() -> None:
    spec = RULE_BY_TYPE["max_single_position_weight"]
    holdings = (
        SimpleNamespace(
            id="h1",
            trade_date=date(2026, 1, 5),
            security_name="贵州茅台",
            weight_mv_total_units=15_000_000,
        ),
        SimpleNamespace(
            id="h2",
            trade_date=date(2026, 1, 6),
            security_name="贵州茅台",
            weight_mv_total_units=25_000_000,
        ),
    )
    samples = _holding_samples(holdings, spec)
    evaluation = _evaluate(
        spec, _rule("max_single_position_weight", threshold=20, scale=2), samples, "month"
    )
    assert evaluation.verdict == "violation"
    assert evaluation.measured_units == 25_000_000
