"""策略规则判定纯函数（P1，T-CS-16c）。

零 I/O、零 wall-clock、零 float：
- 四态优先级 `not_applicable → insufficient → violation → pass`（设计 §7.6）；
- 样本门槛按期间类型 + 规则作用域（§7.5），blocked 只降低覆盖率；
- R08 用 `rule_params` + 日线收盘重算 `first_hit/days_to_stop`（§7.3）；
- 规则/输入哈希、N/M 与双覆盖汇总（§8.2/§7.7）。

调用方（review 应用层）负责取数与落库；本模块只接收标度整数与日期。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from typing import Any, Final

from stock_contracts.strategy_eval import (
    DATA_COVERAGE_MIN_PCT,
    OVERALL_MIN_RULES,
    sample_threshold,
)

SAMPLE_STATUS_OK: Final[str] = "ok"
SAMPLE_STATUS_BLOCKED: Final[str] = "blocked"
SAMPLE_STATUS_MISSING: Final[str] = "missing"

MISSING_NO_BAR: Final[str] = "NO_BAR"
MISSING_NO_COST_BASIS: Final[str] = "NO_COST_BASIS"
MISSING_CORPORATE_ACTION: Final[str] = "CORPORATE_ACTION"
MISSING_PRICE_JUMP: Final[str] = "PRICE_JUMP_REVIEW"


@dataclass(frozen=True, slots=True)
class EvalSample:
    """一条可判定样本（一条证据）；`value_units` 为规则标度整数。"""

    evidence_type: str
    evidence_id: str
    evidence_date: date | None
    label: str
    value_units: int | None
    value_scale: int
    unit: str
    status: str
    api_path: str
    missing_code: str | None = None
    definition_version: str = "1.0"
    data_as_of: date | None = None


@dataclass(frozen=True, slots=True)
class RuleEvaluation:
    """单条规则的判定结果（尚未落库）。"""

    verdict: str
    measured_units: int | None
    measured_scale: int | None
    sample_n: int
    applicable_n: int
    data_coverage: int
    missing: tuple[dict[str, Any], ...]
    evidence_summary: dict[str, Any]
    samples: tuple[EvalSample, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class StopRecompute:
    """R08 用用户参数重算后的止损触达结果。"""

    status: str
    first_hit: str | None = None
    days_to_stop: int | None = None
    delay_days: int | None = None
    missing_code: str | None = None


def _as_decimal(raw: object) -> Decimal:
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"无法解析数值: {raw!r}") from exc


def parse_percent_bps(raw: object) -> int:
    """百分数（如 `-8` / `20` / `1.5`）→ 基点整数（1% = 100bps）。"""
    value = _as_decimal(raw)
    return int((value * 100).to_integral_value())


def rescale_units(units: int, *, from_scale: int, to_scale: int) -> int:
    """把阈值从用户标度换算到特征标度（禁止 float；精度不足即拒绝）。"""
    if from_scale == to_scale:
        return units
    scaled = Decimal(units).scaleb(to_scale - from_scale)
    if scaled != scaled.to_integral_value():
        raise ValueError("阈值精度不足以换算到特征标度")
    return int(scaled)


def violates(
    *,
    operator: str,
    value_units: int,
    threshold_units: int,
    threshold_max_units: int | None,
) -> bool:
    if operator == "<=":
        return value_units > threshold_units
    if operator == ">=":
        return value_units < threshold_units
    if operator == "between":
        if threshold_max_units is None:
            raise ValueError("between 必须提供 threshold_max")
        return value_units < threshold_units or value_units > threshold_max_units
    raise ValueError(f"未知 operator: {operator}")


def _measured(
    *,
    operator: str,
    values: Sequence[int],
    threshold_units: int,
    threshold_max_units: int | None,
) -> int:
    """期间最差值：`<=` 取最大、`>=` 取最小、`between` 取偏离最大的一侧。"""
    if operator == "<=":
        return max(values)
    if operator == ">=":
        return min(values)
    if threshold_max_units is None:  # pragma: no cover - violates 已先行校验
        raise ValueError("between 必须提供 threshold_max")
    above = [value for value in values if value > threshold_max_units]
    below = [value for value in values if value < threshold_units]
    if above or below:
        worst_above = max(above) - threshold_max_units if above else -1
        worst_below = threshold_units - min(below) if below else -1
        return max(above) if worst_above >= worst_below else min(below)
    return max(values)


def _missing_summary(samples: Sequence[EvalSample]) -> tuple[dict[str, Any], ...]:
    counts: dict[str, int] = {}
    for sample in samples:
        if sample.status == SAMPLE_STATUS_OK:
            continue
        code = sample.missing_code or sample.status.upper()
        counts[code] = counts.get(code, 0) + 1
    return tuple({"code": code, "count": counts[code]} for code in sorted(counts))


def evaluate_rule(
    *,
    operator: str,
    threshold_units: int,
    threshold_max_units: int | None,
    samples: Sequence[EvalSample],
    sample_min: int,
    scope: str,
    period_kind: str,
    measured_scale: int,
) -> RuleEvaluation:
    """按四态优先级判定单条规则（设计 §7.5/§7.6）。"""
    applicable_n = len(samples)
    valid = [
        sample
        for sample in samples
        if sample.status == SAMPLE_STATUS_OK and sample.value_units is not None
    ]
    sample_n = len(valid)
    data_coverage = (sample_n * 100 // applicable_n) if applicable_n else 0
    missing = _missing_summary(samples)
    summary: dict[str, Any] = {
        "sample_n": sample_n,
        "applicable_n": applicable_n,
        "blocked_n": applicable_n - sample_n,
        "data_coverage": data_coverage,
    }

    if applicable_n == 0:
        return RuleEvaluation(
            verdict="not_applicable",
            measured_units=None,
            measured_scale=None,
            sample_n=0,
            applicable_n=0,
            data_coverage=0,
            missing=missing,
            evidence_summary=summary,
            samples=tuple(samples),
        )

    _, coverage_alternative = sample_threshold(period_kind, scope)
    insufficient = sample_n < sample_min
    if insufficient and coverage_alternative and data_coverage >= DATA_COVERAGE_MIN_PCT:
        insufficient = False
    if sample_n == 0:
        insufficient = True
    if insufficient:
        return RuleEvaluation(
            verdict="insufficient",
            measured_units=None,
            measured_scale=None,
            sample_n=sample_n,
            applicable_n=applicable_n,
            data_coverage=data_coverage,
            missing=missing,
            evidence_summary=summary,
            samples=tuple(samples),
        )

    values = [int(sample.value_units) for sample in valid if sample.value_units is not None]
    violations = [
        sample
        for sample in valid
        if violates(
            operator=operator,
            value_units=int(sample.value_units or 0),
            threshold_units=threshold_units,
            threshold_max_units=threshold_max_units,
        )
    ]
    measured = _measured(
        operator=operator,
        values=values,
        threshold_units=threshold_units,
        threshold_max_units=threshold_max_units,
    )
    summary["violation_n"] = len(violations)
    summary["pass_n"] = sample_n - len(violations)
    dates = [sample.evidence_date for sample in valid if sample.evidence_date is not None]
    if dates:
        summary["first_date"] = min(dates).isoformat()
        summary["last_date"] = max(dates).isoformat()
    violation_dates = sorted(
        sample.evidence_date for sample in violations if sample.evidence_date is not None
    )
    if violation_dates:
        summary["first_violation_date"] = violation_dates[0].isoformat()
        summary["last_violation_date"] = violation_dates[-1].isoformat()
    return RuleEvaluation(
        verdict="violation" if violations else "pass",
        measured_units=measured,
        measured_scale=measured_scale if measured is not None else None,
        sample_n=sample_n,
        applicable_n=applicable_n,
        data_coverage=data_coverage,
        missing=missing,
        evidence_summary=summary,
        samples=tuple(samples),
    )


def has_price_jump(bars: Sequence[tuple[date, int]]) -> bool:
    """单日振幅 >25% 视为异常，需人工复核（与 P0 上下文 fail-closed 同口径）。"""
    return any(prev > 0 and 4 * abs(curr - prev) > prev for (_, prev), (_, curr) in pairwise(bars))


def recompute_stop_execution(
    *,
    bars: Sequence[tuple[date, int]],
    streak_start_date: date,
    entry_net_units: int | None,
    holding_trading_days: int | None,
    stop_pct: object,
    target_pct: object,
    horizon_bars: int,
    corporate_action: bool = False,
) -> StopRecompute:
    """按用户 `rule_params` 重算止损触达（设计 §7.3）。

    输入固定为 `market.daily_bar.close` + `streak_start_date` + `entry_net` +
    `holding_trading_days`；公司行动/异常跳跃 fail-closed，不插值不跳过。
    窗口取 `streak_start_date` 之后的 `holding_trading_days` 根日线；不足即缺数据。
    """
    if entry_net_units is None or entry_net_units <= 0:
        return StopRecompute(status=SAMPLE_STATUS_MISSING, missing_code=MISSING_NO_COST_BASIS)
    if holding_trading_days is None or holding_trading_days <= 0:
        return StopRecompute(status=SAMPLE_STATUS_MISSING, missing_code=MISSING_NO_BAR)
    window = [bar for bar in bars if bar[0] > streak_start_date][:holding_trading_days]
    if len(window) < holding_trading_days:
        return StopRecompute(status=SAMPLE_STATUS_MISSING, missing_code=MISSING_NO_BAR)
    if corporate_action:
        return StopRecompute(status=SAMPLE_STATUS_BLOCKED, missing_code=MISSING_CORPORATE_ACTION)
    if has_price_jump(window):
        return StopRecompute(status=SAMPLE_STATUS_BLOCKED, missing_code=MISSING_PRICE_JUMP)

    stop_price = entry_net_units * (10_000 + parse_percent_bps(stop_pct)) // 10_000
    target_price = entry_net_units * (10_000 + parse_percent_bps(target_pct)) // 10_000
    stop_index: int | None = None
    target_index: int | None = None
    for index, (_, close) in enumerate(window, start=1):
        if stop_index is None and close <= stop_price:
            stop_index = index
        if target_index is None and close >= target_price:
            target_index = index

    if stop_index is not None and target_index is not None and stop_index == target_index:
        return StopRecompute(status="not_applicable", first_hit="both_same_day")
    if stop_index is not None and (target_index is None or stop_index < target_index):
        delay = max(0, holding_trading_days - stop_index)
        return StopRecompute(
            status=SAMPLE_STATUS_OK,
            first_hit="stop",
            days_to_stop=stop_index,
            delay_days=delay,
        )
    if target_index is not None:
        return StopRecompute(status="not_applicable", first_hit="target")
    if len(window) < horizon_bars:
        return StopRecompute(status="not_applicable", first_hit="pending")
    return StopRecompute(status="not_applicable", first_hit="neither")


def month_keys(day: date) -> tuple[int, int]:
    return day.year, day.month


def _month_end(year: int, month: int) -> date:
    if month == 12:
        return date(year, 12, 31)
    return date.fromordinal(date(year, month + 1, 1).toordinal() - 1)


def complete_months(period_start: date, period_end: date, *, as_of: date) -> list[tuple[int, int]]:
    """期间内 **完整** 且已结束的自然月（R11 样本口径，设计 §7.5）。"""
    cutoff = min(period_end, as_of)
    keys: list[tuple[int, int]] = []
    year, month = period_start.year, period_start.month
    while (year, month) <= (cutoff.year, cutoff.month):
        start = date(year, month, 1)
        end = _month_end(year, month)
        if start >= period_start and end <= cutoff:
            keys.append((year, month))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return keys


def aggregate_summary(
    results: Sequence[Mapping[str, Any]],
    *,
    confirmed_rules: int,
    engine_version: str,
    features_version: str,
) -> dict[str, Any]:
    """N/M + 双覆盖（设计 §7.7）；`rule_coverage/data_coverage` 为整数百分比。"""
    counts = {
        verdict: sum(1 for row in results if row["verdict"] == verdict)
        for verdict in ("pass", "violation", "insufficient", "not_applicable")
    }
    measurable = counts["pass"] + counts["violation"]
    sample_n = sum(int(row.get("sample_n") or 0) for row in results)
    applicable_n = sum(int(row.get("applicable_n") or 0) for row in results)
    data_coverage = (sample_n * 100 // applicable_n) if applicable_n else 0
    return {
        "rules_total": confirmed_rules,
        "pass": counts["pass"],
        "violation": counts["violation"],
        "insufficient": counts["insufficient"],
        "not_applicable": counts["not_applicable"],
        "M": measurable,
        "N": counts["pass"],
        "rule_coverage": (measurable * 100 // confirmed_rules) if confirmed_rules else 0,
        "data_coverage": data_coverage,
        "sample_n": sample_n,
        "applicable_n": applicable_n,
        "engine_version": engine_version,
        "features_version": features_version,
        "overall_available": measurable >= OVERALL_MIN_RULES
        and data_coverage >= DATA_COVERAGE_MIN_PCT,
    }


def _canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_rules_hash(rules: Sequence[Mapping[str, Any]], *, rule_catalog_version: str) -> str:
    """确认规则集合 + 目录版本 + `rule_params` 的规范化哈希（§8.2）。"""
    items = [
        {
            "rule_id": str(rule["rule_id"]),
            "rule_type": rule["rule_type"],
            "rule_version": int(rule["rule_version"]),
            "source_version_id": str(rule["source_version_id"]),
            "clause_key": rule["clause_key"],
            "threshold_units": int(rule["threshold_units"]),
            "threshold_scale": int(rule["threshold_scale"]),
            "threshold_max_units": rule["threshold_max_units"],
            "threshold_max_scale": rule["threshold_max_scale"],
            "sample_min": int(rule["sample_min"]),
            "rule_params": rule.get("rule_params") or {},
        }
        for rule in sorted(rules, key=lambda item: str(item["rule_id"]))
    ]
    payload = {
        "rule_catalog_version": rule_catalog_version,
        "rules": items,
    }
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def compute_inputs_hash(
    *,
    strategy_version_hash: str,
    rules_hash: str,
    period_start: date,
    period_end: date,
    engine_version: str,
    features_version: str,
    holding_definition_version: str | None,
    holdings_built_through: date | None,
    data_as_of: date | None,
    sector_as_of: date | None,
    context_definition_version: str,
    context_bars_fingerprint: str,
    metric_definition_versions: Mapping[str, str],
) -> str:
    """评估输入指纹（§8.2）：任一变化都应产生新 run。"""
    payload = {
        "strategy_version_hash": strategy_version_hash,
        "rules_hash": rules_hash,
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "engine_version": engine_version,
        "features_version": features_version,
        "holding_definition_version": holding_definition_version,
        "holdings_built_through": (
            holdings_built_through.isoformat() if holdings_built_through else None
        ),
        "data_as_of": data_as_of.isoformat() if data_as_of else None,
        "sector_as_of": sector_as_of.isoformat() if sector_as_of else None,
        "context_definition_version": context_definition_version,
        "context_bars_fingerprint": context_bars_fingerprint,
        "metric_definition_versions": dict(sorted(metric_definition_versions.items())),
    }
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


__all__ = [
    "MISSING_CORPORATE_ACTION",
    "MISSING_NO_BAR",
    "MISSING_NO_COST_BASIS",
    "MISSING_PRICE_JUMP",
    "SAMPLE_STATUS_BLOCKED",
    "SAMPLE_STATUS_MISSING",
    "SAMPLE_STATUS_OK",
    "EvalSample",
    "RuleEvaluation",
    "StopRecompute",
    "aggregate_summary",
    "complete_months",
    "compute_inputs_hash",
    "compute_rules_hash",
    "evaluate_rule",
    "has_price_jump",
    "month_keys",
    "parse_percent_bps",
    "recompute_stop_execution",
    "rescale_units",
    "violates",
]
