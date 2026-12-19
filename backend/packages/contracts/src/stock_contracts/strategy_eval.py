"""认知策略评估契约（P1，T-CS-16c，设计 §7.5~§7.7 / §8）。

零依赖、零 I/O：
- 判定四态、样本门槛、总体符合度门槛、哈希输入的版本常量在这里冻结；
  纯计算函数在 `stock_core.strategy_eval`，落库/编排在 `stock_review`。
- `data_coverage` / `rule_coverage` 一律 **整数百分比（0~100）**，禁止 float。
- 期间的月/季/年分类只影响样本门槛，不改变规则目录（`rules@1.0`）。
"""

from __future__ import annotations

from datetime import date
from typing import Final

#: 评估引擎版本（写入 run.inputs_hash）。
ENGINE_VERSION: Final[str] = "strategy_engine@1.1.0"

#: 期间规则/逐笔规则的样本门槛（设计 §7.5）。
#: key = (period_kind, scope) → (系统样本下限, 是否允许用 data_coverage≥50% 替代)。
SAMPLE_THRESHOLDS: Final[dict[tuple[str, str], tuple[int, bool]]] = {
    ("month", "daily"): (10, True),
    ("month", "per_trade"): (3, False),
    ("month", "per_closed_trade"): (3, False),
    ("month", "period"): (3, False),
    ("quarter", "daily"): (20, True),
    ("quarter", "per_trade"): (10, False),
    ("quarter", "per_closed_trade"): (10, False),
    ("quarter", "period"): (10, False),
    ("year", "daily"): (60, True),
    ("year", "per_trade"): (20, False),
    ("year", "per_closed_trade"): (20, False),
    ("year", "period"): (20, False),
    ("custom", "daily"): (5, True),
    ("custom", "per_trade"): (3, False),
    ("custom", "per_closed_trade"): (3, False),
    ("custom", "period"): (3, False),
}

#: 自定义期间按日折算的下限（设计 §7.5：按日比例折算，最低值见上表）。
CUSTOM_DAILY_MIN_SAMPLE: Final[int] = 5

#: R01~R04 双条件：样本不足 **且** 覆盖率低于该值才 insufficient。
DATA_COVERAGE_MIN_PCT: Final[int] = 50

#: 总体符合度：可判定规则数 M 与 data_coverage 同时达标才展示。
OVERALL_MIN_RULES: Final[int] = 3

EVAL_STATUSES: Final[tuple[str, ...]] = (
    "queued",
    "running",
    "succeeded",
    "failed",
    "cancelled",
)
TERMINAL_EVAL_STATUSES: Final[frozenset[str]] = frozenset({"succeeded", "failed", "cancelled"})

VERDICTS: Final[tuple[str, ...]] = ("pass", "violation", "insufficient", "not_applicable")

#: 判定优先级（写死，设计 §7.6）。
VERDICT_PRIORITY: Final[tuple[str, ...]] = (
    "not_applicable",
    "insufficient",
    "violation",
    "pass",
)

#: 证据类型（DB CHECK 同口径）。
EVIDENCE_TYPES: Final[tuple[str, ...]] = (
    "holding",
    "exposure",
    "trade_context",
    "trade_position_snapshot",
    "trade",
    "round",
    "metric",
)

#: `run.summary` 固定键（设计 §8.4）。
SUMMARY_KEYS: Final[tuple[str, ...]] = (
    "rules_total",
    "pass",
    "violation",
    "insufficient",
    "not_applicable",
    "M",
    "N",
    "rule_coverage",
    "data_coverage",
    "sample_n",
    "applicable_n",
    "engine_version",
    "features_version",
)

MAX_EVIDENCE_PER_RESULT: Final[int] = 20

#: R12 全期间买入理由均为空时使用（响应字段，不是 ErrorCode）。
MISSING_BUY_REASON_EMPTY: Final[str] = "BUY_REASON_MISSING"


def classify_period(period_start: date, period_end: date) -> str:
    """月 / 季 / 年 / 自定义（只用于样本门槛，不含业务判断）。

    - 同一年同一自然月 → `month`；
    - 同一年同一自然季 → `quarter`；
    - 完整自然年（1/1~12/31）→ `year`；
    - 其它区间 → `custom`（按日折算，取系统下限）。
    """
    if period_start > period_end:
        raise ValueError("period_start 不能晚于 period_end")
    if period_start.year == period_end.year and period_start.month == period_end.month:
        return "month"
    if (
        period_start.year == period_end.year
        and (period_start.month - 1) // 3 == (period_end.month - 1) // 3
    ):
        return "quarter"
    if (
        period_start.month == 1
        and period_start.day == 1
        and period_end.month == 12
        and period_end.day == 31
        and period_start.year == period_end.year
    ):
        return "year"
    return "custom"


def sample_threshold(period_kind: str, scope: str) -> tuple[int, bool]:
    """返回 `(系统样本下限, 是否允许覆盖率替代)`；未知组合 fail-closed。"""
    try:
        return SAMPLE_THRESHOLDS[(period_kind, scope)]
    except KeyError as exc:
        raise ValueError(f"未知期间/作用域组合: {period_kind}/{scope}") from exc


__all__ = [
    "CUSTOM_DAILY_MIN_SAMPLE",
    "DATA_COVERAGE_MIN_PCT",
    "ENGINE_VERSION",
    "EVAL_STATUSES",
    "EVIDENCE_TYPES",
    "MAX_EVIDENCE_PER_RESULT",
    "MISSING_BUY_REASON_EMPTY",
    "OVERALL_MIN_RULES",
    "SAMPLE_THRESHOLDS",
    "SUMMARY_KEYS",
    "TERMINAL_EVAL_STATUSES",
    "VERDICTS",
    "VERDICT_PRIORITY",
    "classify_period",
    "sample_threshold",
]
