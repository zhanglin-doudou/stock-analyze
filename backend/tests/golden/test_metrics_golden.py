"""L1 golden：生产引擎输出 == golden.expected（§8.1/§8.2）。

- 每个 ``golden/<metric_id>/golden*.json`` 一条参数化用例；
- value 走 ``support/tolerance.py`` 容差；n/CI/decomposition 精确比对（CI 确定性，D-07）；
- 期望值来源 = 手算表/独立 oracle，**禁止**用生产代码生成后回填。
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from stock_review.metrics.context import MetricContextData
from stock_review.metrics.engine import evaluate_metrics
from stock_review.metrics.registry import build_registry

from golden.loader import GoldenCase, load_all
from support.fx_metrics_core import (
    make_all_win_context,
    make_data_error_context,
    make_fx_context,
    make_hhi_small_context,
    make_multi_fill_context,
    make_n5_context,
    make_n10_context,
    make_n30_context,
    make_no_rounds_context,
    make_no_winner_context,
)
from support.fx_metrics_domains import (
    make_averaging_down_no_addon_context,
    make_bars_chase_context,
    make_bars_fly_context,
    make_beta_context,
    make_beta_missing_benchmark_context,
    make_beta_n59_context,
    make_beta_sxx_zero_context,
    make_bhar20_context,
    make_bhar60_context,
    make_bhar_no_event_context,
    make_bhar_pending_context,
    make_dd_blocked_context,
    make_dd_chain_60_context,
    make_dd_monotonic_context,
    make_dd_small_context,
    make_de_no_effect_context,
    make_de_one_side_context,
    make_fee_breakeven_blocked_context,
    make_fee_breakeven_context,
    make_fee_missing_columns_context,
    make_hhi_cash_only_context,
    make_hhi_main_context,
    make_multilot_context,
    make_turnover_context,
    make_turnover_empty_context,
)
from support.tolerance import assert_within_tolerance, parse_tolerance

pytestmark = pytest.mark.golden

FIXTURE_BUILDERS: dict[str, Callable[[], MetricContextData]] = {
    "fx_metrics_core": make_fx_context,
    "fx_hhi_small": make_hhi_small_context,
    "fx_n5": make_n5_context,
    "fx_n10": make_n10_context,
    "fx_data_error": make_data_error_context,
    "fx_fee_breakeven": make_fee_breakeven_context,
    "fx_fee_breakeven_blocked": make_fee_breakeven_blocked_context,
    "fx_turnover": make_turnover_context,
    "fx_multilot": make_multilot_context,
    "fx_bars_chase": make_bars_chase_context,
    "fx_bars_fly": make_bars_fly_context,
    "fx_beta": make_beta_context,
    "fx_dd_small": make_dd_small_context,
    "fx_dd_chain_60": make_dd_chain_60_context,
    "fx_hhi_main": make_hhi_main_context,
    "fx_bhar20": make_bhar20_context,
    "fx_bhar60": make_bhar60_context,
    # batch1（COVERAGE 结构性边界）
    "fx_all_win": make_all_win_context,
    "fx_no_winner": make_no_winner_context,
    "fx_avg_down_no_addon": make_averaging_down_no_addon_context,
    "fx_dd_monotonic": make_dd_monotonic_context,
    "fx_beta_missing_benchmark": make_beta_missing_benchmark_context,
    # batch2（COVERAGE 样本量/空态/单侧）
    "fx_n30": make_n30_context,
    "fx_multi_fill": make_multi_fill_context,
    "fx_de_no_effect": make_de_no_effect_context,
    "fx_de_one_side": make_de_one_side_context,
    "fx_turnover_empty": make_turnover_empty_context,
    "fx_hhi_cash_only": make_hhi_cash_only_context,
    # batch3（COVERAGE pending/blocked/空事件）
    "fx_beta_n59": make_beta_n59_context,
    "fx_dd_blocked": make_dd_blocked_context,
    "fx_bhar_no_event": make_bhar_no_event_context,
    # batch4（口径收口：n=0 键、费用缺失、Sxx=0、BHAR 待定窗口）
    "fx_no_rounds": make_no_rounds_context,
    "fx_fee_missing_columns": make_fee_missing_columns_context,
    "fx_beta_sxx_zero": make_beta_sxx_zero_context,
    "fx_bhar_pending": make_bhar_pending_context,
}

_COMPUTED_AT = datetime(2026, 9, 30, 15, 0, tzinfo=UTC)

_CASES = load_all()
_REGISTRY = build_registry()


def _case_id(case: GoldenCase) -> str:
    return f"{case.metric_id}@{case.path.parent.name}/{case.path.stem}"


@pytest.mark.parametrize("case", _CASES, ids=[_case_id(case) for case in _CASES])
def test_golden(case: GoldenCase) -> None:
    definition = _REGISTRY.require(case.metric_id)
    assert definition.definition_version == case.definition_version, (
        f"{case.metric_id}: golden version={case.definition_version} "
        f"≠ def version={definition.definition_version}（口径升级需升 definition_version）"
    )
    builder = FIXTURE_BUILDERS.get(case.fixture_id)
    assert builder is not None, f"未知 fixture: {case.fixture_id}"
    ctx = builder()
    if case.fixture_flags:
        ctx = dataclasses.replace(ctx, flags={**ctx.flags, **case.fixture_flags})
    assert ctx.period == case.period

    outcomes = evaluate_metrics(
        [definition],
        ctx,
        params_by_metric={},
        cached={},
        computed_at=_COMPUTED_AT,
    )
    assert len(outcomes) == 1
    outcome = outcomes[0]

    label = f"{case.metric_id}@{case.definition_version}"
    assert outcome.status == case.status, f"{label}: status {outcome.status!r} ≠ {case.status!r}"
    assert outcome.sample_status == case.sample_status, (
        f"{label}: sample_status {outcome.sample_status!r} ≠ {case.sample_status!r}"
    )
    assert outcome.n == case.n, f"{label}: n {outcome.n} ≠ {case.n}"
    assert outcome.unit == case.unit, f"{label}: unit {outcome.unit!r} ≠ {case.unit!r}"
    if case.n_pending is not None:
        assert outcome.n_pending == case.n_pending, (
            f"{label}: n_pending {outcome.n_pending} ≠ {case.n_pending}"
        )
    if case.assumptions is not None:
        for key, expected in case.assumptions.items():
            assert outcome.assumptions.get(key) == expected, (
                f"{label}.assumptions.{key}: {outcome.assumptions.get(key)!r} ≠ {expected!r}"
            )

    tolerance = parse_tolerance(case.tolerance, precision=definition.precision)
    assert_within_tolerance(
        outcome.value_units,
        case.value_units(definition.precision),
        tolerance=tolerance,
        path=f"{label}.value",
    )

    # CI 确定性：逐位相等（容差不适用于 CI 出口）
    assert outcome.ci_low_units == case.ci_low_units(definition.precision), (
        f"{label}.ci_low: {outcome.ci_low_units} ≠ {case.ci_low_units(definition.precision)}"
    )
    assert outcome.ci_high_units == case.ci_high_units(definition.precision), (
        f"{label}.ci_high: {outcome.ci_high_units} ≠ {case.ci_high_units(definition.precision)}"
    )

    # decomposition：键集合 + 逐键精确（防键漂移）
    actual_decomp = dict(outcome.decomposition)
    assert set(actual_decomp) == set(case.decomposition), (
        f"{label}.decomposition 键漂移: "
        f"多 {sorted(set(actual_decomp) - set(case.decomposition))} / "
        f"少 {sorted(set(case.decomposition) - set(actual_decomp))}"
    )
    for key, expected in case.decomposition.items():
        actual = actual_decomp[key]
        assert isinstance(actual, (int, str)) or actual is None, (
            f"{label}.decomposition.{key}: 非整数/文本 {actual!r}"
        )
        assert actual == expected, f"{label}.decomposition.{key}: {actual} ≠ {expected}"
