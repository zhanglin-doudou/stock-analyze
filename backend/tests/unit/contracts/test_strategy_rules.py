"""契约：认知策略规则目录 `rules@1.0`（设计 v1.5 §7.1/§7.2）。

覆盖：
- 12 类 rule_type 的固定映射（唯一 ID/type、operator/scope/unit 域、
  `between` ↔ threshold_max、仅 R08 携带 `rule_params`）；
- `get_rule_type` 对未知类型 fail-closed；
- `validate_rule_params` 的字段齐全/多余字段校验；
- **规则 feature_key 必须已在特征注册表中登记**（设计 §7.1 B-01：规则目录与
  特征注册表不得脱节；API-137 的 `rule_types[]` 因而不存在悬空引用）。
"""

from __future__ import annotations

import pytest
from stock_contracts.features import FEATURE_VERSION, FEATURES, PARAMETERIZED_BINDINGS
from stock_contracts.strategy_rules import (
    RULE_BY_ID,
    RULE_BY_TYPE,
    RULE_CATALOG_VERSION,
    RULE_PARAM_FIELDS,
    RULE_SCOPES,
    RULE_TYPES,
    STOP_LOSS_RULE_TYPE,
    get_rule_type,
    validate_rule_params,
)

_EXPECTED_IDS = tuple(f"R{index:02d}" for index in range(1, 13))


def test_rule_catalog_version_and_ids() -> None:
    assert RULE_CATALOG_VERSION == "rules@1.0"
    # 特征注册表版本与规则目录同源在 contracts（设计 §7.1/§7.2）。
    assert FEATURE_VERSION == "features@1.1"
    assert tuple(spec.rule_id for spec in RULE_TYPES) == _EXPECTED_IDS
    assert len({spec.rule_type for spec in RULE_TYPES}) == len(RULE_TYPES)
    assert set(RULE_BY_ID) == set(_EXPECTED_IDS)
    assert set(RULE_BY_TYPE) == {spec.rule_type for spec in RULE_TYPES}


def test_stop_loss_feature_is_parameterized() -> None:
    """R08 的 `exit.stop_delay_days` 必须绑定 rule_params（不得用 ambient 场景）。"""
    spec = get_rule_type(STOP_LOSS_RULE_TYPE)
    assert PARAMETERIZED_BINDINGS.get(spec.feature_key) == "rule_params"
    assert len(PARAMETERIZED_BINDINGS) == 1
    registered = {feature.feature_key: feature for feature in FEATURES}
    assert registered[spec.feature_key].parameterized_by == "rule_params"


def test_rule_operator_scope_unit_domain() -> None:
    for spec in RULE_TYPES:
        assert spec.operator in {"<=", ">=", "between"}, spec.rule_type
        assert spec.scope in RULE_SCOPES, spec.rule_type
        assert spec.unit in {"ratio", "count", "days"}, spec.rule_type
        assert spec.threshold_max_required == (spec.operator == "between"), spec.rule_type
        assert spec.requires_rule_params == (spec.rule_type == STOP_LOSS_RULE_TYPE)


def test_rule_feature_keys_registered() -> None:
    """设计 §7.1：规则只允许引用已登记特征，未知 key 一律拒绝。"""
    registered = {feature.feature_key: feature for feature in FEATURES}
    dangling = [
        f"{spec.rule_id}/{spec.rule_type} -> {spec.feature_key}"
        for spec in RULE_TYPES
        if spec.feature_key not in registered
    ]
    assert dangling == [], f"规则目录引用了未登记特征: {dangling}"

    for spec in RULE_TYPES:
        feature = registered[spec.feature_key]
        assert feature.unit.value == spec.unit, spec.rule_type
        assert feature.scale == spec.scale, spec.rule_type


def test_get_rule_type_fails_closed() -> None:
    assert get_rule_type("max_single_position_weight").rule_id == "R01"
    with pytest.raises(KeyError):
        get_rule_type("not_a_rule")


def test_validate_rule_params_contract() -> None:
    params = {"stop_pct": "-8", "target_pct": "20", "horizon_bars": 60}
    validate_rule_params(STOP_LOSS_RULE_TYPE, params)

    with pytest.raises(ValueError):
        validate_rule_params(STOP_LOSS_RULE_TYPE, None)
    with pytest.raises(ValueError):
        validate_rule_params(
            STOP_LOSS_RULE_TYPE,
            {"stop_pct": "-8", "target_pct": "20"},
        )
    with pytest.raises(ValueError):
        validate_rule_params(STOP_LOSS_RULE_TYPE, {**params, "extra": 1})

    with pytest.raises(ValueError):
        validate_rule_params("max_mae", {"stop_pct": "-8"})
    validate_rule_params("max_mae", None)
    validate_rule_params("max_mae", {})
    assert set(RULE_PARAM_FIELDS) == {"stop_pct", "target_pct", "horizon_bars"}
