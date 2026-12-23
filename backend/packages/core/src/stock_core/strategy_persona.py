"""人物画像纯函数（P1，T-CS-17a，设计 v1.5 §9）。

零 I/O、零 wall-clock、零 float：
- 11 个维度全部用标度整数与整数均值/中位数计算；
- 中性标签（偏高/适中/偏低、集中/均衡/分散等），不评分、不排名、不污名化；
- 本人百分位只在历史快照 ≥6 期时内部计算（返回单独映射，API 不展示）；
- 风格/集中度只用 `exposure.hhi_equity`，`hhi_total` 仅展示（不参与标签）。

调用方（review 应用层）负责把 P0/P1 表转换成这里的数据类并落库。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from stock_contracts.strategy_persona import (
    AVERAGE_DOWN_FLAGS,
    CHASE_FLAGS,
    DAILY_SAMPLE_MIN,
    DIMENSION_LABELS,
    DISPOSITION_FLAGS,
    ENTRY_SAMPLE_MIN,
    EXIT_SAMPLE_MIN,
    MISSING_SAMPLE_INSUFFICIENT,
    PERCENTILE_MIN_SNAPSHOTS,
    RULE_CONSISTENCY_MIN_COVERAGE,
    RULE_CONSISTENCY_MIN_RULES,
    RULE_CONSISTENCY_PASS_PCT,
    TAG_CATALOG,
    TRADE_SAMPLE_MIN,
)


@dataclass(frozen=True, slots=True)
class ExposureDay:
    """单日组合暴露（`portfolio_exposure_daily` 中 `status != blocked` 的行）。"""

    position_ratio_units: int | None
    cash_ratio_units: int | None
    top1_equity_units: int | None
    top3_equity_units: int | None
    hhi_equity_units: int | None
    industry_top1_units: int | None
    industry_status: str


@dataclass(frozen=True, slots=True)
class EntryPoint:
    """买入上下文（`trade_context` buy 行）。"""

    ret_20d_pre_units: int | None
    up_streak_pre: int | None
    dist_high_20_units: int | None


@dataclass(frozen=True, slots=True)
class ExitPoint:
    """卖出上下文（`trade_context` sell 行）。"""

    ret_vs_cost_units: int | None
    first_hit: str | None
    days_to_stop: int | None
    mfe_pct_units: int | None
    mae_pct_units: int | None
    holding_trading_days: int | None


@dataclass(frozen=True, slots=True)
class ClosedRound:
    """已平仓回合（`review.round` closed 行）。"""

    holding_days: int
    return_rate_units: int


@dataclass(frozen=True, slots=True)
class RuleSummary:
    """最新一次覆盖评估的总体口径。"""

    measurable: int
    passed: int
    rule_coverage: int
    data_coverage: int


@dataclass(frozen=True, slots=True)
class PersonaResult:
    """画像组装结果；`internal_scalars` 只用于历史百分位，不写响应。"""

    status: str
    dimensions: dict[str, dict[str, Any]]
    tags: tuple[dict[str, Any], ...]
    sample: dict[str, Any]
    missing: tuple[dict[str, Any], ...]
    internal_scalars: dict[str, int] = field(default_factory=dict)


def _mean(values: Sequence[int]) -> int:
    return sum(values) // len(values)


def _median(values: Sequence[int]) -> int:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) // 2


def percentile_rank(value: int, history: Sequence[int]) -> int | None:
    """本人历史百分位（0~100 整数）；历史不足 6 期返回 None（仅内部计算）。"""
    if len(history) < PERCENTILE_MIN_SNAPSHOTS:
        return None
    below_or_equal = sum(1 for item in history if item <= value)
    return below_or_equal * 100 // len(history)


def _tag(code: str) -> dict[str, Any]:
    definition = TAG_CATALOG[code]
    return {
        "code": definition.code,
        "dimension": definition.dimension,
        "label": definition.label,
        "definition": definition.definition,
    }


def _dimension(
    key: str,
    *,
    sample_n: int,
    sample_min: int,
    codes: Sequence[str] = (),
    evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if sample_n < sample_min or not codes:
        return {
            "dimension": key,
            "label": DIMENSION_LABELS[key],
            "status": "insufficient",
            "sample": {"n": sample_n, "min": sample_min},
            "main_tag": None,
            "aux_tags": [],
            "evidence": evidence or {},
        }
    return {
        "dimension": key,
        "label": DIMENSION_LABELS[key],
        "status": "ok",
        "sample": {"n": sample_n, "min": sample_min},
        "main_tag": _tag(codes[0]),
        "aux_tags": [_tag(code) for code in codes[1:3]],
        "evidence": evidence or {},
    }


def _position_dimension(exposures: Sequence[ExposureDay], period_kind: str) -> dict[str, Any]:
    values = [row.position_ratio_units for row in exposures if row.position_ratio_units is not None]
    minimum = DAILY_SAMPLE_MIN.get(period_kind, DAILY_SAMPLE_MIN["custom"])
    if not values:
        return _dimension("position_level", sample_n=0, sample_min=minimum)
    average = _mean(values)
    if average >= 80_000_000:
        code = "position_high"
    elif average >= 40_000_000:
        code = "position_mid"
    else:
        code = "position_low"
    return _dimension(
        "position_level",
        sample_n=len(values),
        sample_min=minimum,
        codes=(code,),
        evidence={"avg_position_ratio_units": average, "scale": 8},
    )


def _concentration_dimension(exposures: Sequence[ExposureDay], period_kind: str) -> dict[str, Any]:
    hhi = [row.hhi_equity_units for row in exposures if row.hhi_equity_units is not None]
    top1 = [row.top1_equity_units for row in exposures if row.top1_equity_units is not None]
    minimum = DAILY_SAMPLE_MIN.get(period_kind, DAILY_SAMPLE_MIN["custom"])
    if not hhi:
        return _dimension("concentration", sample_n=0, sample_min=minimum)
    average_hhi = _mean(hhi)
    average_top1 = _mean(top1) if top1 else None
    if average_hhi >= 25_000_000 or (average_top1 is not None and average_top1 >= 30_000_000):
        code = "concentration_high"
    elif average_hhi <= 10_000_000 and (average_top1 is None or average_top1 <= 15_000_000):
        code = "concentration_low"
    else:
        code = "concentration_balanced"
    return _dimension(
        "concentration",
        sample_n=len(hhi),
        sample_min=minimum,
        codes=(code,),
        evidence={
            "avg_hhi_equity_units": average_hhi,
            "avg_top1_equity_units": average_top1,
            "scale": 8,
        },
    )


def _industry_dimension(exposures: Sequence[ExposureDay], period_kind: str) -> dict[str, Any]:
    minimum = DAILY_SAMPLE_MIN.get(period_kind, DAILY_SAMPLE_MIN["custom"])
    values = [
        row.industry_top1_units
        for row in exposures
        if row.industry_status == "pit" and row.industry_top1_units is not None
    ]
    if not values:
        return _dimension(
            "industry_structure",
            sample_n=len(exposures),
            sample_min=minimum,
            codes=("industry_uncovered",) if len(exposures) >= minimum else (),
            evidence={"industry_rows": 0},
        )
    average = _mean(values)
    if average >= 50_000_000:
        code = "industry_concentrated"
    elif average <= 25_000_000:
        code = "industry_diversified"
    else:
        code = "industry_balanced"
    return _dimension(
        "industry_structure",
        sample_n=len(exposures),
        sample_min=minimum,
        codes=(code,),
        evidence={"avg_industry_top1_units": average, "industry_rows": len(values), "scale": 8},
    )


def _cash_dimension(exposures: Sequence[ExposureDay], period_kind: str) -> dict[str, Any]:
    values = [row.cash_ratio_units for row in exposures if row.cash_ratio_units is not None]
    minimum = DAILY_SAMPLE_MIN.get(period_kind, DAILY_SAMPLE_MIN["custom"])
    if not values:
        return _dimension("cash_buffer", sample_n=0, sample_min=minimum)
    average = _mean(values)
    if average >= 30_000_000:
        code = "cash_high"
    elif average >= 10_000_000:
        code = "cash_mid"
    else:
        code = "cash_low"
    return _dimension(
        "cash_buffer",
        sample_n=len(values),
        sample_min=minimum,
        codes=(code,),
        evidence={"avg_cash_ratio_units": average, "scale": 8},
    )


def _entry_dimension(entries: Sequence[EntryPoint], period_kind: str) -> dict[str, Any]:
    minimum = ENTRY_SAMPLE_MIN.get(period_kind, ENTRY_SAMPLE_MIN["custom"])
    usable = [
        row
        for row in entries
        if row.ret_20d_pre_units is not None or row.dist_high_20_units is not None
    ]
    if not usable:
        return _dimension("entry_timing", sample_n=0, sample_min=minimum)
    returns = [row.ret_20d_pre_units for row in usable if row.ret_20d_pre_units is not None]
    distances = [row.dist_high_20_units for row in usable if row.dist_high_20_units is not None]
    streaks = [row.up_streak_pre for row in usable if row.up_streak_pre is not None]
    average_return = _mean(returns) if returns else None
    average_distance = _mean(distances) if distances else None
    average_streak = _mean(streaks) if streaks else 0
    if average_distance is not None and average_distance <= -5_000_000:
        code = "entry_pullback"
    elif average_distance is not None and average_distance >= -2_000_000 and average_streak >= 2:
        code = "entry_near_high"
    else:
        code = "entry_mixed"
    return _dimension(
        "entry_timing",
        sample_n=len(usable),
        sample_min=minimum,
        codes=(code,),
        evidence={
            "avg_ret_20d_pre_units": average_return,
            "avg_dist_high_20_units": average_distance,
            "avg_up_streak_pre": average_streak,
            "scale": 8,
        },
    )


def _loss_exit_dimension(exits: Sequence[ExitPoint], period_kind: str) -> dict[str, Any]:
    minimum = EXIT_SAMPLE_MIN.get(period_kind, EXIT_SAMPLE_MIN["custom"])
    losses = [
        row for row in exits if row.ret_vs_cost_units is not None and row.ret_vs_cost_units < 0
    ]
    if not losses:
        return _dimension("loss_exit_style", sample_n=0, sample_min=minimum)
    delays = [row.days_to_stop for row in losses if row.days_to_stop is not None]
    median_delay = _median(delays) if delays else None
    if median_delay is not None and median_delay <= 3:
        code = "loss_exit_fast"
    elif median_delay is None or median_delay > 5:
        code = "loss_exit_wait"
    else:
        code = "loss_exit_mixed"
    return _dimension(
        "loss_exit_style",
        sample_n=len(losses),
        sample_min=minimum,
        codes=(code,),
        evidence={"median_days_to_stop": median_delay, "loss_n": len(losses)},
    )


def _profit_exit_dimension(exits: Sequence[ExitPoint], period_kind: str) -> dict[str, Any]:
    minimum = EXIT_SAMPLE_MIN.get(period_kind, EXIT_SAMPLE_MIN["custom"])
    profits = [
        row for row in exits if row.ret_vs_cost_units is not None and row.ret_vs_cost_units > 0
    ]
    if not profits:
        return _dimension("profit_exit_style", sample_n=0, sample_min=minimum)
    target_hits = sum(1 for row in profits if row.first_hit == "target")
    early_hits = sum(
        1
        for row in profits
        if row.mfe_pct_units is not None
        and row.ret_vs_cost_units is not None
        and row.mfe_pct_units - row.ret_vs_cost_units >= 5_000_000
    )
    if target_hits * 2 >= len(profits):
        code = "profit_exit_target"
    elif early_hits * 2 >= len(profits):
        code = "profit_exit_early"
    else:
        code = "profit_exit_drawdown"
    return _dimension(
        "profit_exit_style",
        sample_n=len(profits),
        sample_min=minimum,
        codes=(code,),
        evidence={
            "target_hits": target_hits,
            "early_hits": early_hits,
            "profit_n": len(profits),
        },
    )


def _patience_dimension(rounds: Sequence[ClosedRound], period_kind: str) -> dict[str, Any]:
    minimum = TRADE_SAMPLE_MIN.get(period_kind, TRADE_SAMPLE_MIN["custom"])
    values = [row.holding_days for row in rounds]
    if not values:
        return _dimension("holding_patience", sample_n=0, sample_min=minimum)
    median_days = _median(values)
    if median_days <= 10:
        code = "patience_short"
    elif median_days <= 30:
        code = "patience_mid_short"
    else:
        code = "patience_mid_long"
    return _dimension(
        "holding_patience",
        sample_n=len(values),
        sample_min=minimum,
        codes=(code,),
        evidence={"median_holding_days": median_days},
    )


def _rule_dimension(summary: RuleSummary | None) -> dict[str, Any]:
    if (
        summary is None
        or summary.measurable < RULE_CONSISTENCY_MIN_RULES
        or summary.data_coverage < RULE_CONSISTENCY_MIN_COVERAGE
    ):
        return _dimension(
            "rule_consistency",
            sample_n=summary.measurable if summary is not None else 0,
            sample_min=RULE_CONSISTENCY_MIN_RULES,
        )
    pass_pct = summary.passed * 100 // summary.measurable
    code = "rule_consistent" if pass_pct >= RULE_CONSISTENCY_PASS_PCT else "rule_deviated"
    return _dimension(
        "rule_consistency",
        sample_n=summary.measurable,
        sample_min=RULE_CONSISTENCY_MIN_RULES,
        codes=(code,),
        evidence={
            "M": summary.measurable,
            "N": summary.passed,
            "pass_pct": pass_pct,
            "rule_coverage": summary.rule_coverage,
            "data_coverage": summary.data_coverage,
        },
    )


def _bias_dimension(
    rounds: Sequence[ClosedRound], flags: Sequence[str], period_kind: str
) -> dict[str, Any]:
    minimum = TRADE_SAMPLE_MIN.get(period_kind, TRADE_SAMPLE_MIN["custom"])
    if len(rounds) < minimum:
        return _dimension("decision_bias", sample_n=len(rounds), sample_min=minimum)
    disposition = sum(1 for code in flags if code in DISPOSITION_FLAGS)
    average_down = sum(1 for code in flags if code in AVERAGE_DOWN_FLAGS)
    chase = sum(1 for code in flags if code in CHASE_FLAGS)
    codes: list[str] = []
    if disposition >= 3:
        codes.append("bias_disposition")
    if average_down >= 3:
        codes.append("bias_average_down")
    if chase >= 3:
        codes.append("bias_chase")
    if not codes:
        codes.append("bias_none")
    return _dimension(
        "decision_bias",
        sample_n=len(rounds),
        sample_min=minimum,
        codes=tuple(codes),
        evidence={
            "disposition_hits": disposition,
            "average_down_hits": average_down,
            "chase_hits": chase,
        },
    )


def _risk_dimension(exits: Sequence[ExitPoint], period_kind: str) -> dict[str, Any]:
    minimum = TRADE_SAMPLE_MIN.get(period_kind, TRADE_SAMPLE_MIN["custom"])
    values = [row.mae_pct_units for row in exits if row.mae_pct_units is not None]
    if not values:
        return _dimension("risk_profile", sample_n=0, sample_min=minimum)
    average = _mean(values)
    code = "risk_near_limit" if average <= -10_000_000 else "risk_controlled"
    return _dimension(
        "risk_profile",
        sample_n=len(values),
        sample_min=minimum,
        codes=(code,),
        evidence={"avg_mae_pct_units": average, "scale": 8},
    )


def build_persona(
    *,
    exposures: Sequence[ExposureDay],
    entries: Sequence[EntryPoint],
    exits: Sequence[ExitPoint],
    rounds: Sequence[ClosedRound],
    flags: Sequence[str],
    rule_summary: RuleSummary | None,
    period_kind: str,
    coverage_missing: str | None = None,
) -> PersonaResult:
    """组装 11 个维度；`coverage_missing` 只说明规则维度为何缺失，不清零其它维度。"""
    builders = {
        "position_level": _position_dimension(exposures, period_kind),
        "concentration": _concentration_dimension(exposures, period_kind),
        "industry_structure": _industry_dimension(exposures, period_kind),
        "cash_buffer": _cash_dimension(exposures, period_kind),
        "entry_timing": _entry_dimension(entries, period_kind),
        "loss_exit_style": _loss_exit_dimension(exits, period_kind),
        "profit_exit_style": _profit_exit_dimension(exits, period_kind),
        "holding_patience": _patience_dimension(rounds, period_kind),
        "rule_consistency": _rule_dimension(rule_summary),
        "decision_bias": _bias_dimension(rounds, flags, period_kind),
        "risk_profile": _risk_dimension(exits, period_kind),
    }
    dimensions = builders
    ok_count = sum(1 for dim in dimensions.values() if dim["status"] == "ok")
    missing: list[dict[str, Any]] = []
    if coverage_missing is not None:
        missing.append({"code": coverage_missing})
    if ok_count == 0:
        # 所有维度都取不到样本：这期画像不成立，只保留整体原因，不逐维重复刷屏。
        if not missing:
            missing.append({"code": MISSING_SAMPLE_INSUFFICIENT})
        status = "insufficient"
    else:
        status = "ok" if ok_count == len(dimensions) else "partial"
        # 无覆盖评估只解释 rule_consistency，不再重复标一条「样本不足」。
        explained = {"rule_consistency"} if coverage_missing is not None else set()
        missing.extend(
            {"code": MISSING_SAMPLE_INSUFFICIENT, "dimension": key}
            for key, dim in dimensions.items()
            if dim["status"] != "ok" and key not in explained
        )

    tags: list[dict[str, Any]] = []
    scalars: dict[str, int] = {}
    for key, dim in dimensions.items():
        if dim["main_tag"] is not None:
            tags.append(dim["main_tag"])
        tags.extend(dim["aux_tags"])
        evidence = dim.get("evidence") or {}
        for field_name in (
            "avg_position_ratio_units",
            "avg_hhi_equity_units",
            "avg_cash_ratio_units",
            "avg_ret_20d_pre_units",
            "median_holding_days",
        ):
            raw = evidence.get(field_name)
            if isinstance(raw, int):
                scalars[key] = raw
                break

    sample: dict[str, Any] = {
        "period_kind": period_kind,
        "days": len(exposures),
        "entries": len(entries),
        "exits": len(exits),
        "rounds": len(rounds),
        "flags": len(flags),
        "rule_M": rule_summary.measurable if rule_summary is not None else 0,
        "rule_data_coverage": rule_summary.data_coverage if rule_summary is not None else 0,
    }
    return PersonaResult(
        status=status,
        dimensions=dimensions,
        tags=tuple(tags),
        sample=sample,
        missing=tuple(missing),
        internal_scalars=scalars,
    )


def compute_persona_inputs_hash(
    *,
    period_start: date,
    period_end: date,
    engine_version: str,
    features_version: str,
    run_id: str | None,
    run_inputs_hash: str | None,
    strategy_version_id: str | None,
) -> str:
    """画像输入指纹：期间 + 引擎/特征 + 覆盖 run 的身份与输入指纹。"""
    payload = {
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "engine_version": engine_version,
        "features_version": features_version,
        "run_id": run_id,
        "run_inputs_hash": run_inputs_hash,
        "strategy_version_id": strategy_version_id,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


__all__ = [
    "ClosedRound",
    "EntryPoint",
    "ExitPoint",
    "ExposureDay",
    "PersonaResult",
    "RuleSummary",
    "build_persona",
    "compute_persona_inputs_hash",
    "percentile_rank",
]
