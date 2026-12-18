"""认知策略特征注册表（P0，设计 §4.3/附录 B，API-137 数据源）。

本模块是**零依赖、零 I/O** 的契约层：
- `FEATURES` 是唯一的特征目录；键、单位/标度、lookahead、available_at、列映射、
  来源公式与缺失码都在这里冻结。
- `list_features()` 默认只返回 `lookahead=false` 的 P1 可消费特征；需要未来数据的
  规则必须显式 `include_lookahead=True`。
- `validate_feature_catalog()` 供应用层启动/测试时与真实 ORM 列对拍；列名不一致
  立即 `ValueError`，禁止注册表与 `trade_context`/`trade_position_snapshot` 漂移。

缺失码是**响应字段**而不是 `ErrorCode`；`MissingCode` 只用于注册表与校验。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Final


class FeatureScope(StrEnum):
    ENTRY = "entry"
    EXIT = "exit"


class FeatureUnit(StrEnum):
    RATIO = "ratio"
    COUNT = "count"
    DAYS = "days"
    PRICE = "price"
    QTY = "qty"
    TEXT = "text"


class FeatureSource(StrEnum):
    BARS = "bars"
    SNAPSHOT = "snapshot"
    TRADES = "trades"
    FORWARD = "forward"
    CALENDAR = "calendar"


class FeatureAvailableAt(StrEnum):
    TRADE_DATE = "trade_date"
    TRADE_DATE_CLOSE = "trade_date_close"
    MEASURE_END = "measure_end"
    TRADE_DATE_PLUS_5 = "trade_date+5"
    TRADE_DATE_PLUS_10 = "trade_date+10"
    TRADE_DATE_PLUS_20 = "trade_date+20"


class MissingCode(StrEnum):
    HOLDINGS_NOT_BUILT = "HOLDINGS_NOT_BUILT"
    HOLDINGS_STALE = "HOLDINGS_STALE"
    HOLDING_VALUATION_BLOCKED = "HOLDING_VALUATION_BLOCKED"
    SECTOR_MEMBERSHIP_MISSING = "SECTOR_MEMBERSHIP_MISSING"
    SECTOR_SYMBOL_NOT_MAPPED = "SECTOR_SYMBOL_NOT_MAPPED"
    SECTOR_HISTORY_NOT_COVERED = "SECTOR_HISTORY_NOT_COVERED"
    SECTOR_DATA_MISSING = "SECTOR_DATA_MISSING"
    SECTOR_ASSET_MISMATCH = "SECTOR_ASSET_MISMATCH"
    STALE_QUOTE = "STALE_QUOTE"
    INSUFFICIENT_HISTORY = "INSUFFICIENT_HISTORY"
    NO_CALENDAR = "NO_CALENDAR"
    NO_BAR = "NO_BAR"
    CORPORATE_ACTION = "CORPORATE_ACTION"
    PRICE_JUMP_REVIEW = "PRICE_JUMP_REVIEW"
    FORWARD_PENDING = "FORWARD_PENDING"
    NO_COST_BASIS = "NO_COST_BASIS"
    ZERO_COST_BASIS = "ZERO_COST_BASIS"


SCALE_BY_UNIT: Final[dict[FeatureUnit, int]] = {
    FeatureUnit.RATIO: 8,
    FeatureUnit.COUNT: 0,
    FeatureUnit.DAYS: 0,
    FeatureUnit.PRICE: 6,
    FeatureUnit.QTY: 4,
    FeatureUnit.TEXT: 0,
}


@dataclass(frozen=True, slots=True)
class FeatureSpec:
    """单个特征契约；`column` 必须与 `review.trade_context` 列一一对应。"""

    feature_key: str
    label: str
    scope: FeatureScope
    unit: FeatureUnit
    scale: int
    source: FeatureSource
    available_at: FeatureAvailableAt
    column: str
    formula: str
    missing_codes: tuple[MissingCode, ...]
    lookahead: bool = False
    snapshot_column: str | None = None
    version: str = "1.0"
    deterministic: bool = True

    def __post_init__(self) -> None:
        if not self.feature_key.startswith(f"{self.scope.value}."):
            raise ValueError(f"feature_key 前缀与 scope 不一致: {self.feature_key}")
        if self.scale != SCALE_BY_UNIT[self.unit]:
            raise ValueError(f"{self.feature_key} scale 与 unit 不一致")
        if not self.missing_codes:
            raise ValueError(f"{self.feature_key} 缺少缺失码")
        if self.source is FeatureSource.SNAPSHOT and self.snapshot_column is None:
            raise ValueError(f"{self.feature_key} snapshot 来源缺少 snapshot_column")
        if self.lookahead and self.available_at not in {
            FeatureAvailableAt.MEASURE_END,
            FeatureAvailableAt.TRADE_DATE_PLUS_5,
            FeatureAvailableAt.TRADE_DATE_PLUS_10,
            FeatureAvailableAt.TRADE_DATE_PLUS_20,
        }:
            raise ValueError(f"{self.feature_key} lookahead=true 的 available_at 非法")
        if not self.lookahead and self.available_at in {
            FeatureAvailableAt.TRADE_DATE_PLUS_5,
            FeatureAvailableAt.TRADE_DATE_PLUS_10,
            FeatureAvailableAt.TRADE_DATE_PLUS_20,
        }:
            raise ValueError(f"{self.feature_key} 未来时点必须声明 lookahead=true")

    @property
    def key(self) -> str:
        """兼容 API 输出的短字段名。"""
        return self.feature_key


_SNAPSHOT_MISSING: tuple[MissingCode, ...] = (
    MissingCode.HOLDINGS_NOT_BUILT,
    MissingCode.HOLDINGS_STALE,
    MissingCode.HOLDING_VALUATION_BLOCKED,
)
_INDUSTRY_MISSING: tuple[MissingCode, ...] = (
    MissingCode.SECTOR_SYMBOL_NOT_MAPPED,
    MissingCode.SECTOR_HISTORY_NOT_COVERED,
    MissingCode.SECTOR_DATA_MISSING,
    MissingCode.HOLDINGS_STALE,
    MissingCode.HOLDING_VALUATION_BLOCKED,
)
_BAR_MISSING: tuple[MissingCode, ...] = (
    MissingCode.NO_BAR,
    MissingCode.INSUFFICIENT_HISTORY,
    MissingCode.CORPORATE_ACTION,
    MissingCode.PRICE_JUMP_REVIEW,
)
_STREAK_MISSING: tuple[MissingCode, ...] = (
    MissingCode.NO_BAR,
    MissingCode.CORPORATE_ACTION,
    MissingCode.PRICE_JUMP_REVIEW,
)
_FORWARD_MISSING: tuple[MissingCode, ...] = (
    MissingCode.FORWARD_PENDING,
    MissingCode.CORPORATE_ACTION,
    MissingCode.NO_CALENDAR,
    MissingCode.NO_BAR,
    MissingCode.STALE_QUOTE,
)
_SHARED_MISSING: tuple[MissingCode, ...] = (
    MissingCode.CORPORATE_ACTION,
    MissingCode.PRICE_JUMP_REVIEW,
    MissingCode.NO_BAR,
    MissingCode.NO_COST_BASIS,
    MissingCode.FORWARD_PENDING,
)


def _spec(
    feature_key: str,
    label: str,
    scope: FeatureScope,
    unit: FeatureUnit,
    source: FeatureSource,
    available_at: FeatureAvailableAt,
    column: str,
    formula: str,
    missing_codes: tuple[MissingCode, ...],
    *,
    lookahead: bool = False,
    snapshot_column: str | None = None,
) -> FeatureSpec:
    return FeatureSpec(
        feature_key=feature_key,
        label=label,
        scope=scope,
        unit=unit,
        scale=SCALE_BY_UNIT[unit],
        source=source,
        available_at=available_at,
        column=column,
        formula=formula,
        missing_codes=missing_codes,
        lookahead=lookahead,
        snapshot_column=snapshot_column,
    )


_ENTRY = FeatureScope.ENTRY
_EXIT = FeatureScope.EXIT
_RATIO = FeatureUnit.RATIO
_COUNT = FeatureUnit.COUNT
_DAYS = FeatureUnit.DAYS
_PRICE = FeatureUnit.PRICE
_QTY = FeatureUnit.QTY
_TEXT = FeatureUnit.TEXT
_BARS = FeatureSource.BARS
_SNAPSHOT = FeatureSource.SNAPSHOT
_TRADES = FeatureSource.TRADES
_FORWARD = FeatureSource.FORWARD
_CALENDAR = FeatureSource.CALENDAR
_TRADE_DATE = FeatureAvailableAt.TRADE_DATE
_TRADE_CLOSE = FeatureAvailableAt.TRADE_DATE_CLOSE
_MEASURE_END = FeatureAvailableAt.MEASURE_END
_PLUS_5 = FeatureAvailableAt.TRADE_DATE_PLUS_5
_PLUS_10 = FeatureAvailableAt.TRADE_DATE_PLUS_10
_PLUS_20 = FeatureAvailableAt.TRADE_DATE_PLUS_20

FEATURES: tuple[FeatureSpec, ...] = (
    _spec(
        "entry.ret_5d_pre",
        "买入前5日涨幅",
        _ENTRY,
        _RATIO,
        _BARS,
        _TRADE_DATE,
        "ret_5d_pre_units",
        "close(T-1)/close(T-6)-1",
        _BAR_MISSING,
    ),
    _spec(
        "entry.ret_20d_pre",
        "买入前20日涨幅",
        _ENTRY,
        _RATIO,
        _BARS,
        _TRADE_DATE,
        "ret_20d_pre_units",
        "close(T-1)/close(T-21)-1",
        _BAR_MISSING,
    ),
    _spec(
        "entry.up_streak_pre",
        "买入前连涨天数",
        _ENTRY,
        _COUNT,
        _BARS,
        _TRADE_DATE,
        "up_streak_pre",
        "T-1 往前连续 daily_return>0 的 bar 数（上限20）",
        _STREAK_MISSING,
    ),
    _spec(
        "entry.dist_high_20",
        "距前20日高点",
        _ENTRY,
        _RATIO,
        _BARS,
        _TRADE_DATE,
        "dist_high_20_units",
        "entry_net/max(close[T-20..T-1])-1",
        _BAR_MISSING,
    ),
    _spec(
        "entry.dist_high_60",
        "距前60日高点",
        _ENTRY,
        _RATIO,
        _BARS,
        _TRADE_DATE,
        "dist_high_60_units",
        "entry_net/max(close[T-60..T-1])-1",
        _BAR_MISSING,
    ),
    _spec(
        "entry.position_before",
        "买入前持仓",
        _ENTRY,
        _QTY,
        _SNAPSHOT,
        _TRADE_DATE,
        "position_before_units",
        "snapshot.quantity_before_units",
        _SNAPSHOT_MISSING,
        snapshot_column="quantity_before_units",
    ),
    _spec(
        "entry.position_after",
        "买入后持仓",
        _ENTRY,
        _QTY,
        _SNAPSHOT,
        _TRADE_CLOSE,
        "position_after_units",
        "snapshot.quantity_after_units",
        _SNAPSHOT_MISSING,
        snapshot_column="quantity_after_units",
    ),
    _spec(
        "entry.weight_mv_total_before",
        "买入前市值权重/总资产",
        _ENTRY,
        _RATIO,
        _SNAPSHOT,
        _TRADE_DATE,
        "weight_mv_total_before_units",
        "snapshot.weight_mv_total_before_units",
        _SNAPSHOT_MISSING,
        snapshot_column="weight_mv_total_before_units",
    ),
    _spec(
        "entry.weight_mv_total_after",
        "买入后市值权重/总资产",
        _ENTRY,
        _RATIO,
        _SNAPSHOT,
        _TRADE_CLOSE,
        "weight_mv_total_after_units",
        "snapshot.weight_mv_total_after_units",
        _SNAPSHOT_MISSING,
        snapshot_column="weight_mv_total_after_units",
    ),
    _spec(
        "entry.weight_cost_total_before",
        "买入前成本权重/总资产",
        _ENTRY,
        _RATIO,
        _SNAPSHOT,
        _TRADE_DATE,
        "weight_cost_total_before_units",
        "snapshot.weight_cost_total_before_units",
        _SNAPSHOT_MISSING,
        snapshot_column="weight_cost_total_before_units",
    ),
    _spec(
        "entry.weight_cost_total_after",
        "买入后成本权重/总资产",
        _ENTRY,
        _RATIO,
        _SNAPSHOT,
        _TRADE_CLOSE,
        "weight_cost_total_after_units",
        "snapshot.weight_cost_total_after_units",
        _SNAPSHOT_MISSING,
        snapshot_column="weight_cost_total_after_units",
    ),
    _spec(
        "entry.weight_mv_equity_before",
        "买入前市值权重/权益",
        _ENTRY,
        _RATIO,
        _SNAPSHOT,
        _TRADE_DATE,
        "weight_mv_equity_before_units",
        "snapshot.weight_mv_equity_before_units",
        _SNAPSHOT_MISSING,
        snapshot_column="weight_mv_equity_before_units",
    ),
    _spec(
        "entry.weight_mv_equity_after",
        "买入后市值权重/权益",
        _ENTRY,
        _RATIO,
        _SNAPSHOT,
        _TRADE_CLOSE,
        "weight_mv_equity_after_units",
        "snapshot.weight_mv_equity_after_units",
        _SNAPSHOT_MISSING,
        snapshot_column="weight_mv_equity_after_units",
    ),
    _spec(
        "entry.weight_cost_equity_before",
        "买入前成本权重/权益",
        _ENTRY,
        _RATIO,
        _SNAPSHOT,
        _TRADE_DATE,
        "weight_cost_equity_before_units",
        "snapshot.weight_cost_equity_before_units",
        _SNAPSHOT_MISSING,
        snapshot_column="weight_cost_equity_before_units",
    ),
    _spec(
        "entry.weight_cost_equity_after",
        "买入后成本权重/权益",
        _ENTRY,
        _RATIO,
        _SNAPSHOT,
        _TRADE_CLOSE,
        "weight_cost_equity_after_units",
        "snapshot.weight_cost_equity_after_units",
        _SNAPSHOT_MISSING,
        snapshot_column="weight_cost_equity_after_units",
    ),
    _spec(
        "entry.industry_weight_before",
        "买入前行业权重",
        _ENTRY,
        _RATIO,
        _SNAPSHOT,
        _TRADE_DATE,
        "industry_weight_before_units",
        "snapshot.industry_weight_before_units（分母 E_map）",
        _INDUSTRY_MISSING,
        snapshot_column="industry_weight_before_units",
    ),
    _spec(
        "entry.industry_weight_after",
        "买入后行业权重",
        _ENTRY,
        _RATIO,
        _SNAPSHOT,
        _TRADE_CLOSE,
        "industry_weight_after_units",
        "snapshot.industry_weight_after_units（分母 E_map）",
        _INDUSTRY_MISSING,
        snapshot_column="industry_weight_after_units",
    ),
    _spec(
        "entry.industry_status_before",
        "买入前行业状态",
        _ENTRY,
        _TEXT,
        _SNAPSHOT,
        _TRADE_DATE,
        "industry_status_before",
        "snapshot.industry_status_before（pit/not_covered/missing/not_applicable）",
        _INDUSTRY_MISSING,
        snapshot_column="industry_status_before",
    ),
    _spec(
        "entry.industry_status_after",
        "买入后行业状态",
        _ENTRY,
        _TEXT,
        _SNAPSHOT,
        _TRADE_CLOSE,
        "industry_status_after",
        "snapshot.industry_status_after（T 日收盘）",
        _INDUSTRY_MISSING,
        snapshot_column="industry_status_after",
    ),
    _spec(
        "entry.fee_bps",
        "买入费用bps",
        _ENTRY,
        _RATIO,
        _TRADES,
        _TRADE_DATE,
        "fee_bps_units",
        "(commission+stamp+other)/amount*10000",
        (MissingCode.NO_COST_BASIS,),
    ),
    _spec(
        "entry.post_buy_5",
        "买入后5日收益",
        _ENTRY,
        _RATIO,
        _FORWARD,
        _PLUS_5,
        "post_buy_5_units",
        "trade_forward_return[horizon=5].ret_b2_units",
        _FORWARD_MISSING,
        lookahead=True,
    ),
    _spec(
        "entry.post_buy_10",
        "买入后10日收益",
        _ENTRY,
        _RATIO,
        _FORWARD,
        _PLUS_10,
        "post_buy_10_units",
        "trade_forward_return[horizon=10].ret_b2_units",
        _FORWARD_MISSING,
        lookahead=True,
    ),
    _spec(
        "entry.post_buy_20",
        "买入后20日收益",
        _ENTRY,
        _RATIO,
        _FORWARD,
        _PLUS_20,
        "post_buy_20_units",
        "trade_forward_return[horizon=20].ret_b2_units",
        _FORWARD_MISSING,
        lookahead=True,
    ),
    _spec(
        "entry.mfe_pct",
        "买入后最大浮盈",
        _ENTRY,
        _RATIO,
        _BARS,
        _MEASURE_END,
        "mfe_pct_units",
        "max(close in (entry_net, measure_end])/entry_net-1",
        _SHARED_MISSING,
        lookahead=True,
    ),
    _spec(
        "entry.mae_pct",
        "买入后最大浮亏",
        _ENTRY,
        _RATIO,
        _BARS,
        _MEASURE_END,
        "mae_pct_units",
        "min(close in (entry_net, measure_end])/entry_net-1",
        _SHARED_MISSING,
        lookahead=True,
    ),
    _spec(
        "entry.mfe_day_index",
        "最大浮盈日序号",
        _ENTRY,
        _COUNT,
        _BARS,
        _MEASURE_END,
        "mfe_day_index",
        "极值日相对 measure_start 的 bar 序号",
        _SHARED_MISSING,
        lookahead=True,
    ),
    _spec(
        "entry.mae_day_index",
        "最大浮亏日序号",
        _ENTRY,
        _COUNT,
        _BARS,
        _MEASURE_END,
        "mae_day_index",
        "极值日相对 measure_start 的 bar 序号",
        _SHARED_MISSING,
        lookahead=True,
    ),
    _spec(
        "entry.days_to_stop",
        "买入后触发止损天数",
        _ENTRY,
        _DAYS,
        _BARS,
        _MEASURE_END,
        "days_to_stop",
        "首个 close<=entry_net*(1-stop) 的 bar 序号",
        _SHARED_MISSING,
        lookahead=True,
    ),
    _spec(
        "entry.days_to_target",
        "买入后触发目标天数",
        _ENTRY,
        _DAYS,
        _BARS,
        _MEASURE_END,
        "days_to_target",
        "首个 close>=entry_net*(1+target) 的 bar 序号（独立计算）",
        _SHARED_MISSING,
        lookahead=True,
    ),
    _spec(
        "entry.first_hit",
        "买入后首触发",
        _ENTRY,
        _TEXT,
        _BARS,
        _MEASURE_END,
        "first_hit",
        "stop/target/both_same_day/neither/pending/no_bar",
        _SHARED_MISSING,
        lookahead=True,
    ),
    _spec(
        "entry.max_close_20",
        "买入后20日最高收盘",
        _ENTRY,
        _PRICE,
        _FORWARD,
        _PLUS_20,
        "max_close_20_units",
        "trade_forward_return[horizon=20].max_close_units",
        _FORWARD_MISSING,
        lookahead=True,
    ),
    _spec(
        "exit.ret_vs_cost",
        "卖出相对成本收益",
        _EXIT,
        _RATIO,
        _SNAPSHOT,
        _MEASURE_END,
        "ret_vs_cost_units",
        "net_sell/avg_cost_before-1",
        (
            MissingCode.NO_COST_BASIS,
            MissingCode.ZERO_COST_BASIS,
            MissingCode.HOLDINGS_NOT_BUILT,
        ),
        snapshot_column="avg_cost_before_units",
    ),
    _spec(
        "exit.holding_trading_days",
        "持有交易日数",
        _EXIT,
        _DAYS,
        _CALENDAR,
        _MEASURE_END,
        "holding_trading_days",
        "streak_start→卖出日的真实交易日数",
        (MissingCode.NO_CALENDAR, MissingCode.NO_COST_BASIS),
        snapshot_column="streak_start_date",
    ),
    _spec(
        "exit.mfe_pct",
        "持有期最大浮盈",
        _EXIT,
        _RATIO,
        _BARS,
        _MEASURE_END,
        "mfe_pct_units",
        "max(close in (streak_start, sell])/entry_net-1",
        _SHARED_MISSING,
        lookahead=True,
    ),
    _spec(
        "exit.mae_pct",
        "持有期最大浮亏",
        _EXIT,
        _RATIO,
        _BARS,
        _MEASURE_END,
        "mae_pct_units",
        "min(close in (streak_start, sell])/entry_net-1",
        _SHARED_MISSING,
        lookahead=True,
    ),
    _spec(
        "exit.mfe_day_index",
        "持有期最大浮盈日序号",
        _EXIT,
        _COUNT,
        _BARS,
        _MEASURE_END,
        "mfe_day_index",
        "极值日相对 measure_start 的 bar 序号",
        _SHARED_MISSING,
        lookahead=True,
    ),
    _spec(
        "exit.mae_day_index",
        "持有期最大浮亏日序号",
        _EXIT,
        _COUNT,
        _BARS,
        _MEASURE_END,
        "mae_day_index",
        "极值日相对 measure_start 的 bar 序号",
        _SHARED_MISSING,
        lookahead=True,
    ),
    _spec(
        "exit.days_to_stop",
        "持有期触发止损天数",
        _EXIT,
        _DAYS,
        _BARS,
        _MEASURE_END,
        "days_to_stop",
        "首个 close<=entry_net*(1-stop) 的 bar 序号",
        _SHARED_MISSING,
        lookahead=True,
    ),
    _spec(
        "exit.days_to_target",
        "持有期触发目标天数",
        _EXIT,
        _DAYS,
        _BARS,
        _MEASURE_END,
        "days_to_target",
        "首个 close>=entry_net*(1+target) 的 bar 序号（独立计算）",
        _SHARED_MISSING,
        lookahead=True,
    ),
    _spec(
        "exit.first_hit",
        "持有期首触发",
        _EXIT,
        _TEXT,
        _BARS,
        _MEASURE_END,
        "first_hit",
        "stop/target/both_same_day/neither/pending/no_bar",
        _SHARED_MISSING,
        lookahead=True,
    ),
    _spec(
        "exit.post_sell_5",
        "卖出后5日收益",
        _EXIT,
        _RATIO,
        _FORWARD,
        _PLUS_5,
        "post_sell_5_units",
        "trade_forward_return[horizon=5].ret_b2_units",
        _FORWARD_MISSING,
        lookahead=True,
    ),
    _spec(
        "exit.post_sell_10",
        "卖出后10日收益",
        _EXIT,
        _RATIO,
        _FORWARD,
        _PLUS_10,
        "post_sell_10_units",
        "trade_forward_return[horizon=10].ret_b2_units",
        _FORWARD_MISSING,
        lookahead=True,
    ),
    _spec(
        "exit.post_sell_20",
        "卖出后20日收益",
        _EXIT,
        _RATIO,
        _FORWARD,
        _PLUS_20,
        "post_sell_20_units",
        "trade_forward_return[horizon=20].ret_b2_units",
        _FORWARD_MISSING,
        lookahead=True,
    ),
    _spec(
        "exit.max_close_20",
        "卖出后20日最高收盘",
        _EXIT,
        _PRICE,
        _FORWARD,
        _PLUS_20,
        "max_close_20_units",
        "trade_forward_return[horizon=20].max_close_units",
        _FORWARD_MISSING,
        lookahead=True,
    ),
)

FEATURE_BY_KEY: Final[dict[str, FeatureSpec]] = {spec.feature_key: spec for spec in FEATURES}
FEATURE_COLUMNS: Final[tuple[str, ...]] = tuple(dict.fromkeys(spec.column for spec in FEATURES))
SNAPSHOT_FEATURE_COLUMNS: Final[tuple[str, ...]] = tuple(
    dict.fromkeys(spec.snapshot_column for spec in FEATURES if spec.snapshot_column is not None)
)


def _validate_registry() -> None:
    if len(FEATURE_BY_KEY) != len(FEATURES):
        raise ValueError("特征 key 重复")
    for feature_key in FEATURE_BY_KEY:
        if not feature_key.strip():
            raise ValueError("特征 key 为空")


_validate_registry()


def list_features(
    *,
    include_lookahead: bool = False,
    scope: FeatureScope | None = None,
    source: FeatureSource | None = None,
) -> tuple[FeatureSpec, ...]:
    """只读目录；P1 默认过滤 `lookahead=true`（需要未来数据的规则显式开启）。"""
    result = FEATURES
    if not include_lookahead:
        result = tuple(spec for spec in result if not spec.lookahead)
    if scope is not None:
        result = tuple(spec for spec in result if spec.scope is scope)
    if source is not None:
        result = tuple(spec for spec in result if spec.source is source)
    return result


def get_feature(feature_key: str) -> FeatureSpec:
    """按 key 取单个特征；未知 key 立即失败（API-137 边界只做存在性校验）。"""
    try:
        return FEATURE_BY_KEY[feature_key]
    except KeyError as exc:
        raise KeyError(f"未知特征: {feature_key}") from exc


def validate_feature_catalog(
    *,
    context_columns: Iterable[str],
    snapshot_columns: Iterable[str],
) -> None:
    """与 ORM 列对拍；注册表引用不存在的列立即 ValueError（fail-fast）。"""
    context_set = set(context_columns)
    snapshot_set = set(snapshot_columns)
    for spec in FEATURES:
        if spec.column not in context_set:
            raise ValueError(f"{spec.feature_key} 映射列不存在: {spec.column}")
        if spec.snapshot_column is not None and spec.snapshot_column not in snapshot_set:
            raise ValueError(f"{spec.feature_key} snapshot 列不存在: {spec.snapshot_column}")


__all__ = [
    "FEATURES",
    "FEATURE_BY_KEY",
    "FEATURE_COLUMNS",
    "SCALE_BY_UNIT",
    "SNAPSHOT_FEATURE_COLUMNS",
    "FeatureAvailableAt",
    "FeatureScope",
    "FeatureSource",
    "FeatureSpec",
    "FeatureUnit",
    "MissingCode",
    "get_feature",
    "list_features",
    "validate_feature_catalog",
]
