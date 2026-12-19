"""认知策略规则目录（P1，`rules@1.0`，设计 §7.2）。

零依赖、零 I/O 的契约层：12 类 `rule_type → feature_key/operator/scope` 的映射
由服务端**冻结**在这里；LLM 与用户都不能改。API-137 的 `rule_types[]` 直接读取
本目录，T-CS-16b 的抽取校验与 API-162 手工规则复用同一份常量，不另建副本。

阈值/样本门槛只描述**参数域**（是否需要上下限、单位/标度、R08 是否必须带
`rule_params`），具体数值由用户确认后落到 `review.strategy_rule`。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from stock_contracts.features import FEATURE_BY_KEY

RULE_CATALOG_VERSION: Final[str] = "rules@1.0"

#: 规则评估作用域（与设计 §7.2 表一致）。
RULE_SCOPES: Final[tuple[str, ...]] = (
    "daily",
    "per_trade",
    "per_closed_trade",
    "period",
)

#: `rule_params` 只允许 R08 使用，且三字段必须齐全（设计 §6.2/§7.2）。
STOP_LOSS_RULE_TYPE: Final[str] = "stop_loss_execution"
RULE_PARAM_FIELDS: Final[tuple[str, ...]] = ("stop_pct", "target_pct", "horizon_bars")


@dataclass(frozen=True, slots=True)
class RuleTypeSpec:
    """一类用户规则的固定映射；`operator` 取 `<=` / `>=` / `between`。"""

    rule_id: str
    rule_type: str
    feature_key: str
    operator: str
    scope: str
    unit: str
    scale: int
    label: str
    threshold_max_required: bool = False
    requires_rule_params: bool = False

    def __post_init__(self) -> None:
        if self.operator not in {"<=", ">=", "between"}:
            raise ValueError(f"{self.rule_type} operator 非法: {self.operator}")
        if self.scope not in RULE_SCOPES:
            raise ValueError(f"{self.rule_type} scope 非法: {self.scope}")
        if self.unit not in {"ratio", "count", "days"}:
            raise ValueError(f"{self.rule_type} unit 非法: {self.unit}")
        if self.threshold_max_required != (self.operator == "between"):
            raise ValueError(f"{self.rule_type} between 与 threshold_max 语义不一致")
        if self.requires_rule_params != (self.rule_type == STOP_LOSS_RULE_TYPE):
            raise ValueError(f"{self.rule_type} rule_params 语义不一致")


RULE_TYPES: Final[tuple[RuleTypeSpec, ...]] = (
    RuleTypeSpec(
        "R01",
        "max_single_position_weight",
        "holding.weight_mv_total",
        "<=",
        "daily",
        "ratio",
        8,
        "单票权重上限（占总资产）",
    ),
    RuleTypeSpec(
        "R02",
        "max_industry_weight",
        "exposure.industry_top1",
        "<=",
        "daily",
        "ratio",
        8,
        "行业权重上限（占 E_map）",
    ),
    RuleTypeSpec(
        "R03",
        "min_cash_ratio",
        "exposure.cash_ratio",
        ">=",
        "daily",
        "ratio",
        8,
        "现金比例下限",
    ),
    RuleTypeSpec(
        "R04",
        "position_ratio_range",
        "exposure.position_ratio",
        "between",
        "daily",
        "ratio",
        8,
        "仓位比例区间",
        threshold_max_required=True,
    ),
    RuleTypeSpec(
        "R05",
        "max_pre_entry_return_20d",
        "entry.ret_20d_pre",
        "<=",
        "per_trade",
        "ratio",
        8,
        "买入前20日涨幅上限",
    ),
    RuleTypeSpec(
        "R06",
        "max_consecutive_up_days",
        "entry.up_streak_pre",
        "<=",
        "per_trade",
        "count",
        0,
        "买入前连涨天数上限",
    ),
    RuleTypeSpec(
        "R07",
        "max_distance_from_high_20d",
        "entry.dist_high_20",
        "<=",
        "per_trade",
        "ratio",
        8,
        "距前20日高点上限",
    ),
    RuleTypeSpec(
        "R08",
        "stop_loss_execution",
        "exit.stop_delay_days",
        "<=",
        "per_closed_trade",
        "days",
        0,
        "止损触达后延迟退出天数上限",
        requires_rule_params=True,
    ),
    RuleTypeSpec(
        "R09",
        "max_mae",
        "exit.mae_pct",
        ">=",
        "per_closed_trade",
        "ratio",
        8,
        "最大不利偏移下限（收盘口径）",
    ),
    RuleTypeSpec(
        "R10",
        "min_holding_period",
        "exit.holding_trading_days",
        ">=",
        "per_closed_trade",
        "days",
        0,
        "最短持有交易日下限",
    ),
    RuleTypeSpec(
        "R11",
        "max_trades_per_month",
        "period.month_max_buy_count",
        "<=",
        "period",
        "count",
        0,
        "自然月买入笔数上限",
    ),
    RuleTypeSpec(
        "R12",
        "buy_reason_completeness",
        "period.buy_reason_completeness",
        ">=",
        "period",
        "ratio",
        8,
        "买入理由完整度下限",
    ),
)

RULE_BY_TYPE: Final[dict[str, RuleTypeSpec]] = {spec.rule_type: spec for spec in RULE_TYPES}
RULE_BY_ID: Final[dict[str, RuleTypeSpec]] = {spec.rule_id: spec for spec in RULE_TYPES}


def get_rule_type(rule_type: str) -> RuleTypeSpec:
    """未知 `rule_type` 一律拒绝（fail-closed；extraction/manual API 复用）。"""
    try:
        return RULE_BY_TYPE[rule_type]
    except KeyError as exc:
        raise KeyError(f"未注册的规则类型: {rule_type}") from exc


def validate_rule_params(rule_type: str, rule_params: Mapping[str, object] | None) -> None:
    """`rule_params` 只允许 R08 且三字段齐全；其他规则必须为 None/空。

    值域的数值校验（stop 为负、target 为正、horizon>0）在应用层完成，本函数
    只守「谁能带、必须带哪些键」这条契约。
    """
    spec = get_rule_type(rule_type)
    if not spec.requires_rule_params:
        if rule_params:
            raise ValueError(f"{rule_type} 不允许携带 rule_params")
        return
    if rule_params is None:
        raise ValueError(f"{rule_type} 缺少 rule_params")
    missing = [field for field in RULE_PARAM_FIELDS if field not in rule_params]
    if missing:
        raise ValueError(f"{rule_type} rule_params 缺少字段: {missing}")
    extra = sorted(set(rule_params) - set(RULE_PARAM_FIELDS))
    if extra:
        raise ValueError(f"{rule_type} rule_params 含未定义字段: {extra}")


def _validate_feature_bindings() -> None:
    """12 类规则 → 特征必须先登记（BUG-16a-01；不一致在 import 期即失败）。"""
    for rule in RULE_TYPES:
        try:
            feature = FEATURE_BY_KEY[rule.feature_key]
        except KeyError as exc:
            raise ValueError(f"{rule.rule_type} 引用了未登记特征: {rule.feature_key}") from exc
        if feature.unit.value != rule.unit or feature.scale != rule.scale:
            raise ValueError(
                f"{rule.rule_type} 与特征 {rule.feature_key} 的 unit/scale 不一致"
            )


_validate_feature_bindings()


__all__ = [
    "RULE_BY_ID",
    "RULE_BY_TYPE",
    "RULE_CATALOG_VERSION",
    "RULE_PARAM_FIELDS",
    "RULE_SCOPES",
    "RULE_TYPES",
    "STOP_LOSS_RULE_TYPE",
    "RuleTypeSpec",
    "get_rule_type",
    "validate_rule_params",
]
