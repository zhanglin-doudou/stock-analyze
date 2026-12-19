"""跨上下文共享契约（DTO / 枚举 / 错误码 / 常量）。

分层铁律 L5：跨上下文只经 contracts DTO 或事件。
"""

from stock_contracts.audit_actions import (
    AUDIT_ACTIONS,
    is_registered_action,
    require_registered_action,
)
from stock_contracts.constants import (
    ANNUALIZATION_BASE,
    EPS_AMT,
    EPS_CUM,
    EPS_R,
    MIN_CI_SAMPLE,
    MIN_CONCLUSION_SAMPLE,
    SCALE_AMOUNT,
    SCALE_PRICE,
    SCALE_QTY,
    SCALE_RATIO,
)
from stock_contracts.enums import (
    JobStatus,
    JobType,
    MetricStatus,
    Role,
    SampleStatus,
    ScopeType,
    Side,
    TokenScope,
)
from stock_contracts.errors import ApiError, ErrorCode, Problem, problem_catalog
from stock_contracts.strategy_rules import (
    RULE_CATALOG_VERSION,
    RULE_TYPES,
    RuleTypeSpec,
    get_rule_type,
)

__all__ = [
    "ANNUALIZATION_BASE",
    "AUDIT_ACTIONS",
    "EPS_AMT",
    "EPS_CUM",
    "EPS_R",
    "MIN_CI_SAMPLE",
    "MIN_CONCLUSION_SAMPLE",
    "RULE_CATALOG_VERSION",
    "RULE_TYPES",
    "SCALE_AMOUNT",
    "SCALE_PRICE",
    "SCALE_QTY",
    "SCALE_RATIO",
    "ApiError",
    "ErrorCode",
    "JobStatus",
    "JobType",
    "MetricStatus",
    "Problem",
    "Role",
    "RuleTypeSpec",
    "SampleStatus",
    "ScopeType",
    "Side",
    "TokenScope",
    "get_rule_type",
    "is_registered_action",
    "problem_catalog",
    "require_registered_action",
]
