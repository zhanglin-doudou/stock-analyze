"""逐笔入场/退出上下文构建（认知策略 P0，T-CS-09/10/11）。

设计口径：`docs/architecture/2026-12-18-cognitive-strategy-data-design.md`
§3.6/§3.7/§3.8/§3.9/§3.10 与附录 A.4/B。

硬约束：
- 只消费 `trade_position_snapshot`、`market.daily_bar`、`trade_forward_return`，
  **不重放持仓、不生成快照**；快照的 qty/cost/weights 是唯一事实来源。
- 行域与 snapshot 一致：`side in (buy,sell)`、qty>0、非公司行动、
  `classify_symbol in (stock,fund)`；bond/other 不生成上下文。
- 所有特征标度整数；缺失/降级显式 null + `{field, code}`，禁止 0 冒充缺失。
- 软删/撤销：上下文置 `orphan`（最高优先级），不参与删除重插；恢复时按当前快照重算翻转。
- 失效键命中才保留旧行；`trade_id/trade_version` 变化（重导）同样重算并回填。
- 本模块不读系统时钟；`clock` 由调用方注入，事务由调用方持有。

失效键落地方式：
`trade_version` / `holding_definition_version` / `asset_definition_version` /
`holdings_built_through` / `data_as_of` / `sector_as_of` / `scenario_hash` 直接比较列值；
`bars_fingerprint` 写入时把 `forward_definition_version` 一起摘要（附录 A.4 无独立列），
因此任一 bar 或 forward 口径变化都会命中失效。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import pairwise
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.clock import Clock
from stock_contracts.enums import ForwardReturnStatus, JobStatus
from stock_contracts.errors import ApiError, ErrorCode
from stock_contracts.features import validate_feature_catalog
from stock_core.insights import DEFINITION_VERSION as FORWARD_DEFINITION_VERSION
from stock_core.insights import calendar as cal
from stock_core.insights.forward import ForwardTrade, price_net
from stock_core.stats.numeric import div_round
from stock_ledger.corporate_actions import is_corporate_action
from stock_ledger.models import Trade
from stock_platform.batching import chunked
from stock_platform.jobs import JobQueue
from stock_platform.obs import get_logger
from stock_platform.ports import MarketDataSource
from stock_platform.symbols import classify_symbol

from stock_review.application.assets import (
    STATE_BLOCKED,
    STATE_MISSING,
    STATE_STALE,
    _build_state_view,
    _load_market_prefs,
)
from stock_review.insights.service import (
    _corporate_action_dates,
    _has_action_between,
    _load_market,
)
from stock_review.models import (
    HoldingDaily,
    PortfolioExposureDaily,
    TradeContext,
    TradeForwardReturn,
    TradePositionSnapshot,
)
from stock_review.repositories.assets import AssetRepository
from stock_review.repositories.holdings import TradePositionSnapshotRepository
from stock_review.repositories.trade_context import TradeContextRepository

log = get_logger("stock_review.trade_context")

# 注册表（API-137 数据源）与本模块实际列名 fail-fast 对拍；模型列改名/漏注册即启动失败。
# P1 新增 holding/exposure/ledger 特征，按表分别对拍（设计 §7.1）。
validate_feature_catalog(
    context_columns=(column.name for column in TradeContext.__table__.columns),
    snapshot_columns=(column.name for column in TradePositionSnapshot.__table__.columns),
    table_columns={
        "review.holding_daily": (column.name for column in HoldingDaily.__table__.columns),
        "review.portfolio_exposure_daily": (
            column.name for column in PortfolioExposureDaily.__table__.columns
        ),
        "ledger.trade": (column.name for column in Trade.__table__.columns),
    },
)

CONTEXT_DEFINITION_VERSION = "1.0"
HOLDING_FORMULA_VERSION = "1.1"
SCENARIO_CODE = "reference_v1"
SCENARIO_SOURCE = "default"
STOP_PCT_BPS = 500
TARGET_PCT_BPS = 1000
HORIZON_BARS = 60
HORIZONS: tuple[int, ...] = (5, 10, 20)

# 缺失码（与设计 §3.9 固定清单一致；不使用自定义字符串）。
HOLDINGS_NOT_BUILT = "HOLDINGS_NOT_BUILT"
HOLDINGS_STALE = "HOLDINGS_STALE"
HOLDING_VALUATION_BLOCKED = "HOLDING_VALUATION_BLOCKED"
SECTOR_SYMBOL_NOT_MAPPED = "SECTOR_SYMBOL_NOT_MAPPED"
SECTOR_HISTORY_NOT_COVERED = "SECTOR_HISTORY_NOT_COVERED"
CORPORATE_ACTION = "CORPORATE_ACTION"
PRICE_JUMP_REVIEW = "PRICE_JUMP_REVIEW"
INSUFFICIENT_HISTORY = "INSUFFICIENT_HISTORY"
NO_CALENDAR = "NO_CALENDAR"
NO_BAR = "NO_BAR"
FORWARD_PENDING = "FORWARD_PENDING"
NO_COST_BASIS = "NO_COST_BASIS"
ZERO_COST_BASIS = "ZERO_COST_BASIS"
STALE_QUOTE = "STALE_QUOTE"

FEATURE_STATUS_OK = "ok"
FEATURE_STATUS_MISSING = "missing"
FEATURE_STATUS_PENDING = "pending"
FEATURE_STATUS_NOT_APPLICABLE = "not_applicable"
FEATURE_STATUS_BLOCKED = "blocked"
FEATURE_STATUS_STALE = "stale"

_STATUS_ORPHAN = "orphan"
_STATUS_BLOCKED = "blocked"
_STATUS_INSUFFICIENT = "insufficient"
_STATUS_DEGRADED = "degraded"
_STATUS_OK = "ok"

_ENTRY_BAR_FIELDS: tuple[str, ...] = (
    "ret_5d_pre",
    "ret_20d_pre",
    "up_streak_pre",
    "dist_high_20",
    "dist_high_60",
)
_ENTRY_WEIGHT_FIELDS: tuple[str, ...] = (
    "position_before",
    "position_after",
    "weight_mv_total_before",
    "weight_mv_total_after",
    "weight_cost_total_before",
    "weight_cost_total_after",
    "weight_mv_equity_before",
    "weight_mv_equity_after",
    "weight_cost_equity_before",
    "weight_cost_equity_after",
    "industry_weight_before",
    "industry_weight_after",
    "industry_status_before",
    "industry_status_after",
)
_EXIT_FIELDS: tuple[str, ...] = ("ret_vs_cost", "holding_trading_days")
_SHARED_FIELDS: tuple[str, ...] = (
    "mfe_pct",
    "mae_pct",
    "mfe_day_index",
    "mae_day_index",
    "days_to_stop",
    "days_to_target",
    "first_hit",
)
_FORWARD_BUY_FIELDS: tuple[str, ...] = (
    "post_buy_5",
    "post_buy_10",
    "post_buy_20",
    "max_close_20",
)
_FORWARD_SELL_FIELDS: tuple[str, ...] = (
    "post_sell_5",
    "post_sell_10",
    "post_sell_20",
    "max_close_20",
)
_ALL_FEATURE_FIELDS: tuple[str, ...] = (
    *_ENTRY_BAR_FIELDS,
    *_ENTRY_WEIGHT_FIELDS,
    "fee_bps",
    *_EXIT_FIELDS,
    *_SHARED_FIELDS,
    *_FORWARD_BUY_FIELDS,
    *_FORWARD_SELL_FIELDS,
)
# 可空数值/文本列：纯行构造先全部置 None，再由各特征填充（缺失即 null）。
_NULL_COLUMNS: tuple[str, ...] = (
    "measure_start_date",
    "measure_end_date",
    "entry_net_price_units",
    "avg_cost_before_units",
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
    "ret_5d_pre_units",
    "ret_20d_pre_units",
    "up_streak_pre",
    "dist_high_20_units",
    "dist_high_60_units",
    "fee_bps_units",
    "ret_vs_cost_units",
    "holding_trading_days",
    "mfe_pct_units",
    "mae_pct_units",
    "mfe_day_index",
    "mae_day_index",
    "days_to_stop",
    "days_to_target",
    "first_hit",
    "post_buy_5_units",
    "post_buy_10_units",
    "post_buy_20_units",
    "post_sell_5_units",
    "post_sell_10_units",
    "post_sell_20_units",
    "max_close_20_units",
)


@dataclass(frozen=True, slots=True)
class ContextBuildSummary:
    computed: int
    kept: int
    orphaned: int
    rows_total: int
    status: str
    data_as_of: date | None
    sector_as_of: date | None


@dataclass(frozen=True, slots=True)
class _Window:
    start: date | None
    end: date | None
    pending: bool
    complete: bool


def scenario_hash(
    *,
    code: str = SCENARIO_CODE,
    source: str = SCENARIO_SOURCE,
    stop_pct_bps: int = STOP_PCT_BPS,
    target_pct_bps: int = TARGET_PCT_BPS,
    horizon_bars: int = HORIZON_BARS,
) -> str:
    """规范化 JSON 的 sha256；同场景跨进程稳定。"""
    payload = json.dumps(
        {
            "code": code,
            "source": source,
            "stop_pct_bps": stop_pct_bps,
            "target_pct_bps": target_pct_bps,
            "horizon_bars": horizon_bars,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


DEFAULT_SCENARIO_HASH = scenario_hash()


def holding_definition_version(asset_version: str) -> str:
    """`1.1|2.9`（holding 公式版本 | 资产会计版本），资产版本变更必须 bump。"""
    return f"{HOLDING_FORMULA_VERSION}|{asset_version}"


def bars_fingerprint(bars: Sequence[tuple[date, int]]) -> str:
    """窗口 bar 的等价版本：sha256 定长 64，且混入 forward 口径版本（失效键要求）。"""
    digest = hashlib.sha256()
    digest.update(f"forward:{FORWARD_DEFINITION_VERSION};".encode())
    for day, close in sorted(bars):
        digest.update(f"{day.isoformat()}:{close};".encode())
    return digest.hexdigest()


def _context_id(user_id: uuid.UUID, dedupe_key: str, definition_version: str, scenario: str) -> str:
    raw = f"{user_id}:{dedupe_key}:{definition_version}:{scenario}".encode()
    return f"tcx_{hashlib.sha256(raw).hexdigest()[:32]}"


def _is_eligible_trade(trade: Trade) -> bool:
    if trade.side not in {"buy", "sell"} or trade.quantity_units <= 0:
        return False
    if is_corporate_action(
        category=trade.category,
        summary=trade.summary,
        quantity_units=trade.quantity_units,
        amount_units=trade.amount_units,
    ):
        return False
    return classify_symbol(trade.security_code) in {"stock", "fund"}


def _add_missing(missing: list[dict[str, object]], field: str, code: str) -> None:
    item: dict[str, object] = {"field": field, "code": code}
    if item not in missing:
        missing.append(item)


def _set_missing(
    feature_status: dict[str, object],
    missing: list[dict[str, object]],
    *,
    fields: Iterable[str],
    code: str,
    state: str = FEATURE_STATUS_MISSING,
) -> None:
    for field in fields:
        feature_status[field] = state
        _add_missing(missing, field, code)


def _has_price_jump(bars: Sequence[tuple[date, int]]) -> bool:
    return any(prev > 0 and 4 * abs(curr - prev) > prev for (_, prev), (_, curr) in pairwise(bars))


def _prior_bars(bars: Sequence[tuple[date, int]], trade_date: date) -> list[tuple[date, int]]:
    return [(day, close) for day, close in bars if day < trade_date]


def _ratio(numerator: int, denominator: int) -> int | None:
    if denominator <= 0:
        return None
    return div_round(numerator - denominator, denominator, scale=8)


def _fee_bps(trade: Trade) -> int | None:
    amount = abs(trade.amount_units)
    if amount == 0:
        return None
    fees = trade.commission_units + trade.stamp_tax_units + trade.other_fee_units
    return div_round(fees * 10_000, amount, scale=8)


def _forward_row(
    forwards: dict[int, TradeForwardReturn], horizon: int
) -> TradeForwardReturn | None:
    return forwards.get(horizon)


def _fill_forward_features(
    *,
    side: str,
    forwards: dict[int, TradeForwardReturn],
    feature_status: dict[str, object],
    missing: list[dict[str, object]],
    values: dict[str, object],
) -> None:
    """按 horizon 独立留值；非 ok 只置该 horizon 为 null，不整行置空。"""
    prefix = "post_buy" if side == "buy" else "post_sell"
    for horizon in HORIZONS:
        field = f"{prefix}_{horizon}"
        row = _forward_row(forwards, horizon)
        if row is None:
            values[f"{field}_units"] = None
            _set_missing(
                feature_status,
                missing,
                fields=(field,),
                code=FORWARD_PENDING,
                state=FEATURE_STATUS_PENDING,
            )
            continue
        if (
            row.status
            in {
                ForwardReturnStatus.OK,
                ForwardReturnStatus.DIVISOR_MISSING,
            }
            and row.ret_b2_units is not None
        ):
            values[f"{field}_units"] = row.ret_b2_units
            feature_status[field] = FEATURE_STATUS_OK
            continue
        values[f"{field}_units"] = None
        _forward_missing(feature_status, missing, field=field, status=row.status)
    max_row = _forward_row(forwards, 20)
    values["max_close_20_units"] = (
        max_row.max_close_units
        if max_row is not None
        and max_row.status in {ForwardReturnStatus.OK, ForwardReturnStatus.DIVISOR_MISSING}
        else None
    )
    if values["max_close_20_units"] is None:
        if max_row is None:
            _set_missing(
                feature_status,
                missing,
                fields=("max_close_20",),
                code=FORWARD_PENDING,
                state=FEATURE_STATUS_PENDING,
            )
        else:
            _forward_missing(feature_status, missing, field="max_close_20", status=max_row.status)
    else:
        feature_status["max_close_20"] = FEATURE_STATUS_OK


def _forward_missing(
    feature_status: dict[str, object],
    missing: list[dict[str, object]],
    *,
    field: str,
    status: str,
) -> None:
    if status == ForwardReturnStatus.PENDING:
        _set_missing(
            feature_status,
            missing,
            fields=(field,),
            code=FORWARD_PENDING,
            state=FEATURE_STATUS_PENDING,
        )
    elif status == ForwardReturnStatus.CORPORATE_ACTION:
        _set_missing(feature_status, missing, fields=(field,), code=CORPORATE_ACTION)
    elif status == ForwardReturnStatus.NO_CALENDAR:
        _set_missing(feature_status, missing, fields=(field,), code=NO_CALENDAR)
    elif status == ForwardReturnStatus.STALE_PRICE:
        _set_missing(feature_status, missing, fields=(field,), code=STALE_QUOTE)
    else:
        _set_missing(feature_status, missing, fields=(field,), code=NO_BAR)


def _industry_missing_code(status: str) -> str | None:
    if status == "missing":
        return SECTOR_SYMBOL_NOT_MAPPED
    if status == "not_covered":
        return SECTOR_HISTORY_NOT_COVERED
    return None


def _close_dates(
    snapshots: Sequence[TradePositionSnapshot], trades: dict[str, Trade]
) -> dict[str, date]:
    """buy dedupe_key → 首个 `quantity_after=0` 的平仓日（不重放持仓）。"""

    def order_key(row: TradePositionSnapshot) -> tuple[date, int, str]:
        trade = trades.get(row.trade_dedupe_key)
        return (
            row.trade_date,
            (trade.line_no or 0) if trade is not None else 0,
            row.trade_id,
        )

    ordered = sorted(snapshots, key=order_key)
    pending: dict[str, list[str]] = defaultdict(list)
    closes: dict[str, date] = {}
    for row in ordered:
        symbol = row.security_code
        if row.quantity_after_units == 0:
            for key in pending.pop(symbol, []):
                closes[key] = row.trade_date
        elif row.side == "buy":
            pending[symbol].append(row.trade_dedupe_key)
    return closes


def _buy_window(
    snapshot: TradePositionSnapshot,
    *,
    market: _ContextMarket,
    close_date: date | None,
) -> _Window:
    calendar = market.calendar
    index = cal.base_index(calendar, snapshot.trade_date)
    horizon_target = cal.nth_after(calendar, index, HORIZON_BARS) if index is not None else None
    data_as_of = market.data_as_of
    end: date | None
    if close_date is not None:
        end = close_date if horizon_target is None else min(close_date, horizon_target)
        return _Window(snapshot.trade_date, end, pending=False, complete=True)
    if horizon_target is None or data_as_of is None or horizon_target > data_as_of:
        end = data_as_of if data_as_of is not None else None
        return _Window(snapshot.trade_date, end, pending=True, complete=False)
    return _Window(snapshot.trade_date, horizon_target, pending=False, complete=True)


def _context_bars(
    snapshot: TradePositionSnapshot,
    *,
    bars: Sequence[tuple[date, int]],
    market: _ContextMarket,
    close_date: date | None,
) -> tuple[tuple[date, int], ...]:
    """该行特征真正依赖的 bar 窗口（失效键只随窗口变化，不随全量历史变化）。"""
    if snapshot.side == "buy":
        prior = _prior_bars(bars, snapshot.trade_date)[-60:]
        window = _buy_window(snapshot, market=market, close_date=close_date)
        if window.end is None:
            return tuple(prior)
        after = [(day, close) for day, close in bars if snapshot.trade_date < day <= window.end]
        return (*prior, *after)
    start = snapshot.streak_start_date or snapshot.trade_date
    return tuple((day, close) for day, close in bars if start <= day <= snapshot.trade_date)


def _sell_window(snapshot: TradePositionSnapshot) -> _Window:
    start = snapshot.streak_start_date
    if start is None:
        return _Window(None, snapshot.trade_date, pending=False, complete=True)
    return _Window(start, snapshot.trade_date, pending=False, complete=True)


def _shared_features(
    *,
    window: _Window,
    bars: Sequence[tuple[date, int]],
    entry_net: int | None,
    corporate_dates: Sequence[date],
    feature_status: dict[str, object],
    missing: list[dict[str, object]],
    values: dict[str, object],
) -> None:
    fields = _SHARED_FIELDS
    if window.start is None or window.end is None:
        _set_missing(feature_status, missing, fields=fields, code=NO_BAR)
        return
    if entry_net is None or entry_net <= 0:
        _set_missing(feature_status, missing, fields=fields, code=NO_COST_BASIS)
        return
    if _has_action_between(corporate_dates, window.start, window.end):
        _set_missing(feature_status, missing, fields=fields, code=CORPORATE_ACTION)
        return
    window_bars = [(day, close) for day, close in bars if window.start < day <= window.end]
    if not window_bars:
        _set_missing(feature_status, missing, fields=fields, code=NO_BAR)
        return
    if _has_price_jump(window_bars):
        _set_missing(feature_status, missing, fields=fields, code=PRICE_JUMP_REVIEW)
        return

    max_close = max(close for _, close in window_bars)
    min_close = min(close for _, close in window_bars)
    max_day = next(day for day, close in window_bars if close == max_close)
    min_day = next(day for day, close in window_bars if close == min_close)
    max_index = next(index for index, (day, _) in enumerate(window_bars, start=1) if day == max_day)
    min_index = next(index for index, (day, _) in enumerate(window_bars, start=1) if day == min_day)
    values["mfe_pct_units"] = _ratio(max_close, entry_net)
    values["mae_pct_units"] = _ratio(min_close, entry_net)
    values["mfe_day_index"] = max_index
    values["mae_day_index"] = min_index
    for field in ("mfe_pct", "mae_pct", "mfe_day_index", "mae_day_index"):
        feature_status[field] = FEATURE_STATUS_OK

    stop_price = entry_net * (10_000 - STOP_PCT_BPS) // 10_000
    target_price = entry_net * (10_000 + TARGET_PCT_BPS) // 10_000
    stop_index: int | None = None
    target_index: int | None = None
    for index, (_, close) in enumerate(window_bars, start=1):
        if stop_index is None and close <= stop_price:
            stop_index = index
        if target_index is None and close >= target_price:
            target_index = index
    if stop_index is not None:
        values["days_to_stop"] = stop_index
        feature_status["days_to_stop"] = FEATURE_STATUS_OK
    elif window.pending:
        _set_missing(
            feature_status,
            missing,
            fields=("days_to_stop",),
            code=FORWARD_PENDING,
            state=FEATURE_STATUS_PENDING,
        )
    else:
        feature_status["days_to_stop"] = FEATURE_STATUS_OK
    if target_index is not None:
        values["days_to_target"] = target_index
        feature_status["days_to_target"] = FEATURE_STATUS_OK
    elif window.pending:
        _set_missing(
            feature_status,
            missing,
            fields=("days_to_target",),
            code=FORWARD_PENDING,
            state=FEATURE_STATUS_PENDING,
        )
    else:
        feature_status["days_to_target"] = FEATURE_STATUS_OK
    if stop_index is not None and target_index is not None and stop_index == target_index:
        values["first_hit"] = "both_same_day"
    elif stop_index is not None and (target_index is None or stop_index < target_index):
        values["first_hit"] = "stop"
    elif target_index is not None:
        values["first_hit"] = "target"
    elif window.pending:
        values["first_hit"] = "pending"
        feature_status["first_hit"] = FEATURE_STATUS_PENDING
        _add_missing(missing, "first_hit", FORWARD_PENDING)
        return
    else:
        values["first_hit"] = "neither"
    feature_status["first_hit"] = FEATURE_STATUS_OK


def _entry_bar_features(
    *,
    snapshot: TradePositionSnapshot,
    bars: Sequence[tuple[date, int]],
    entry_net: int | None,
    corporate_dates: Sequence[date],
    feature_status: dict[str, object],
    missing: list[dict[str, object]],
    values: dict[str, object],
) -> None:
    prior = _prior_bars(bars, snapshot.trade_date)[-60:]
    if not prior:
        _set_missing(feature_status, missing, fields=_ENTRY_BAR_FIELDS, code=NO_BAR)
        return
    prior_days = {day for day, _ in prior}
    if any(day in prior_days for day in corporate_dates):
        _set_missing(feature_status, missing, fields=_ENTRY_BAR_FIELDS, code=CORPORATE_ACTION)
        return
    if _has_price_jump(prior):
        _set_missing(feature_status, missing, fields=_ENTRY_BAR_FIELDS, code=PRICE_JUMP_REVIEW)
        return
    closes = [close for _, close in prior]
    if len(closes) >= 6 and closes[-1] > 0 and closes[-6] > 0:
        values["ret_5d_pre_units"] = _ratio(closes[-1], closes[-6])
        feature_status["ret_5d_pre"] = FEATURE_STATUS_OK
    else:
        _set_missing(feature_status, missing, fields=("ret_5d_pre",), code=INSUFFICIENT_HISTORY)
    if len(closes) >= 21 and closes[-1] > 0 and closes[-21] > 0:
        values["ret_20d_pre_units"] = _ratio(closes[-1], closes[-21])
        feature_status["ret_20d_pre"] = FEATURE_STATUS_OK
    else:
        _set_missing(feature_status, missing, fields=("ret_20d_pre",), code=INSUFFICIENT_HISTORY)
    if len(closes) >= 2:
        streak = 0
        for index in range(len(closes) - 1, 0, -1):
            if closes[index] <= closes[index - 1] or streak >= 20:
                break
            streak += 1
        values["up_streak_pre"] = streak
        feature_status["up_streak_pre"] = FEATURE_STATUS_OK
    else:
        _set_missing(feature_status, missing, fields=("up_streak_pre",), code=NO_BAR)
    if entry_net is None or entry_net <= 0:
        _set_missing(
            feature_status,
            missing,
            fields=("dist_high_20", "dist_high_60"),
            code=NO_COST_BASIS,
        )
        return
    for count, field in ((20, "dist_high_20"), (60, "dist_high_60")):
        if len(closes) < count:
            _set_missing(feature_status, missing, fields=(field,), code=INSUFFICIENT_HISTORY)
            continue
        high = max(closes[-count:])
        values[f"{field}_units"] = _ratio(entry_net, high)
        feature_status[field] = FEATURE_STATUS_OK


def build_context_row(
    *,
    user_id: uuid.UUID,
    snapshot: TradePositionSnapshot,
    trade: Trade,
    market: _ContextMarket,
    forwards: dict[int, TradeForwardReturn],
    close_date: date | None,
    stale: bool,
    computed_at: datetime,
    scenario: str = DEFAULT_SCENARIO_HASH,
    fingerprint: str | None = None,
) -> dict[str, object]:
    """纯行构造：不查库、不重放；输入全部来自 snapshot/trade/market/forward。"""
    feature_status: dict[str, object] = dict.fromkeys(
        _ALL_FEATURE_FIELDS, FEATURE_STATUS_NOT_APPLICABLE
    )
    missing: list[dict[str, object]] = []
    values: dict[str, object] = dict.fromkeys(_NULL_COLUMNS)

    bars = tuple(market.bars_by_symbol.get(snapshot.security_code, ()))
    fingerprint = fingerprint or bars_fingerprint(bars)
    entry_net = (
        price_net(_forward_trade(trade))
        if trade.side == "buy"
        else snapshot.streak_first_buy_net_units
    )
    values.update(
        {
            "trade_dedupe_key": snapshot.trade_dedupe_key,
            "trade_id": trade.id,
            "trade_version": trade.version,
            "side": snapshot.side,
            "trade_date": snapshot.trade_date,
            "security_code": snapshot.security_code,
            "security_name": trade.security_name or snapshot.security_code,
            "definition_version": CONTEXT_DEFINITION_VERSION,
            "asset_definition_version": snapshot.asset_definition_version,
            "scenario_code": SCENARIO_CODE,
            "scenario_source": SCENARIO_SOURCE,
            "scenario_hash": scenario,
            "stop_pct_bps": STOP_PCT_BPS,
            "target_pct_bps": TARGET_PCT_BPS,
            "horizon_bars": HORIZON_BARS,
            "position_before_units": snapshot.quantity_before_units,
            "position_after_units": snapshot.quantity_after_units,
            "weight_mv_total_before_units": snapshot.weight_mv_total_before_units,
            "weight_mv_total_after_units": snapshot.weight_mv_total_after_units,
            "weight_cost_total_before_units": snapshot.weight_cost_total_before_units,
            "weight_cost_total_after_units": snapshot.weight_cost_total_after_units,
            "weight_mv_equity_before_units": snapshot.weight_mv_equity_before_units,
            "weight_mv_equity_after_units": snapshot.weight_mv_equity_after_units,
            "weight_cost_equity_before_units": snapshot.weight_cost_equity_before_units,
            "weight_cost_equity_after_units": snapshot.weight_cost_equity_after_units,
            "industry_weight_before_units": snapshot.industry_weight_before_units,
            "industry_weight_after_units": snapshot.industry_weight_after_units,
            "industry_status_before": snapshot.industry_status_before,
            "industry_status_after": snapshot.industry_status_after,
            "entry_net_price_units": entry_net,
            "avg_cost_before_units": snapshot.avg_cost_before_units,
            "holding_definition_version": snapshot.holding_definition_version,
            "holdings_built_through": snapshot.holdings_built_through,
            "data_as_of": snapshot.data_as_of,
            "sector_as_of": snapshot.sector_as_of,
            "bars_fingerprint": fingerprint,
            "computed_at": computed_at,
            "forward_status": {},
            "feature_status": feature_status,
            "missing": missing,
            "status": _STATUS_OK,
        }
    )
    for field in _ENTRY_WEIGHT_FIELDS:
        if not field.startswith("industry_status"):
            feature_status[field] = FEATURE_STATUS_OK
    feature_status["industry_status_before"] = FEATURE_STATUS_OK
    feature_status["industry_status_after"] = FEATURE_STATUS_OK

    if stale:
        _add_missing(missing, "holdings", HOLDINGS_STALE)
        for field in (
            "weight_mv_total_before",
            "weight_mv_total_after",
            "weight_cost_total_before",
            "weight_cost_total_after",
            "weight_mv_equity_before",
            "weight_mv_equity_after",
            "weight_cost_equity_before",
            "weight_cost_equity_after",
            "industry_weight_before",
            "industry_weight_after",
        ):
            feature_status[field] = FEATURE_STATUS_STALE

    if snapshot.status == "blocked":
        values["status"] = _STATUS_BLOCKED
        _add_missing(missing, "weights", HOLDING_VALUATION_BLOCKED)
        for field in (
            "weight_mv_total_before",
            "weight_mv_total_after",
            "weight_cost_total_before",
            "weight_cost_total_after",
            "weight_mv_equity_before",
            "weight_mv_equity_after",
            "weight_cost_equity_before",
            "weight_cost_equity_after",
            "industry_weight_before",
            "industry_weight_after",
        ):
            feature_status[field] = FEATURE_STATUS_BLOCKED
    else:
        weight_columns = (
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
        )
        if all(values[column] is None for column in weight_columns):
            _set_missing(
                feature_status,
                missing,
                fields=(
                    "weight_mv_total_before",
                    "weight_mv_total_after",
                    "weight_cost_total_before",
                    "weight_cost_total_after",
                    "weight_mv_equity_before",
                    "weight_mv_equity_after",
                    "weight_cost_equity_before",
                    "weight_cost_equity_after",
                    "industry_weight_before",
                    "industry_weight_after",
                ),
                code=HOLDINGS_NOT_BUILT,
            )
        for status_field in ("industry_status_before", "industry_status_after"):
            code = _industry_missing_code(str(values[status_field]))
            if code is not None:
                _add_missing(missing, status_field, code)

    for field in ("industry_status_before", "industry_status_after"):
        if values[field] == "not_applicable":
            feature_status[field] = FEATURE_STATUS_NOT_APPLICABLE

    # 费用（买卖都记录）。
    fee = _fee_bps(trade)
    if fee is None:
        _set_missing(feature_status, missing, fields=("fee_bps",), code=NO_COST_BASIS)
    else:
        values["fee_bps_units"] = fee
        feature_status["fee_bps"] = FEATURE_STATUS_OK

    corporate_dates = _corporate_dates_for(market, snapshot.security_code)
    if trade.side == "buy":
        window = _buy_window(snapshot, market=market, close_date=close_date)
        values["measure_start_date"] = window.start
        values["measure_end_date"] = window.end
        _entry_bar_features(
            snapshot=snapshot,
            bars=bars,
            entry_net=entry_net,
            corporate_dates=corporate_dates,
            feature_status=feature_status,
            missing=missing,
            values=values,
        )
        _shared_features(
            window=window,
            bars=bars,
            entry_net=entry_net,
            corporate_dates=corporate_dates,
            feature_status=feature_status,
            missing=missing,
            values=values,
        )
        _fill_forward_features(
            side="buy",
            forwards=forwards,
            feature_status=feature_status,
            missing=missing,
            values=values,
        )
        for field in _EXIT_FIELDS:
            feature_status[field] = FEATURE_STATUS_NOT_APPLICABLE
        for field in _FORWARD_SELL_FIELDS:
            if field != "max_close_20":
                feature_status[field] = FEATURE_STATUS_NOT_APPLICABLE
    else:
        window = _sell_window(snapshot)
        values["measure_start_date"] = window.start
        values["measure_end_date"] = window.end
        average_cost = snapshot.avg_cost_before_units
        if average_cost is None:
            _set_missing(feature_status, missing, fields=("ret_vs_cost",), code=NO_COST_BASIS)
        elif average_cost == 0:
            _set_missing(feature_status, missing, fields=("ret_vs_cost",), code=ZERO_COST_BASIS)
        else:
            net_sell = price_net(_forward_trade(trade))
            if net_sell is None:
                _set_missing(feature_status, missing, fields=("ret_vs_cost",), code=NO_COST_BASIS)
            else:
                values["ret_vs_cost_units"] = _ratio(net_sell, average_cost)
                feature_status["ret_vs_cost"] = FEATURE_STATUS_OK
        if window.start is None:
            _set_missing(
                feature_status,
                missing,
                fields=("holding_trading_days",),
                code=NO_COST_BASIS,
            )
        else:
            held = cal.holding_trading_days(market.calendar, window.start, snapshot.trade_date)
            if held is None:
                _set_missing(
                    feature_status,
                    missing,
                    fields=("holding_trading_days",),
                    code=NO_CALENDAR,
                )
            else:
                values["holding_trading_days"] = held
                feature_status["holding_trading_days"] = FEATURE_STATUS_OK
        _shared_features(
            window=window,
            bars=bars,
            entry_net=entry_net,
            corporate_dates=corporate_dates,
            feature_status=feature_status,
            missing=missing,
            values=values,
        )
        _fill_forward_features(
            side="sell",
            forwards=forwards,
            feature_status=feature_status,
            missing=missing,
            values=values,
        )
        for field in _ENTRY_BAR_FIELDS:
            feature_status[field] = FEATURE_STATUS_NOT_APPLICABLE
        for field in _FORWARD_BUY_FIELDS:
            if field != "max_close_20":
                feature_status[field] = FEATURE_STATUS_NOT_APPLICABLE

    # forward_status 逐 horizon（键固定为字符串）；无行 = missing。
    values["forward_status"] = {
        str(horizon): (forwards[horizon].status if horizon in forwards else "missing")
        for horizon in HORIZONS
    }

    # 整体状态：orphan 在调用方处理；blocked > insufficient > degraded > ok。
    if values["status"] != _STATUS_BLOCKED:
        core_missing = any(
            code in {NO_COST_BASIS, HOLDINGS_NOT_BUILT}
            for item in missing
            for code in (item["code"],)
        )
        positions_missing = (
            values["position_before_units"] is None or values["position_after_units"] is None
        )
        if positions_missing or core_missing:
            values["status"] = _STATUS_INSUFFICIENT
        elif any(
            status
            in {
                FEATURE_STATUS_MISSING,
                FEATURE_STATUS_PENDING,
                FEATURE_STATUS_STALE,
                FEATURE_STATUS_BLOCKED,
            }
            for status in feature_status.values()
        ):
            values["status"] = _STATUS_DEGRADED

    values["id"] = _context_id(
        user_id, snapshot.trade_dedupe_key, CONTEXT_DEFINITION_VERSION, scenario
    )
    values["user_id"] = user_id
    return values


def _forward_trade(trade: Trade) -> ForwardTrade:
    return ForwardTrade(
        dedupe_key=trade.dedupe_key,
        trade_id=trade.id,
        version=trade.version,
        side=trade.side,
        d0=trade.trade_date,
        price_units=trade.price_units,
        amount_units=trade.amount_units,
        quantity_units=trade.quantity_units,
    )


def _corporate_dates_for(market: _ContextMarket, security_code: str) -> Sequence[date]:
    return market.corporate_dates.get(security_code, ())


def _valid_existing(
    row: TradeContext,
    *,
    snapshot: TradePositionSnapshot,
    trade: Trade,
    forwards: dict[int, TradeForwardReturn],
    scenario: str,
    fingerprint: str,
) -> bool:
    if not (
        row.status != _STATUS_ORPHAN
        and row.trade_id == trade.id
        and row.trade_version == trade.version
        and row.holding_definition_version == snapshot.holding_definition_version
        and row.asset_definition_version == snapshot.asset_definition_version
        and row.holdings_built_through == snapshot.holdings_built_through
        and row.data_as_of == snapshot.data_as_of
        and row.sector_as_of == snapshot.sector_as_of
        and row.scenario_hash == scenario
        and row.bars_fingerprint == fingerprint
    ):
        return False
    # forward 缓存刷新（pending → ok / 数值修订）不在 bars 指纹里，逐 horizon 对拍。
    prefix = "post_buy" if snapshot.side == "buy" else "post_sell"
    for horizon in HORIZONS:
        forward = forwards.get(horizon)
        expected_status = forward.status if forward is not None else "missing"
        if row.forward_status.get(str(horizon)) != expected_status:
            return False
        expected_value = (
            forward.ret_b2_units
            if forward is not None
            and forward.status in {ForwardReturnStatus.OK, ForwardReturnStatus.DIVISOR_MISSING}
            else None
        )
        if getattr(row, f"{prefix}_{horizon}_units") != expected_value:
            return False
    max_forward = forwards.get(20)
    expected_max = (
        max_forward.max_close_units
        if max_forward is not None
        and max_forward.status in {ForwardReturnStatus.OK, ForwardReturnStatus.DIVISOR_MISSING}
        else None
    )
    return row.max_close_20_units == expected_max


async def acquire_context_lock(session: AsyncSession, user_id: uuid.UUID) -> bool:
    """事务级 advisory lock `{user}:trade_context`（独立单飞，不阻塞资产读）。"""
    from sqlalchemy import text

    return bool(
        await session.scalar(
            text("select pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"{user_id}:trade_context"},
        )
    )


async def _load_forward_returns(
    session: AsyncSession,
    user_id: uuid.UUID,
    keys: tuple[str, ...],
) -> dict[str, dict[int, TradeForwardReturn]]:
    """按批加载前向收益缓存（规避 asyncpg 32767 绑定参数上限）。

    5 万笔重用户按 `trade_dedupe_key` 一次性 `IN (...)` 会直接让
    `build_trade_context` 报 INTERNAL_ERROR；这里按 `IN_BATCH_SIZE` 分批。
    """
    cached: dict[str, dict[int, TradeForwardReturn]] = defaultdict(dict)
    for batch in chunked(keys):
        rows = await session.scalars(
            select(TradeForwardReturn).where(
                TradeForwardReturn.user_id == user_id,
                TradeForwardReturn.trade_dedupe_key.in_(batch),
                TradeForwardReturn.definition_version == FORWARD_DEFINITION_VERSION,
            )
        )
        for forward in rows:
            cached[forward.trade_dedupe_key][forward.horizon] = forward
    return cached


async def build_trade_context(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    market_data: MarketDataSource,
    scenario: str = DEFAULT_SCENARIO_HASH,
) -> ContextBuildSummary:
    """按当前 snapshot 构建/增量更新逐笔上下文；事务由调用方持有。"""
    if not await acquire_context_lock(session, user_id):
        raise ApiError(
            ErrorCode.JOB_ALREADY_RUNNING,
            detail="该用户的交易上下文正在构建，请稍后重试",
        )
    snapshot_repo = TradePositionSnapshotRepository(session)
    context_repo = TradeContextRepository(session)
    asset_repo = AssetRepository(session)
    state = await asset_repo.get_state(user_id)
    snapshots = await snapshot_repo.load_rows(user_id, statuses=("ok", "blocked"))
    all_trades = await asset_repo.load_trades_including_deleted(user_id)
    live = [trade for trade in all_trades if trade.deleted_at is None]
    trades_by_key = {trade.dedupe_key: trade for trade in live}
    # 整表重导入会让软删行与 live 行共享 dedupe_key：只有「已无 live 行」的键才置 orphan，
    # 否则本轮刚算出的上下文会被立刻翻成 orphan（rows_total>0 但全部不可用）。
    deleted_keys = {
        trade.dedupe_key
        for trade in all_trades
        if trade.deleted_at is not None and trade.dedupe_key not in trades_by_key
    }

    if state is None or state.last_built_through is None or not snapshots:
        orphaned = await context_repo.mark_orphans(user_id, dedupe_keys=tuple(deleted_keys))
        return ContextBuildSummary(
            computed=0,
            kept=0,
            orphaned=orphaned,
            rows_total=await context_repo.count(user_id),
            status=STATE_MISSING,
            data_as_of=state.data_as_of if state is not None else None,
            sector_as_of=state.sector_as_of if state is not None else None,
        )

    _, data_ready_after, _ = await _load_market_prefs(session, user_id)
    view = await _build_state_view(
        asset_repo,
        session,
        user_id=user_id,
        clock=clock,
        market_data=market_data,
        state=state,
        data_ready_after=data_ready_after,
    )
    stale = view.state == STATE_STALE
    blocked = view.state == STATE_BLOCKED

    start = min(snapshot.trade_date for snapshot in snapshots) - timedelta(days=200)
    end = max(clock.today(), max(snapshot.trade_date for snapshot in snapshots))
    symbols = sorted({snapshot.security_code for snapshot in snapshots})
    insight_market = await _load_market(
        session, user_id, market_data, symbols, start=start, end=end
    )
    corporate_dates = _corporate_action_dates(live)
    market = _ContextMarket(
        calendar=insight_market.calendar,
        bars_by_symbol=insight_market.bars_by_symbol,
        data_as_of=insight_market.data_as_of,
        corporate_dates=corporate_dates,
    )

    forward_rows: dict[str, dict[int, TradeForwardReturn]] = defaultdict(dict)
    if trades_by_key:
        forward_rows = await _load_forward_returns(session, user_id, tuple(trades_by_key))

    existing = {
        row.trade_dedupe_key: row
        for row in await context_repo.load_for_scenario(
            user_id,
            definition_version=CONTEXT_DEFINITION_VERSION,
            scenario_hash=scenario,
        )
    }
    close_dates = _close_dates(snapshots, trades_by_key)
    computed_rows: list[dict[str, object]] = []
    kept = 0
    for snapshot in snapshots:
        trade = trades_by_key.get(snapshot.trade_dedupe_key)
        if trade is None:
            continue
        if not _is_eligible_trade(trade):
            continue
        bars = tuple(market.bars_by_symbol.get(snapshot.security_code, ()))
        close_date = close_dates.get(snapshot.trade_dedupe_key)
        fingerprint = bars_fingerprint(
            _context_bars(snapshot, bars=bars, market=market, close_date=close_date)
        )
        current = existing.get(snapshot.trade_dedupe_key)
        if current is not None and _valid_existing(
            current,
            snapshot=snapshot,
            trade=trade,
            forwards=forward_rows.get(snapshot.trade_dedupe_key, {}),
            scenario=scenario,
            fingerprint=fingerprint,
        ):
            kept += 1
            continue
        computed_rows.append(
            build_context_row(
                user_id=user_id,
                snapshot=snapshot,
                trade=trade,
                market=market,
                forwards=forward_rows.get(snapshot.trade_dedupe_key, {}),
                close_date=close_date,
                stale=stale or blocked,
                computed_at=clock.now(),
                scenario=scenario,
                fingerprint=fingerprint,
            )
        )

    if computed_rows:
        await context_repo.upsert_rows(computed_rows)
    orphaned = 0
    if deleted_keys:
        orphaned = await context_repo.mark_orphans(user_id, dedupe_keys=tuple(deleted_keys))
    rows_total = await context_repo.count(user_id)
    summary_status = STATE_BLOCKED if blocked else (STATE_STALE if stale else _STATUS_OK)
    log.info(
        "trade_context.build",
        user_id=str(user_id),
        computed=len(computed_rows),
        kept=kept,
        orphaned=orphaned,
        rows_total=rows_total,
        stale=stale,
        blocked=blocked,
    )
    return ContextBuildSummary(
        computed=len(computed_rows),
        kept=kept,
        orphaned=orphaned,
        rows_total=rows_total,
        status=summary_status,
        data_as_of=insight_market.data_as_of,
        sector_as_of=state.sector_as_of,
    )


@dataclass(frozen=True, slots=True)
class _ContextMarket:
    calendar: tuple[date, ...]
    bars_by_symbol: dict[str, tuple[tuple[date, int], ...]]
    data_as_of: date | None
    corporate_dates: dict[str, list[date]]


async def build_trade_context_job(
    queue: JobQueue,
    session: AsyncSession,
    job: dict[str, Any],
    clock: Clock,
    market_data: MarketDataSource,
) -> dict[str, Any]:
    """worker handler：recomputing(10) → 取消检查 → writing(80) → finish(100)。"""
    user_id = uuid.UUID(str(job["user_id"]))
    job_id = str(job["id"])
    params: dict[str, Any] = dict(job.get("params") or {})
    scenario = str(params.get("scenario_hash") or DEFAULT_SCENARIO_HASH)
    await queue.progress_committed(user_id, job_id, percent=10, stage="recomputing", message=None)
    if await queue.is_cancel_requested(session, job_id):
        await queue.finish(session, job_id, status=JobStatus.CANCELLED, result={"cancelled": True})
        return {"job_id": job_id, "cancelled": True}
    await queue.progress_committed(user_id, job_id, percent=80, stage="writing", message=None)
    summary = await build_trade_context(
        session,
        user_id=user_id,
        clock=clock,
        market_data=market_data,
        scenario=scenario,
    )
    await queue.progress_committed(user_id, job_id, percent=100, stage="finalizing", message=None)
    payload = {
        "computed": summary.computed,
        "kept": summary.kept,
        "orphaned": summary.orphaned,
        "rows_total": summary.rows_total,
        "status": summary.status,
        "data_as_of": summary.data_as_of.isoformat() if summary.data_as_of else None,
        "sector_as_of": summary.sector_as_of.isoformat() if summary.sector_as_of else None,
    }
    await queue.finish(session, job_id, status=JobStatus.SUCCEEDED, result=payload)
    return {"job_id": job_id, **payload}


__all__ = [
    "CONTEXT_DEFINITION_VERSION",
    "DEFAULT_SCENARIO_HASH",
    "HORIZON_BARS",
    "SCENARIO_CODE",
    "SCENARIO_SOURCE",
    "STOP_PCT_BPS",
    "TARGET_PCT_BPS",
    "ContextBuildSummary",
    "bars_fingerprint",
    "build_context_row",
    "build_trade_context",
    "build_trade_context_job",
    "holding_definition_version",
    "scenario_hash",
]
