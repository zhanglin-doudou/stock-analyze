"""T-CS-08：特征注册表完整性、lookahead 过滤、available_at 与 ORM 列对拍。"""

from __future__ import annotations

import pytest
from stock_contracts.features import (
    FEATURE_BY_KEY,
    FEATURE_COLUMNS,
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
from stock_review.models import TradeContext, TradePositionSnapshot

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
}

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
    assert len(FEATURES) == 44
    assert {spec.feature_key for spec in FEATURES} == EXPECTED_KEYS
    assert set(FEATURE_BY_KEY) == EXPECTED_KEYS
    assert set(FEATURE_COLUMNS) == EXPECTED_COLUMNS
    assert len(FEATURE_BY_KEY) == len(FEATURES)


def test_scales_units_and_missing_codes() -> None:
    for spec in FEATURES:
        assert spec.scale == SCALE_BY_UNIT[spec.unit]
        assert spec.missing_codes, spec.feature_key
        assert set(spec.missing_codes) <= set(MissingCode)
        assert spec.version == "1.0"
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
    )
    assert set(SNAPSHOT_FEATURE_COLUMNS) <= {
        column.name for column in TradePositionSnapshot.__table__.columns
    }


def test_validate_fails_fast_on_column_drift() -> None:
    context_columns = [column.name for column in TradeContext.__table__.columns]
    snapshot_columns = [column.name for column in TradePositionSnapshot.__table__.columns]
    with pytest.raises(ValueError, match="映射列不存在"):
        validate_feature_catalog(
            context_columns=[c for c in context_columns if c != "ret_5d_pre_units"],
            snapshot_columns=snapshot_columns,
        )
    with pytest.raises(ValueError, match="snapshot 列不存在"):
        validate_feature_catalog(
            context_columns=context_columns,
            snapshot_columns=[c for c in snapshot_columns if c != "quantity_after_units"],
        )


def test_get_feature_unknown_key_fails() -> None:
    with pytest.raises(KeyError, match="未知特征"):
        get_feature("entry.not_exists")
