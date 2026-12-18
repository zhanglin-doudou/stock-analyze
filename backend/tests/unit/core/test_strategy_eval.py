"""`stock_core.strategy_eval` 纯函数单测（T-CS-16c，覆盖率门禁 100%）。"""

from __future__ import annotations

from datetime import date

import pytest
from stock_core.strategy_eval import (
    MISSING_CORPORATE_ACTION,
    MISSING_NO_BAR,
    MISSING_NO_COST_BASIS,
    MISSING_PRICE_JUMP,
    SAMPLE_STATUS_BLOCKED,
    SAMPLE_STATUS_MISSING,
    SAMPLE_STATUS_OK,
    EvalSample,
    aggregate_summary,
    complete_months,
    compute_inputs_hash,
    compute_rules_hash,
    evaluate_rule,
    has_price_jump,
    month_keys,
    parse_percent_bps,
    recompute_stop_execution,
    rescale_units,
    violates,
)


def _sample(
    value: int | None,
    *,
    day: date | None = date(2026, 1, 5),
    status: str = SAMPLE_STATUS_OK,
    code: str | None = None,
) -> EvalSample:
    return EvalSample(
        evidence_type="holding",
        evidence_id=f"id-{value}-{day}",
        evidence_date=day,
        label="样本",
        value_units=value,
        value_scale=2,
        unit="ratio",
        status=status,
        api_path="/api/v1/holdings/daily",
        missing_code=code,
    )


def test_parse_percent_bps_roundtrip() -> None:
    assert parse_percent_bps("-8") == -800
    assert parse_percent_bps("20") == 2_000
    assert parse_percent_bps("1.55") == 155
    with pytest.raises(ValueError):
        parse_percent_bps("abc")


def test_rescale_units() -> None:
    assert rescale_units(20, from_scale=2, to_scale=8) == 20_000_000
    assert rescale_units(20_000_000, from_scale=8, to_scale=2) == 20
    assert rescale_units(3, from_scale=0, to_scale=0) == 3
    with pytest.raises(ValueError):
        rescale_units(1, from_scale=1, to_scale=0)


def test_violates_operators_and_errors() -> None:
    assert violates(operator="<=", value_units=11, threshold_units=10, threshold_max_units=None)
    assert not violates(operator="<=", value_units=10, threshold_units=10, threshold_max_units=None)
    assert violates(operator=">=", value_units=9, threshold_units=10, threshold_max_units=None)
    assert not violates(operator=">=", value_units=10, threshold_units=10, threshold_max_units=None)
    assert violates(operator="between", value_units=9, threshold_units=10, threshold_max_units=20)
    assert violates(operator="between", value_units=21, threshold_units=10, threshold_max_units=20)
    assert not violates(
        operator="between", value_units=15, threshold_units=10, threshold_max_units=20
    )
    with pytest.raises(ValueError):
        violates(operator="between", value_units=15, threshold_units=10, threshold_max_units=None)
    with pytest.raises(ValueError):
        violates(operator="!=", value_units=15, threshold_units=10, threshold_max_units=None)


def test_evaluate_not_applicable_when_no_samples() -> None:
    outcome = evaluate_rule(
        operator="<=",
        threshold_units=10,
        threshold_max_units=None,
        samples=(),
        sample_min=3,
        scope="daily",
        period_kind="month",
        measured_scale=2,
    )
    assert outcome.verdict == "not_applicable"
    assert outcome.applicable_n == 0
    assert outcome.measured_units is None


def test_evaluate_insufficient_without_coverage_alternative() -> None:
    samples = (_sample(5),)
    outcome = evaluate_rule(
        operator="<=",
        threshold_units=10,
        threshold_max_units=None,
        samples=samples,
        sample_min=3,
        scope="per_trade",
        period_kind="month",
        measured_scale=2,
    )
    assert outcome.verdict == "insufficient"
    assert outcome.sample_n == 1
    assert outcome.data_coverage == 100


def test_evaluate_daily_uses_coverage_alternative() -> None:
    # 12 个样本中 10 个有效：低于 sample_min=11 但覆盖率 83% ≥ 50%，可判定。
    samples = (
        *(_sample(1) for _ in range(10)),
        _sample(None, status=SAMPLE_STATUS_BLOCKED, code="X"),
        _sample(None, status=SAMPLE_STATUS_BLOCKED, code="X"),
    )
    outcome = evaluate_rule(
        operator="<=",
        threshold_units=10,
        threshold_max_units=None,
        samples=samples,
        sample_min=11,
        scope="daily",
        period_kind="month",
        measured_scale=2,
    )
    assert outcome.verdict == "pass"
    assert outcome.sample_n == 10
    assert outcome.data_coverage == 83
    assert outcome.missing == ({"code": "X", "count": 2},)


def test_evaluate_daily_insufficient_when_coverage_low() -> None:
    samples = (
        _sample(1),
        _sample(None, status=SAMPLE_STATUS_MISSING, code="X"),
        _sample(None, status=SAMPLE_STATUS_MISSING, code="X"),
        _sample(None, status=SAMPLE_STATUS_MISSING, code="X"),
        _sample(None, status=SAMPLE_STATUS_BLOCKED),  # 无 code → status.upper() 兜底
    )
    outcome = evaluate_rule(
        operator="<=",
        threshold_units=10,
        threshold_max_units=None,
        samples=samples,
        sample_min=2,
        scope="daily",
        period_kind="month",
        measured_scale=2,
    )
    assert outcome.verdict == "insufficient"
    assert outcome.data_coverage == 20
    assert {"code": "BLOCKED", "count": 1} in outcome.missing


def test_evaluate_sample_min_zero_forces_insufficient() -> None:
    outcome = evaluate_rule(
        operator="<=",
        threshold_units=10,
        threshold_max_units=None,
        samples=(_sample(None, status=SAMPLE_STATUS_BLOCKED, code="X"),),
        sample_min=0,
        scope="daily",
        period_kind="month",
        measured_scale=2,
    )
    assert outcome.verdict == "insufficient"
    assert outcome.sample_n == 0


def test_evaluate_violation_and_measured_worst() -> None:
    samples = (
        _sample(9, day=date(2026, 1, 5)),
        _sample(12, day=date(2026, 1, 6)),
        _sample(11, day=date(2026, 1, 7)),
    )
    outcome = evaluate_rule(
        operator="<=",
        threshold_units=10,
        threshold_max_units=None,
        samples=samples,
        sample_min=3,
        scope="daily",
        period_kind="month",
        measured_scale=2,
    )
    assert outcome.verdict == "violation"
    assert outcome.measured_units == 12
    assert outcome.evidence_summary["violation_n"] == 2
    assert outcome.evidence_summary["first_violation_date"] == "2026-01-06"
    assert outcome.evidence_summary["last_violation_date"] == "2026-01-07"


def test_evaluate_between_measured_picks_largest_deviation() -> None:
    samples = (
        _sample(8, day=date(2026, 1, 5)),  # 低于下限 5
        _sample(29, day=date(2026, 1, 6)),  # 高于上限 8
    )
    outcome = evaluate_rule(
        operator="between",
        threshold_units=10,
        threshold_max_units=20,
        samples=samples,
        sample_min=2,
        scope="per_trade",
        period_kind="quarter",
        measured_scale=2,
    )
    assert outcome.verdict == "violation"
    assert outcome.measured_units == 29


def test_evaluate_measured_min_for_ge_and_max_inside_between() -> None:
    ge = evaluate_rule(
        operator=">=",
        threshold_units=10,
        threshold_max_units=None,
        samples=(_sample(12), _sample(15)),
        sample_min=2,
        scope="per_trade",
        period_kind="custom",
        measured_scale=2,
    )
    assert ge.measured_units == 12
    inside = evaluate_rule(
        operator="between",
        threshold_units=10,
        threshold_max_units=20,
        samples=(_sample(11), _sample(19)),
        sample_min=2,
        scope="per_trade",
        period_kind="year",
        measured_scale=2,
    )
    assert inside.verdict == "pass"
    assert inside.measured_units == 19
    only_below = evaluate_rule(
        operator="between",
        threshold_units=10,
        threshold_max_units=20,
        samples=(_sample(8), _sample(15)),
        sample_min=2,
        scope="per_trade",
        period_kind="month",
        measured_scale=2,
    )
    assert only_below.measured_units == 8
    only_above = evaluate_rule(
        operator="between",
        threshold_units=10,
        threshold_max_units=20,
        samples=(_sample(15), _sample(29)),
        sample_min=2,
        scope="per_trade",
        period_kind="month",
        measured_scale=2,
    )
    assert only_above.measured_units == 29
    with pytest.raises(ValueError):
        evaluate_rule(
            operator="between",
            threshold_units=10,
            threshold_max_units=None,
            samples=(_sample(11),),
            sample_min=1,
            scope="per_trade",
            period_kind="month",
            measured_scale=2,
        )


def test_has_price_jump() -> None:
    assert has_price_jump([(date(2026, 1, 5), 100), (date(2026, 1, 6), 130)])
    assert not has_price_jump([(date(2026, 1, 5), 100), (date(2026, 1, 6), 110)])
    assert not has_price_jump([(date(2026, 1, 5), 0), (date(2026, 1, 6), 999)])


def _bars(prices: list[int], start: date = date(2026, 1, 5)) -> list[tuple[date, int]]:
    return [
        (date.fromordinal(start.toordinal() + index), price) for index, price in enumerate(prices)
    ]


def test_recompute_stop_requires_cost_and_days() -> None:
    assert (
        recompute_stop_execution(
            bars=[],
            streak_start_date=date(2026, 1, 1),
            entry_net_units=None,
            holding_trading_days=3,
            stop_pct="-8",
            target_pct="20",
            horizon_bars=10,
        ).missing_code
        == MISSING_NO_COST_BASIS
    )
    assert (
        recompute_stop_execution(
            bars=[],
            streak_start_date=date(2026, 1, 1),
            entry_net_units=100,
            holding_trading_days=0,
            stop_pct="-8",
            target_pct="20",
            horizon_bars=10,
        ).missing_code
        == MISSING_NO_BAR
    )


def test_recompute_stop_insufficient_bars_corporate_action_and_jump() -> None:
    short = recompute_stop_execution(
        bars=_bars([10000]),
        streak_start_date=date(2026, 1, 4),
        entry_net_units=10000,
        holding_trading_days=3,
        stop_pct="-8",
        target_pct="20",
        horizon_bars=10,
    )
    assert short.status == SAMPLE_STATUS_MISSING
    assert short.missing_code == MISSING_NO_BAR

    corporate = recompute_stop_execution(
        bars=_bars([10000, 9900, 9800]),
        streak_start_date=date(2026, 1, 4),
        entry_net_units=10000,
        holding_trading_days=3,
        stop_pct="-8",
        target_pct="20",
        horizon_bars=10,
        corporate_action=True,
    )
    assert corporate.status == SAMPLE_STATUS_BLOCKED
    assert corporate.missing_code == MISSING_CORPORATE_ACTION

    jump = recompute_stop_execution(
        bars=_bars([10000, 13000, 13100]),
        streak_start_date=date(2026, 1, 4),
        entry_net_units=10000,
        holding_trading_days=3,
        stop_pct="-8",
        target_pct="20",
        horizon_bars=10,
    )
    assert jump.status == SAMPLE_STATUS_BLOCKED
    assert jump.missing_code == MISSING_PRICE_JUMP


def test_recompute_stop_hit_delay() -> None:
    outcome = recompute_stop_execution(
        bars=_bars([10000, 9100, 9000]),
        streak_start_date=date(2026, 1, 4),
        entry_net_units=10000,
        holding_trading_days=3,
        stop_pct="-8",
        target_pct="20",
        horizon_bars=10,
    )
    assert outcome.status == SAMPLE_STATUS_OK
    assert outcome.first_hit == "stop"
    assert outcome.days_to_stop == 2
    assert outcome.delay_days == 1


def test_recompute_stop_both_target_pending_and_neither() -> None:
    both = recompute_stop_execution(
        bars=_bars([9500]),
        streak_start_date=date(2026, 1, 4),
        entry_net_units=10000,
        holding_trading_days=1,
        stop_pct="20",
        target_pct="-8",
        horizon_bars=1,
    )
    assert both.first_hit == "both_same_day"
    assert both.status == "not_applicable"

    target = recompute_stop_execution(
        bars=_bars([12100, 9100]),
        streak_start_date=date(2026, 1, 4),
        entry_net_units=10000,
        holding_trading_days=2,
        stop_pct="-8",
        target_pct="20",
        horizon_bars=10,
    )
    assert target.first_hit == "target"
    assert target.status == "not_applicable"

    pending = recompute_stop_execution(
        bars=_bars([10100, 10200, 10300]),
        streak_start_date=date(2026, 1, 4),
        entry_net_units=10000,
        holding_trading_days=3,
        stop_pct="-8",
        target_pct="20",
        horizon_bars=10,
    )
    assert pending.first_hit == "pending"

    neither = recompute_stop_execution(
        bars=_bars([10100, 10200, 10300]),
        streak_start_date=date(2026, 1, 4),
        entry_net_units=10000,
        holding_trading_days=3,
        stop_pct="-8",
        target_pct="20",
        horizon_bars=3,
    )
    assert neither.first_hit == "neither"


def test_month_buckets_and_complete_months() -> None:
    assert month_keys(date(2026, 12, 31)) == (2026, 12)
    assert complete_months(date(2026, 1, 1), date(2026, 3, 31), as_of=date(2026, 12, 31)) == [
        (2026, 1),
        (2026, 2),
        (2026, 3),
    ]
    assert complete_months(date(2026, 1, 15), date(2026, 3, 31), as_of=date(2026, 12, 31)) == [
        (2026, 2),
        (2026, 3),
    ]
    assert complete_months(date(2026, 1, 1), date(2026, 3, 31), as_of=date(2026, 2, 15)) == [
        (2026, 1)
    ]
    assert complete_months(date(2025, 12, 1), date(2025, 12, 31), as_of=date(2025, 12, 31)) == [
        (2025, 12)
    ]


def test_aggregate_summary_counts_and_coverage() -> None:
    results = [
        {"verdict": "pass", "sample_n": 5, "applicable_n": 10},
        {"verdict": "violation", "sample_n": 3, "applicable_n": 4},
        {"verdict": "insufficient", "sample_n": 0, "applicable_n": 2},
        {"verdict": "not_applicable", "sample_n": 0, "applicable_n": 0},
    ]
    summary = aggregate_summary(
        results, confirmed_rules=5, engine_version="e", features_version="f"
    )
    assert summary["pass"] == 1
    assert summary["violation"] == 1
    assert summary["M"] == 2
    assert summary["N"] == 1
    assert summary["rule_coverage"] == 40
    assert summary["data_coverage"] == 50
    assert summary["overall_available"] is False

    empty = aggregate_summary([], confirmed_rules=0, engine_version="e", features_version="f")
    assert empty["rule_coverage"] == 0
    assert empty["data_coverage"] == 0


def test_compute_hashes_are_stable_and_sensitive() -> None:
    rules = [
        {
            "rule_id": "b",
            "rule_type": "max_single_position_weight",
            "rule_version": 1,
            "source_version_id": "v",
            "clause_key": "c2",
            "threshold_units": 2000,
            "threshold_scale": 2,
            "threshold_max_units": None,
            "threshold_max_scale": None,
            "sample_min": 10,
            "rule_params": {},
        },
        {
            "rule_id": "a",
            "rule_type": "stop_loss_execution",
            "rule_version": 1,
            "source_version_id": "v",
            "clause_key": "c1",
            "threshold_units": 3,
            "threshold_scale": 0,
            "threshold_max_units": None,
            "threshold_max_scale": None,
            "sample_min": 3,
            "rule_params": {"stop_pct": "-8", "target_pct": "20", "horizon_bars": 60},
        },
    ]
    first = compute_rules_hash(rules, rule_catalog_version="rules@1.0")
    assert first == compute_rules_hash(list(reversed(rules)), rule_catalog_version="rules@1.0")
    assert first != compute_rules_hash(rules, rule_catalog_version="rules@1.1")

    inputs = compute_inputs_hash(
        strategy_version_hash="sha",
        rules_hash=first,
        period_start=date(2026, 1, 1),
        period_end=date(2026, 12, 31),
        engine_version="e",
        features_version="f",
        holding_definition_version="1.0|2.9",
        holdings_built_through=date(2026, 12, 31),
        data_as_of=date(2026, 12, 31),
        sector_as_of=None,
        context_definition_version="c",
        context_bars_fingerprint="fp",
        metric_definition_versions={"metric_result": "1.0"},
    )
    assert len(inputs) == 64
    changed = compute_inputs_hash(
        strategy_version_hash="sha",
        rules_hash=first,
        period_start=date(2026, 1, 1),
        period_end=date(2026, 12, 31),
        engine_version="e2",
        features_version="f",
        holding_definition_version="1.0|2.9",
        holdings_built_through=date(2026, 12, 31),
        data_as_of=date(2026, 12, 31),
        sector_as_of=None,
        context_definition_version="c",
        context_bars_fingerprint="fp",
        metric_definition_versions={"metric_result": "1.0"},
    )
    assert inputs != changed
