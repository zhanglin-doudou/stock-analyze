"""人物画像纯函数单测（T-CS-17a）：维度标签、样本门槛与内部百分位。"""

from __future__ import annotations

from datetime import date
from typing import Any

from stock_contracts.strategy_persona import (
    MISSING_NO_EVAL_RUN,
    MISSING_SAMPLE_INSUFFICIENT,
)
from stock_core.strategy_persona import (
    ClosedRound,
    EntryPoint,
    ExitPoint,
    ExposureDay,
    RuleSummary,
    build_persona,
    compute_persona_inputs_hash,
    percentile_rank,
)


def _exposure(
    *,
    position: int | None = 50_000_000,
    cash: int | None = 50_000_000,
    top1: int | None = 20_000_000,
    hhi: int | None = 15_000_000,
    industry_top1: int | None = 30_000_000,
    industry_status: str = "pit",
) -> ExposureDay:
    return ExposureDay(
        position_ratio_units=position,
        cash_ratio_units=cash,
        top1_equity_units=top1,
        top3_equity_units=None,
        hhi_equity_units=hhi,
        industry_top1_units=industry_top1,
        industry_status=industry_status,
    )


def _entry(*, ret: int | None = 0, streak: int | None = 0, dist: int | None = 0) -> EntryPoint:
    return EntryPoint(ret_20d_pre_units=ret, up_streak_pre=streak, dist_high_20_units=dist)


def _exit(
    *,
    ret_vs_cost: int | None = 0,
    first_hit: str | None = "neither",
    days_to_stop: int | None = None,
    mfe: int | None = None,
    mae: int | None = None,
) -> ExitPoint:
    return ExitPoint(
        ret_vs_cost_units=ret_vs_cost,
        first_hit=first_hit,
        days_to_stop=days_to_stop,
        mfe_pct_units=mfe,
        mae_pct_units=mae,
        holding_trading_days=10,
    )


def _rounds(count: int, holding: int = 5, ret: int = 1_000_000) -> list[ClosedRound]:
    return [ClosedRound(holding_days=holding, return_rate_units=ret) for _ in range(count)]


def _quarter_exposures(count: int = 20, **kwargs: Any) -> list[ExposureDay]:
    return [_exposure(**kwargs) for _ in range(count)]


def test_percentile_rank_requires_six_snapshots() -> None:
    assert percentile_rank(10, [1, 2, 3, 4, 5]) is None
    history = [1, 2, 3, 4, 5, 10]
    assert percentile_rank(10, history) == 100
    assert percentile_rank(0, history) == 0
    assert percentile_rank(3, history) == 50
    assert percentile_rank(1, []) is None


def test_position_labels_and_missing() -> None:
    high = build_persona(
        exposures=_quarter_exposures(position=90_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert high.dimensions["position_level"]["main_tag"]["code"] == "position_high"

    mid = build_persona(
        exposures=_quarter_exposures(position=60_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert mid.dimensions["position_level"]["main_tag"]["code"] == "position_mid"

    low = build_persona(
        exposures=_quarter_exposures(position=20_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert low.dimensions["position_level"]["main_tag"]["code"] == "position_low"

    empty = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert empty.dimensions["position_level"]["status"] == "insufficient"


def test_concentration_branches() -> None:
    high = build_persona(
        exposures=_quarter_exposures(hhi=30_000_000, top1=10_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert high.dimensions["concentration"]["main_tag"]["code"] == "concentration_high"

    low = build_persona(
        exposures=_quarter_exposures(hhi=5_000_000, top1=10_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert low.dimensions["concentration"]["main_tag"]["code"] == "concentration_low"

    balanced = build_persona(
        exposures=_quarter_exposures(hhi=15_000_000, top1=10_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert balanced.dimensions["concentration"]["main_tag"]["code"] == "concentration_balanced"


def test_industry_branches() -> None:
    uncovered = build_persona(
        exposures=_quarter_exposures(industry_status="missing"),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert uncovered.dimensions["industry_structure"]["main_tag"]["code"] == "industry_uncovered"

    concentrated = build_persona(
        exposures=_quarter_exposures(industry_top1=60_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert (
        concentrated.dimensions["industry_structure"]["main_tag"]["code"] == "industry_concentrated"
    )

    diversified = build_persona(
        exposures=_quarter_exposures(industry_top1=10_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert (
        diversified.dimensions["industry_structure"]["main_tag"]["code"] == "industry_diversified"
    )

    balanced = build_persona(
        exposures=_quarter_exposures(industry_top1=30_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert balanced.dimensions["industry_structure"]["main_tag"]["code"] == "industry_balanced"


def test_cash_branches() -> None:
    for cash, code in (
        (40_000_000, "cash_high"),
        (20_000_000, "cash_mid"),
        (5_000_000, "cash_low"),
    ):
        result = build_persona(
            exposures=_quarter_exposures(cash=cash),
            entries=[],
            exits=[],
            rounds=[],
            flags=[],
            rule_summary=None,
            period_kind="quarter",
        )
        assert result.dimensions["cash_buffer"]["main_tag"]["code"] == code


def test_entry_timing_branches() -> None:
    pullback = build_persona(
        exposures=[],
        entries=[_entry(ret=-2_000_000, dist=-6_000_000) for _ in range(10)],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert pullback.dimensions["entry_timing"]["main_tag"]["code"] == "entry_pullback"

    near_high = build_persona(
        exposures=[],
        entries=[_entry(ret=1_000_000, streak=3, dist=-1_000_000) for _ in range(10)],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert near_high.dimensions["entry_timing"]["main_tag"]["code"] == "entry_near_high"

    mixed = build_persona(
        exposures=[],
        entries=[_entry(ret=1_000_000, streak=0, dist=-3_000_000) for _ in range(10)],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert mixed.dimensions["entry_timing"]["main_tag"]["code"] == "entry_mixed"


def test_exit_and_patience_branches() -> None:
    fast = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(ret_vs_cost=-1_000_000, days_to_stop=2) for _ in range(5)],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert fast.dimensions["loss_exit_style"]["main_tag"]["code"] == "loss_exit_fast"

    wait = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(ret_vs_cost=-1_000_000, days_to_stop=None) for _ in range(5)],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert wait.dimensions["loss_exit_style"]["main_tag"]["code"] == "loss_exit_wait"

    mixed = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(ret_vs_cost=-1_000_000, days_to_stop=4) for _ in range(5)],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert mixed.dimensions["loss_exit_style"]["main_tag"]["code"] == "loss_exit_mixed"

    target = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(ret_vs_cost=1_000_000, first_hit="target") for _ in range(5)],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert target.dimensions["profit_exit_style"]["main_tag"]["code"] == "profit_exit_target"

    early = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(ret_vs_cost=1_000_000, first_hit="neither", mfe=10_000_000) for _ in range(5)],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert early.dimensions["profit_exit_style"]["main_tag"]["code"] == "profit_exit_early"

    drawdown = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(ret_vs_cost=1_000_000, first_hit="neither", mfe=2_000_000) for _ in range(5)],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert drawdown.dimensions["profit_exit_style"]["main_tag"]["code"] == "profit_exit_drawdown"

    short = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=_rounds(10, holding=5),
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert short.dimensions["holding_patience"]["main_tag"]["code"] == "patience_short"

    mid_short = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=_rounds(10, holding=20),
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert mid_short.dimensions["holding_patience"]["main_tag"]["code"] == "patience_mid_short"

    mid_long = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=_rounds(10, holding=40),
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert mid_long.dimensions["holding_patience"]["main_tag"]["code"] == "patience_mid_long"


def test_rule_consistency_branches() -> None:
    insufficient = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=RuleSummary(measurable=2, passed=2, rule_coverage=50, data_coverage=80),
        period_kind="quarter",
    )
    assert insufficient.dimensions["rule_consistency"]["status"] == "insufficient"

    consistent = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=RuleSummary(measurable=4, passed=4, rule_coverage=100, data_coverage=80),
        period_kind="quarter",
    )
    assert consistent.dimensions["rule_consistency"]["main_tag"]["code"] == "rule_consistent"

    deviated = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=RuleSummary(measurable=4, passed=1, rule_coverage=100, data_coverage=80),
        period_kind="quarter",
    )
    assert deviated.dimensions["rule_consistency"]["main_tag"]["code"] == "rule_deviated"


def test_decision_bias_and_risk_branches() -> None:
    bias = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=_rounds(10),
        flags=[
            "reduce_loss",
            "stop_loss",
            "sell_drawdown",
            "addon_average",
            "addon_dip",
            "instant_bottom",
            "chase",
            "addon_chase",
            "chase",
        ],
        rule_summary=None,
        period_kind="quarter",
    )
    codes = {bias.dimensions["decision_bias"]["main_tag"]["code"]}
    codes.update(tag["code"] for tag in bias.dimensions["decision_bias"]["aux_tags"])
    assert {"bias_disposition", "bias_average_down", "bias_chase"} <= codes

    none = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert none.dimensions["decision_bias"]["main_tag"]["code"] == "bias_none"

    near = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(mae=-150_000_000) for _ in range(10)],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert near.dimensions["risk_profile"]["main_tag"]["code"] == "risk_near_limit"

    controlled = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(mae=-5_000_000) for _ in range(10)],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="quarter",
    )
    assert controlled.dimensions["risk_profile"]["main_tag"]["code"] == "risk_controlled"


def test_coverage_missing_only_degrades_rule_dimension() -> None:
    """解耦：无评估只让 rule_consistency 缺失，其它维度照常计算，不整体清零。"""
    persona = build_persona(
        exposures=_quarter_exposures(),
        entries=[],
        exits=[],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="quarter",
        coverage_missing=MISSING_NO_EVAL_RUN,
    )
    assert persona.status == "partial"
    assert persona.dimensions["position_level"]["status"] == "ok"
    assert persona.dimensions["rule_consistency"]["status"] == "insufficient"
    assert {"code": MISSING_NO_EVAL_RUN} in persona.missing
    assert all(item.get("dimension") != "rule_consistency" for item in persona.missing)


def test_overall_status_and_missing_codes() -> None:
    insufficient = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="quarter",
        coverage_missing=MISSING_NO_EVAL_RUN,
    )
    assert insufficient.status == "insufficient"
    assert insufficient.dimensions["position_level"]["status"] == "insufficient"
    assert insufficient.missing == ({"code": MISSING_NO_EVAL_RUN},)

    partial = build_persona(
        exposures=_quarter_exposures(),
        entries=[],
        exits=[],
        rounds=_rounds(10),
        flags=[],
        rule_summary=RuleSummary(measurable=3, passed=3, rule_coverage=100, data_coverage=80),
        period_kind="quarter",
    )
    assert partial.status == "partial"
    assert any(item["code"] == MISSING_SAMPLE_INSUFFICIENT for item in partial.missing)
    assert "avg_position_ratio_units" in partial.dimensions["position_level"]["evidence"]
    assert partial.internal_scalars["position_level"] == 50_000_000


def test_compute_persona_inputs_hash_deterministic() -> None:
    first = compute_persona_inputs_hash(
        period_start=date(2026, 1, 1),
        period_end=date(2026, 3, 31),
        engine_version="persona_engine@1.1.0",
        features_version="features@1.1",
        run_id="run-1",
        run_inputs_hash="a" * 64,
        strategy_version_id="ver-1",
    )
    second = compute_persona_inputs_hash(
        period_start=date(2026, 1, 1),
        period_end=date(2026, 3, 31),
        engine_version="persona_engine@1.1.0",
        features_version="features@1.1",
        run_id="run-1",
        run_inputs_hash="a" * 64,
        strategy_version_id="ver-1",
    )
    third = compute_persona_inputs_hash(
        period_start=date(2026, 1, 1),
        period_end=date(2026, 3, 31),
        engine_version="persona_engine@1.1.0",
        features_version="features@1.1",
        run_id="run-2",
        run_inputs_hash="a" * 64,
        strategy_version_id="ver-1",
    )
    assert first == second
    assert first != third
