"""人物画像纯函数单测（T-CS-17a）：维度标签、样本门槛与内部百分位。"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from stock_contracts.strategy_persona import (
    MISSING_NO_EVAL_RUN,
    MISSING_SAMPLE_INSUFFICIENT,
    PERSONA_DIMENSIONS,
    PERSONA_ENGINE_VERSION,
    TAG_CATALOG,
    PersonaTagDef,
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
    top1: int | None = 20_000_000,
    hhi: int | None = 15_000_000,
    industry_top1: int | None = 30_000_000,
    industry_status: str = "pit",
) -> ExposureDay:
    return ExposureDay(
        position_ratio_units=position,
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
        period_kind="custom",
    )
    assert high.dimensions["position_level"]["main_tag"]["code"] == "position_high"

    mid = build_persona(
        exposures=_quarter_exposures(position=60_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="custom",
    )
    assert mid.dimensions["position_level"]["main_tag"]["code"] == "position_mid"

    low = build_persona(
        exposures=_quarter_exposures(position=20_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="custom",
    )
    assert low.dimensions["position_level"]["main_tag"]["code"] == "position_low"

    empty = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="custom",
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
        period_kind="custom",
    )
    assert high.dimensions["concentration"]["main_tag"]["code"] == "concentration_high"

    low = build_persona(
        exposures=_quarter_exposures(hhi=5_000_000, top1=10_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="custom",
    )
    assert low.dimensions["concentration"]["main_tag"]["code"] == "concentration_low"

    balanced = build_persona(
        exposures=_quarter_exposures(hhi=15_000_000, top1=10_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="custom",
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
        period_kind="custom",
    )
    assert uncovered.dimensions["industry_structure"]["main_tag"]["code"] == "industry_uncovered"

    concentrated = build_persona(
        exposures=_quarter_exposures(industry_top1=60_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="custom",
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
        period_kind="custom",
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
        period_kind="custom",
    )
    assert balanced.dimensions["industry_structure"]["main_tag"]["code"] == "industry_balanced"


def test_entry_timing_branches() -> None:
    pullback = build_persona(
        exposures=[],
        entries=[_entry(ret=-2_000_000, dist=-6_000_000) for _ in range(10)],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="custom",
    )
    assert pullback.dimensions["entry_timing"]["main_tag"]["code"] == "entry_pullback"

    near_high = build_persona(
        exposures=[],
        entries=[_entry(ret=1_000_000, streak=3, dist=-1_000_000) for _ in range(10)],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="custom",
    )
    assert near_high.dimensions["entry_timing"]["main_tag"]["code"] == "entry_near_high"

    mixed = build_persona(
        exposures=[],
        entries=[_entry(ret=1_000_000, streak=0, dist=-3_000_000) for _ in range(10)],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="custom",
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
        period_kind="custom",
    )
    assert fast.dimensions["loss_exit_style"]["main_tag"]["code"] == "loss_exit_fast"

    wait = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(ret_vs_cost=-1_000_000, days_to_stop=None) for _ in range(5)],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="custom",
    )
    assert wait.dimensions["loss_exit_style"]["main_tag"]["code"] == "loss_exit_wait"

    mixed = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(ret_vs_cost=-1_000_000, days_to_stop=4) for _ in range(5)],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="custom",
    )
    assert mixed.dimensions["loss_exit_style"]["main_tag"]["code"] == "loss_exit_mixed"

    target = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(ret_vs_cost=1_000_000, first_hit="target") for _ in range(5)],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="custom",
    )
    assert target.dimensions["profit_exit_style"]["main_tag"]["code"] == "profit_exit_target"

    early = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(ret_vs_cost=1_000_000, first_hit="neither", mfe=10_000_000) for _ in range(5)],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="custom",
    )
    assert early.dimensions["profit_exit_style"]["main_tag"]["code"] == "profit_exit_early"

    drawdown = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(ret_vs_cost=1_000_000, first_hit="neither", mfe=2_000_000) for _ in range(5)],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="custom",
    )
    assert drawdown.dimensions["profit_exit_style"]["main_tag"]["code"] == "profit_exit_drawdown"

    short = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=_rounds(10, holding=5),
        flags=[],
        rule_summary=None,
        period_kind="custom",
    )
    assert short.dimensions["holding_patience"]["main_tag"]["code"] == "patience_short"

    mid_short = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=_rounds(10, holding=20),
        flags=[],
        rule_summary=None,
        period_kind="custom",
    )
    assert mid_short.dimensions["holding_patience"]["main_tag"]["code"] == "patience_mid_short"

    mid_long = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=_rounds(10, holding=40),
        flags=[],
        rule_summary=None,
        period_kind="custom",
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
        period_kind="custom",
    )
    assert insufficient.dimensions["rule_consistency"]["status"] == "insufficient"

    consistent = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=RuleSummary(measurable=4, passed=4, rule_coverage=100, data_coverage=80),
        period_kind="custom",
    )
    assert consistent.dimensions["rule_consistency"]["main_tag"]["code"] == "rule_consistent"

    deviated = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=RuleSummary(measurable=4, passed=1, rule_coverage=100, data_coverage=80),
        period_kind="custom",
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
        period_kind="custom",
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
        period_kind="custom",
    )
    assert none.dimensions["decision_bias"]["main_tag"]["code"] == "bias_none"

    near = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(mae=-150_000_000) for _ in range(10)],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="custom",
    )
    assert near.dimensions["risk_profile"]["main_tag"]["code"] == "risk_near_limit"

    controlled = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(mae=-5_000_000) for _ in range(10)],
        rounds=_rounds(10),
        flags=[],
        rule_summary=None,
        period_kind="custom",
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
        period_kind="custom",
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
        period_kind="custom",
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
        period_kind="custom",
    )
    assert partial.status == "partial"
    assert list(partial.dimensions) == list(PERSONA_DIMENSIONS)
    assert "cash_buffer" not in partial.dimensions
    assert len(partial.dimensions) == 10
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


def test_engine_version_is_v1_2_0() -> None:
    assert PERSONA_ENGINE_VERSION == "persona_engine@1.2.0"


def test_half_period_sample_boundaries() -> None:
    """半年度门槛（设计 §8.2）：日频 40 / 买入 15 / 回合 15 / 退出 8。"""
    # 日频 39 不足 / 40 可判定（仓位/集中度/行业同门槛）
    insufficient = build_persona(
        exposures=_quarter_exposures(count=39, position=90_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="half",
    )
    assert insufficient.dimensions["position_level"]["status"] == "insufficient"
    assert insufficient.dimensions["position_level"]["sample"]["min"] == 40
    assert insufficient.dimensions["concentration"]["status"] == "insufficient"
    assert insufficient.dimensions["industry_structure"]["status"] == "insufficient"

    enough = build_persona(
        exposures=_quarter_exposures(count=40, position=90_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="half",
    )
    assert enough.dimensions["position_level"]["status"] == "ok"
    assert enough.dimensions["position_level"]["main_tag"]["code"] == "position_high"
    assert enough.dimensions["concentration"]["status"] == "ok"
    assert enough.dimensions["industry_structure"]["status"] == "ok"

    # 买入维度 14 不足 / 15 可判定
    entry_short = build_persona(
        exposures=[],
        entries=[_entry() for _ in range(14)],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="half",
    )
    assert entry_short.dimensions["entry_timing"]["status"] == "insufficient"
    assert entry_short.dimensions["entry_timing"]["sample"]["min"] == 15
    entry_ok = build_persona(
        exposures=[],
        entries=[_entry() for _ in range(15)],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="half",
    )
    assert entry_ok.dimensions["entry_timing"]["status"] == "ok"

    # 回合维度（决策倾向/持有耐心/风险特征）14 不足 / 15 可判定
    round_short = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=_rounds(14),
        flags=[],
        rule_summary=None,
        period_kind="half",
    )
    assert round_short.dimensions["decision_bias"]["status"] == "insufficient"
    assert round_short.dimensions["decision_bias"]["sample"]["min"] == 15
    assert round_short.dimensions["holding_patience"]["status"] == "insufficient"
    assert round_short.dimensions["risk_profile"]["status"] == "insufficient"
    round_ok = build_persona(
        exposures=[],
        entries=[],
        exits=[],
        rounds=_rounds(15),
        flags=[],
        rule_summary=None,
        period_kind="half",
    )
    assert round_ok.dimensions["decision_bias"]["status"] == "ok"
    assert round_ok.dimensions["holding_patience"]["status"] == "ok"

    # 风险特征阈值 15（按含 MAE 的退出样本计）
    risk_short = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(mae=-5_000_000) for _ in range(14)],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="half",
    )
    assert risk_short.dimensions["risk_profile"]["status"] == "insufficient"
    assert risk_short.dimensions["risk_profile"]["sample"]["min"] == 15
    risk_ok = build_persona(
        exposures=[],
        entries=[],
        exits=[_exit(mae=-5_000_000) for _ in range(15)],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="half",
    )
    assert risk_ok.dimensions["risk_profile"]["status"] == "ok"

    # 退出维度 7 不足 / 8 可判定（亏损/盈利退出同门槛）
    losses_7 = [_exit(ret_vs_cost=-1_000_000, days_to_stop=2) for _ in range(7)]
    profits_7 = [_exit(ret_vs_cost=1_000_000, first_hit="target") for _ in range(7)]
    exit_short = build_persona(
        exposures=[],
        entries=[],
        exits=losses_7 + profits_7,
        rounds=_rounds(15),
        flags=[],
        rule_summary=None,
        period_kind="half",
    )
    assert exit_short.dimensions["loss_exit_style"]["status"] == "insufficient"
    assert exit_short.dimensions["loss_exit_style"]["sample"]["min"] == 8
    assert exit_short.dimensions["profit_exit_style"]["status"] == "insufficient"
    exit_ok = build_persona(
        exposures=[],
        entries=[],
        exits=(
            [_exit(ret_vs_cost=-1_000_000, days_to_stop=2) for _ in range(8)]
            + [_exit(ret_vs_cost=1_000_000, first_hit="target") for _ in range(8)]
        ),
        rounds=_rounds(15),
        flags=[],
        rule_summary=None,
        period_kind="half",
    )
    assert exit_ok.dimensions["loss_exit_style"]["status"] == "ok"
    assert exit_ok.dimensions["profit_exit_style"]["status"] == "ok"


def test_year_and_custom_thresholds_regression() -> None:
    """year 60/20/20/10、custom 5/3/3/2 保持不变。"""
    year_short = build_persona(
        exposures=_quarter_exposures(count=59),
        entries=[_entry() for _ in range(19)],
        exits=[_exit() for _ in range(9)],
        rounds=_rounds(19),
        flags=[],
        rule_summary=None,
        period_kind="year",
    )
    assert year_short.dimensions["position_level"]["sample"]["min"] == 60
    assert year_short.dimensions["position_level"]["status"] == "insufficient"
    assert year_short.dimensions["entry_timing"]["sample"]["min"] == 20
    assert year_short.dimensions["entry_timing"]["status"] == "insufficient"
    assert year_short.dimensions["decision_bias"]["sample"]["min"] == 20
    assert year_short.dimensions["decision_bias"]["status"] == "insufficient"
    assert year_short.dimensions["loss_exit_style"]["sample"]["min"] == 10
    assert year_short.dimensions["loss_exit_style"]["status"] == "insufficient"

    custom_short = build_persona(
        exposures=_quarter_exposures(count=4),
        entries=[_entry() for _ in range(2)],
        exits=[_exit() for _ in range(1)],
        rounds=_rounds(2),
        flags=[],
        rule_summary=None,
        period_kind="custom",
    )
    assert custom_short.dimensions["position_level"]["sample"]["min"] == 5
    assert custom_short.dimensions["entry_timing"]["sample"]["min"] == 3
    assert custom_short.dimensions["decision_bias"]["sample"]["min"] == 3
    assert custom_short.dimensions["loss_exit_style"]["sample"]["min"] == 2
    assert custom_short.dimensions["position_level"]["status"] == "insufficient"

    custom_ok = build_persona(
        exposures=_quarter_exposures(count=5),
        entries=[_entry() for _ in range(3)],
        exits=(
            [_exit(ret_vs_cost=-1_000_000, days_to_stop=2) for _ in range(2)]
            + [_exit(ret_vs_cost=1_000_000, first_hit="target") for _ in range(2)]
            + [_exit(mae=-5_000_000) for _ in range(3)]
        ),
        rounds=_rounds(3),
        flags=[],
        rule_summary=None,
        period_kind="custom",
    )
    assert custom_ok.dimensions["position_level"]["status"] == "ok"
    assert custom_ok.dimensions["entry_timing"]["status"] == "ok"
    assert custom_ok.dimensions["decision_bias"]["status"] == "ok"
    assert custom_ok.dimensions["loss_exit_style"]["status"] == "ok"
    assert custom_ok.dimensions["profit_exit_style"]["status"] == "ok"
    assert custom_ok.dimensions["risk_profile"]["status"] == "ok"


def test_persona_tag_negativity_defaults_and_ranges() -> None:
    """负面度 0~1：默认 0.5，指定标签按目录取值并透出到画像标签。"""
    assert TAG_CATALOG["position_high"].negativity == 0.7
    assert TAG_CATALOG["rule_deviated"].negativity == 0.8
    assert TAG_CATALOG["rule_consistent"].negativity == 0.0
    assert TAG_CATALOG["profit_exit_early"].negativity == 0.6
    assert TAG_CATALOG["loss_exit_fast"].negativity == 0.4
    assert TAG_CATALOG["position_mid"].negativity == 0.5
    assert PersonaTagDef("x", "d", "l", "def").negativity == 0.5
    with pytest.raises(ValueError):
        PersonaTagDef("x", "d", "l", "def", negativity=1.1)
    with pytest.raises(ValueError):
        PersonaTagDef("x", "d", "l", "def", negativity=-0.1)

    high = build_persona(
        exposures=_quarter_exposures(position=90_000_000),
        entries=[],
        exits=[],
        rounds=[],
        flags=[],
        rule_summary=None,
        period_kind="custom",
    )
    assert high.dimensions["position_level"]["main_tag"]["negativity"] == 0.7
    assert high.tags[0]["negativity"] == 0.7
