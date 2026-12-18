"""T-CS-08：特征注册表完整性、lookahead 过滤、available_at 与 ORM 列对拍。"""

from __future__ import annotations

import pytest
from stock_contracts.features import (
    FEATURE_BY_KEY,
    FEATURE_COLUMNS,
    FEATURE_VERSION,
    FEATURES,
    SCALE_BY_UNIT,
    SNAPSHOT_FEATURE_COLUMNS,
    FeatureAvailableAt,
    FeatureScope,
    FeatureSource,
    FeatureUnit,
    MissingCode,
    get_feature,
    list_features,
    validate_feature_catalog,
)
from stock_contracts.strategy_rules import RULE_TYPES
from stock_ledger.models import Trade
from stock_review.models import (
    HoldingDaily,
    PortfolioExposureDaily,
    TradeContext,
    TradePositionSnapshot,
)

#: P1 新增特征（features@1.1，设计 §7.1）。
P1_FEATURE_KEYS: set[str] = {
    "holding.weight_mv_total",
    "holding.weight_industry",
    "exposure.cash_ratio",
    "exposure.position_ratio",
    "exposure.industry_top1",
    "exposure.hhi_equity",
    "exposure.top1_mv_total",
    "exposure.top3_mv_total",
    "trade.reason_present",
    "period.month_max_buy_count",
    "period.buy_reason_completeness",
    "exit.stop_delay_days",
}


def _table_columns() -> dict[str, list[str]]:
    return {
        "review.holding_daily": [c.name for c in HoldingDaily.__table__.columns],
        "review.portfolio_exposure_daily": [
            c.name for c in PortfolioExposureDaily.__table__.columns
        ],
        "ledger.trade": [c.name for c in Trade.__table__.columns],
    }

EXPECTED_KEYS: set[str] = {
    "entry.ret_5d_pre",
    "entry.ret_20d_pre",
    "entry.up_streak_pre",
    "entry.dist_high_20",
    "entry.dist_high_60",
    "entry.position_before",
    "entry.position_after",
    "entry.weight_mv_total_before",
    "entry.weight_mv_total_after",
    "entry.weight_cost_total_before",
    "entry.weight_cost_total_after",
    "entry.weight_mv_equity_before",
    "entry.weight_mv_equity_after",
    "entry.weight_cost_equity_before",
    "entry.weight_cost_equity_after",
    "entry.industry_weight_before",
    "entry.industry_weight_after",
    "entry.industry_status_before",
    "entry.industry_status_after",
    "entry.fee_bps",
    "entry.post_buy_5",
    "entry.post_buy_10",
    "entry.post_buy_20",
    "entry.mfe_pct",
    "entry.mae_pct",
    "entry.mfe_day_index",
    "entry.mae_day_index",
    "entry.days_to_stop",
    "entry.days_to_target",
    "entry.first_hit",
    "entry.max_close_20",
    "exit.ret_vs_cost",
    "exit.holding_trading_days",
    "exit.mfe_pct",
    "exit.mae_pct",
    "exit.mfe_day_index",
    "exit.mae_day_index",
    "exit.days_to_stop",
    "exit.days_to_target",
    "exit.first_hit",
    "exit.post_sell_5",
    "exit.post_sell_10",
    "exit.post_sell_20",
    "exit.max_close_20",
} | P1_FEATURE_KEYS

EXPECTED_COLUMNS: set[str] = {
    "ret_5d_pre_units",
    "ret_20d_pre_units",
    "up_streak_pre",
    "dist_high_20_units",
    "dist_high_60_units",
    "position_before_units",
    "position_after_units",
    "weight_mv_total_before_units",
    "weight_mv_total_after_units",
    "weight_cost_total_before_units",
    "weight_cost_total_after_units",
    "weight_mv_equity_before_units",
    "weight_mv_equity_after_units",
    "weight_cost_equity_before_units",
    "weight_cost_equity_after_units",
    "industry_weight_before_units",
    "industry_weight_after_units",
    "industry_status_before",
    "industry_status_after",
    "fee_bps_units",
    "post_buy_5_units",
    "post_buy_10_units",
    "post_buy_20_units",
    "mfe_pct_units",
    "mae_pct_units",
    "mfe_day_index",
    "mae_day_index",
    "days_to_stop",
    "days_to_target",
    "first_hit",
    "max_close_20_units",
    "ret_vs_cost_units",
    "holding_trading_days",
    "post_sell_5_units",
    "post_sell_10_units",
    "post_sell_20_units",
}


def test_catalog_complete_and_unique() -> None:
    assert len(FEATURES) == 56
    assert {spec.feature_key for spec in FEATURES} == EXPECTED_KEYS
    assert set(FEATURE_BY_KEY) == EXPECTED_KEYS
    assert set(FEATURE_COLUMNS) == EXPECTED_COLUMNS
    assert len(FEATURE_BY_KEY) == len(FEATURES)


def test_scales_units_and_missing_codes() -> None:
    for spec in FEATURES:
        assert spec.scale == SCALE_BY_UNIT[spec.unit]
        if spec.unit is not FeatureUnit.BOOL:
            assert spec.missing_codes, spec.feature_key
        assert set(spec.missing_codes) <= set(MissingCode)
        assert spec.version in {"1.0", "1.1"}
        assert spec.deterministic is True
        if spec.source is FeatureSource.SNAPSHOT:
            assert spec.snapshot_column is not None
    assert get_feature("exit.holding_trading_days").scale == 0
    assert get_feature("exit.holding_trading_days").unit is FeatureUnit.DAYS


def test_available_at_fixed_points() -> None:
    for key in (
        "exit.mfe_pct",
        "exit.mae_pct",
        "exit.days_to_stop",
        "exit.days_to_target",
        "exit.first_hit",
    ):
        assert get_feature(key).available_at is FeatureAvailableAt.MEASURE_END
    for spec in FEATURES:
        if spec.feature_key.startswith("entry.") and spec.feature_key.endswith("_after"):
            assert spec.available_at is FeatureAvailableAt.TRADE_DATE_CLOSE
    assert (
        get_feature("entry.industry_status_after").available_at
        is FeatureAvailableAt.TRADE_DATE_CLOSE
    )
    assert get_feature("entry.post_buy_5").available_at is FeatureAvailableAt.TRADE_DATE_PLUS_5
    assert get_feature("exit.post_sell_20").available_at is FeatureAvailableAt.TRADE_DATE_PLUS_20


def test_lookahead_default_filter() -> None:
    p1 = list_features()
    assert p1
    assert all(not spec.lookahead for spec in p1)
    assert len(p1) < len(FEATURES)
    all_features = list_features(include_lookahead=True)
    assert len(all_features) == len(FEATURES)
    assert {spec.feature_key for spec in all_features if spec.lookahead} == {
        "entry.post_buy_5",
        "entry.post_buy_10",
        "entry.post_buy_20",
        "entry.mfe_pct",
        "entry.mae_pct",
        "entry.mfe_day_index",
        "entry.mae_day_index",
        "entry.days_to_stop",
        "entry.days_to_target",
        "entry.first_hit",
        "entry.max_close_20",
        "exit.mfe_pct",
        "exit.mae_pct",
        "exit.mfe_day_index",
        "exit.mae_day_index",
        "exit.days_to_stop",
        "exit.days_to_target",
        "exit.first_hit",
        "exit.post_sell_5",
        "exit.post_sell_10",
        "exit.post_sell_20",
        "exit.max_close_20",
    }
    entry_only = list_features(include_lookahead=True, scope=FeatureScope.ENTRY)
    assert all(spec.scope is FeatureScope.ENTRY for spec in entry_only)
    forward_only = list_features(include_lookahead=True, source=FeatureSource.FORWARD)
    assert all(spec.source is FeatureSource.FORWARD for spec in forward_only)


def test_catalog_matches_orm_columns() -> None:
    validate_feature_catalog(
        context_columns=(column.name for column in TradeContext.__table__.columns),
        snapshot_columns=(column.name for column in TradePositionSnapshot.__table__.columns),
        table_columns=_table_columns(),
    )
    assert set(SNAPSHOT_FEATURE_COLUMNS) <= {
        column.name for column in TradePositionSnapshot.__table__.columns
    }


def test_validate_fails_fast_on_column_drift() -> None:
    context_columns = [column.name for column in TradeContext.__table__.columns]
    snapshot_columns = [column.name for column in TradePositionSnapshot.__table__.columns]
    table_columns = _table_columns()
    with pytest.raises(ValueError, match="映射列不存在"):
        validate_feature_catalog(
            context_columns=[c for c in context_columns if c != "ret_5d_pre_units"],
            snapshot_columns=snapshot_columns,
            table_columns=table_columns,
        )
    with pytest.raises(ValueError, match="snapshot 列不存在"):
        validate_feature_catalog(
            context_columns=context_columns,
            snapshot_columns=[c for c in snapshot_columns if c != "quantity_after_units"],
            table_columns=table_columns,
        )
    holding_columns = [
        c for c in table_columns["review.holding_daily"] if c != "weight_industry_units"
    ]
    with pytest.raises(ValueError, match="映射列不存在"):
        validate_feature_catalog(
            context_columns=context_columns,
            snapshot_columns=snapshot_columns,
            table_columns={**table_columns, "review.holding_daily": holding_columns},
        )
    with pytest.raises(ValueError, match="缺少表列映射"):
        validate_feature_catalog(
            context_columns=context_columns,
            snapshot_columns=snapshot_columns,
            table_columns=None,
        )


def test_get_feature_unknown_key_fails() -> None:
    with pytest.raises(KeyError, match="未知特征"):
        get_feature("entry.not_exists")


# ── 认知策略 P1：features@1.1 扩展与规则目录一致性 ──────────
def test_p1_scopes_sources_and_bool_unit() -> None:
    assert {scope.value for scope in FeatureScope} == {
        "entry",
        "exit",
        "holding",
        "exposure",
        "period",
        "trade",
    }
    assert {source.value for source in FeatureSource} >= {
        "holding",
        "exposure",
        "derived",
        "ledger",
    }
    assert SCALE_BY_UNIT[FeatureUnit.BOOL] == 0
    assert FEATURE_VERSION == "features@1.1"


def test_p1_features_are_registered_with_right_table() -> None:
    for key in P1_FEATURE_KEYS:
        spec = get_feature(key)
        assert spec.version == "1.1", key
        if spec.column is None:
            assert spec.table is None, key
            assert spec.formula.strip(), key
        else:
            assert spec.table is not None, key
    assert get_feature("trade.reason_present").unit is FeatureUnit.BOOL
    assert get_feature("exit.stop_delay_days").parameterized_by == "rule_params"
    assert get_feature("exit.stop_delay_days").source is FeatureSource.DERIVED
    assert get_feature("period.month_max_buy_count").available_at is FeatureAvailableAt.MEASURE_END


def test_rule_catalog_feature_keys_are_all_registered() -> None:
    """BUG-16a-01 回归：12 类 rule_types 的 feature_key 必须全量在注册表内。"""
    assert len(RULE_TYPES) == 12
    for rule in RULE_TYPES:
        spec = get_feature(rule.feature_key)
        assert spec.unit.value == rule.unit, rule.rule_type
        assert spec.scale == rule.scale, rule.rule_type
    assert {rule.feature_key for rule in RULE_TYPES} <= set(FEATURE_BY_KEY)
