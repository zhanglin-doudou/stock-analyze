"""逐日持仓 / 组合暴露 / 逐笔持仓快照投影（认知策略 P0，T-CS-03）。

设计 `docs/architecture/2026-12-18-cognitive-strategy-data-design.md` §3.1~§3.5、
§3.8、附录 A.1~A.3。

边界：
- **纯计算**：输入资产重放当日状态（holdings/cost_basis/逐标的估值），输出三表行；
  不读库、不读时钟（`rebuilt_at` 由调用方注入）、无 float。
- **唯一持仓事实源**：数量/成本由 `PositionReplay` 产出，本模块不另写第二套顺序/公式。
- `holding_daily` 只写非 blocked 且数量 > 0 的持仓；`exposure` 镜像资产日期（含 blocked，
  DB 数值 0 + status=blocked）；`trade_position_snapshot` 只写
  `side in (buy,sell)`、数量 > 0、非公司行动、`classify_symbol in (stock,fund)`。
- 行业 PIT 四态：`pit/not_covered/missing/not_applicable`；行级缺失码
  `SECTOR_SYMBOL_NOT_MAPPED` / `SECTOR_HISTORY_NOT_COVERED` / `SECTOR_DATA_MISSING`，
  组合级未映射保留 `SECTOR_MEMBERSHIP_MISSING`。默认 fail-closed，无 lookahead。
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from stock_core.stats.concentration import hhi_indices, top_k_share
from stock_ledger.corporate_actions import is_corporate_action
from stock_ledger.models import Trade
from stock_platform.repositories.sectors import SectorRepository
from stock_platform.symbols import classify_symbol

from stock_review.application.replay import PositionStep, avg_cost_units
from stock_review.application.valuation import PositionValue, close_on_or_before
from stock_review.repositories.holdings import (
    HoldingDailyRepository,
    PortfolioExposureRepository,
)

HOLDING_FORMULA_VERSION = "1.1"
HOLDING_DEFINITION_VERSION_PREFIX = HOLDING_FORMULA_VERSION

# 行状态（holding_daily.status / exposure.status / snapshot.status）
HOLDING_STATUS_OK = "ok"
HOLDING_STATUS_DEGRADED = "degraded"
EXPOSURE_STATUS_BLOCKED = "blocked"
SNAPSHOT_STATUS_OK = "ok"
SNAPSHOT_STATUS_BLOCKED = "blocked"

# 行业 PIT 四态
INDUSTRY_PIT = "pit"
INDUSTRY_NOT_COVERED = "not_covered"
INDUSTRY_MISSING = "missing"
INDUSTRY_NOT_APPLICABLE = "not_applicable"

# 缺失码（响应字段，不是 ErrorCode）
SECTOR_SYMBOL_NOT_MAPPED = "SECTOR_SYMBOL_NOT_MAPPED"
SECTOR_MEMBERSHIP_MISSING = "SECTOR_MEMBERSHIP_MISSING"
SECTOR_HISTORY_NOT_COVERED = "SECTOR_HISTORY_NOT_COVERED"
SECTOR_DATA_MISSING = "SECTOR_DATA_MISSING"
HOLDING_VALUATION_BLOCKED = "HOLDING_VALUATION_BLOCKED"

_SCALE_RATIO = 10**8
DEFAULT_CLASSIFICATION_VERSION = "THS"
# `market.sector`/`sector_member` 的行业 taxonomy 取值（写入端 `TAXONOMY_INDUSTRY`）；
# 对外 API 公开名是 `industry`，两者不可混用，查缓存必须用 DB 值。
_DB_TAXONOMY_INDUSTRY = "industry_sw"
_SNAPSHOT_CLASSES = frozenset({"stock", "fund"})


def holding_definition_version(asset_definition_version: str) -> str:
    """`1.1|2.9`（holding 公式版本 | 资产会计版本）。"""
    return f"{HOLDING_FORMULA_VERSION}|{asset_definition_version}"


def ratio_units(numerator: int, denominator: int, *, scale: int = 8) -> int | None:
    """标度比率（ROUND_HALF_UP）；分母 <= 0 → None（不伪造 0）。"""
    if denominator <= 0:
        return None
    sign = -1 if numerator < 0 else 1
    scaled, remainder = divmod(abs(numerator) * 10**scale, denominator)
    if remainder * 2 >= denominator:
        scaled += 1
    return int(sign * scaled)


def _asset_class(code: str) -> str:
    return classify_symbol(code) or "other"


def _holding_id(user_id: uuid.UUID, trade_date: date, security_code: str) -> str:
    digest = hashlib.sha256(
        f"{user_id}|{trade_date.isoformat()}|{security_code}".encode()
    ).hexdigest()
    return f"hld_{digest[:32]}"


def _exposure_id(user_id: uuid.UUID, trade_date: date) -> str:
    digest = hashlib.sha256(f"{user_id}|{trade_date.isoformat()}".encode()).hexdigest()
    return f"pex_{digest[:32]}"


def _snapshot_id(user_id: uuid.UUID, dedupe_key: str, holding_version: str) -> str:
    digest = hashlib.sha256(f"{user_id}|{dedupe_key}|{holding_version}".encode()).hexdigest()
    return f"tps_{digest[:32]}"


@dataclass(frozen=True, slots=True)
class IndustryMatch:
    """单标的在某一交易日的行业 PIT 结果。"""

    status: str
    code: str | None = None
    name: str | None = None
    effective_from: date | None = None
    missing_code: str | None = None


_NOT_APPLICABLE = IndustryMatch(status=INDUSTRY_NOT_APPLICABLE)


class IndustryResolver:
    """行业时间轴（SCD2）内存二分；一次预加载，逐日不查库。"""

    __slots__ = ("_classification_version", "_dataset_present", "_names", "_timeline")

    def __init__(
        self,
        timeline: Mapping[str, Sequence[tuple[date, date | None, str]]],
        names: Mapping[str, str],
        *,
        dataset_present: bool,
        classification_version: str = DEFAULT_CLASSIFICATION_VERSION,
    ) -> None:
        self._timeline = timeline
        self._names = names
        self._dataset_present = dataset_present
        self._classification_version = classification_version

    @property
    def classification_version(self) -> str:
        return self._classification_version

    def resolve(self, security_code: str, trade_date: date) -> IndustryMatch:
        if _asset_class(security_code) != "stock":
            return _NOT_APPLICABLE
        if not self._dataset_present:
            return IndustryMatch(status=INDUSTRY_MISSING, missing_code=SECTOR_DATA_MISSING)
        intervals = self._timeline.get(security_code) or ()
        if not intervals:
            return IndustryMatch(status=INDUSTRY_MISSING, missing_code=SECTOR_SYMBOL_NOT_MAPPED)
        if trade_date < intervals[0][0]:
            return IndustryMatch(
                status=INDUSTRY_NOT_COVERED, missing_code=SECTOR_HISTORY_NOT_COVERED
            )
        for effective_from, effective_to, sector_code in intervals:
            if effective_from <= trade_date and (effective_to is None or trade_date < effective_to):
                return IndustryMatch(
                    status=INDUSTRY_PIT,
                    code=sector_code,
                    name=self._names.get(sector_code) or sector_code,
                    effective_from=effective_from,
                )
        return IndustryMatch(status=INDUSTRY_MISSING, missing_code=SECTOR_SYMBOL_NOT_MAPPED)


@dataclass(frozen=True, slots=True)
class IndustryContext:
    """板块预加载结果（`sector_as_of` 与 PIT 解析器）。"""

    resolver: IndustryResolver
    sector_as_of: date | None
    classification_version: str | None


async def load_industry_context(
    session: AsyncSession, *, symbols: Sequence[str]
) -> IndustryContext:
    """一次预加载目录 + SCD2 区间 + 同步状态；`market.*` 公共缓存只读。

    未同步 → `dataset_present=False`（行业字段 null + `SECTOR_DATA_MISSING`），
    不影响现金/仓位/权益字段。
    """
    repo = SectorRepository(session)
    catalog = await repo.list_catalog(taxonomy=_DB_TAXONOMY_INDUSTRY, active_only=False)
    names = {item.sector_code: item.name for item in catalog}
    if symbols:
        timeline = await repo.membership_timeline(
            taxonomy=_DB_TAXONOMY_INDUSTRY, symbols=tuple(symbols)
        )
    else:
        timeline = {}
    state = await repo.sync_state(dataset_key="sector_all")
    if state is None:
        state = await repo.sync_state(dataset_key="sector")
    sector_as_of = state.as_of if state is not None else None
    classification_version = (
        state.classification_version if state is not None else None
    ) or DEFAULT_CLASSIFICATION_VERSION
    resolver = IndustryResolver(
        timeline,
        names,
        dataset_present=bool(catalog) or bool(timeline),
        classification_version=classification_version,
    )
    return IndustryContext(
        resolver=resolver,
        sector_as_of=sector_as_of,
        classification_version=classification_version,
    )


def _weights_for_code(
    *,
    asset_class: str,
    market_value: int,
    cost: int,
    total_assets: int,
    equity_market_value: int,
    equity_cost: int,
    mapped_market_value: int,
    industry_match: IndustryMatch,
) -> dict[str, int | None]:
    """四个权重 + 行业权重（分母不同，不可相加）。"""
    weights: dict[str, int | None] = {
        "weight_mv_total": ratio_units(market_value, total_assets),
        "weight_cost_total": ratio_units(cost, total_assets),
        "weight_mv_equity": None,
        "weight_cost_equity": None,
        "industry_weight": None,
    }
    if asset_class == "stock":
        weights["weight_mv_equity"] = ratio_units(market_value, equity_market_value)
        weights["weight_cost_equity"] = ratio_units(cost, equity_cost)
    if asset_class == "stock" and industry_match.status == INDUSTRY_PIT:
        weights["industry_weight"] = ratio_units(market_value, mapped_market_value)
    return weights


def _zero_weights(asset_class: str, *, industry_mapped: bool) -> dict[str, int | None]:
    return {
        "weight_mv_total": 0,
        "weight_cost_total": 0,
        "weight_mv_equity": 0 if asset_class == "stock" else None,
        "weight_cost_equity": 0 if asset_class == "stock" else None,
        "industry_weight": 0 if asset_class == "stock" and industry_mapped else None,
    }


@dataclass(slots=True)
class DayProjection:
    """单日投影输出（holding/exposure/snapshot + 下一日 before 权重）。"""

    holding_rows: list[dict[str, object]] = field(default_factory=list)
    exposure_row: dict[str, object] | None = None
    snapshot_rows: list[dict[str, object]] = field(default_factory=list)
    weights_by_code: dict[str, dict[str, int | None]] = field(default_factory=dict)
    exposure_status: str = HOLDING_STATUS_OK


def project_day(
    *,
    user_id: uuid.UUID,
    trade_date: date,
    rebuilt_at: Any,
    status: str,
    status_reason: str | None,
    asset_row: Mapping[str, Any],
    holdings: Mapping[str, int],
    cost_basis: Mapping[str, int],
    values: Mapping[str, PositionValue],
    day_trades: Sequence[Trade],
    steps: Mapping[str, PositionStep],
    ladder: dict[str, list[tuple[date, int]]] | None,
    industry: IndustryResolver | None,
    security_names: Mapping[str, str],
    sector_as_of: date | None,
    classification_version: str | None,
    data_as_of: date | None,
    holdings_built_through: date,
    asset_definition_version: str,
    holding_def_version: str,
    total_assets: int,
    equity_market_value: int,
    equity_cost: int,
    mapped_market_value: int,
    prev_weights: Mapping[str, Mapping[str, int | None]] | None,
    prev_exposure_status: str | None,
) -> DayProjection:
    """产出单日 holding/exposure/snapshot 行；纯计算（不写库）。

    `asset_row` 为同日 `asset_daily` 行（5 个金额副本来源）；`values` 为逐标的估值。
    blocked 日：exposure 全 0 + status=blocked、无 holding 行、snapshot 权重 null。
    """
    projection = DayProjection()
    blocked = status == EXPOSURE_STATUS_BLOCKED

    if blocked:
        blocked_missing = [{"field": "holding", "code": HOLDING_VALUATION_BLOCKED}]
        exposure_row: dict[str, object] = {
            "id": _exposure_id(user_id, trade_date),
            "user_id": user_id,
            "trade_date": trade_date,
            "asset_daily_id": str(asset_row["id"]),
            "cash_units": 0,
            "holding_market_value_units": 0,
            "total_assets_units": 0,
            "holding_cost_units": 0,
            "unrealized_pnl_units": 0,
            "equity_market_value_units": 0,
            "equity_cost_units": 0,
            "non_stock_market_value_units": 0,
            "mapped_market_value_units": 0,
            "unclassified_market_value_units": 0,
            "coverage_units": None,
            "equity_ratio_units": None,
            "position_ratio_units": None,
            "cash_ratio_units": None,
            "holding_count": 0,
            "equity_holding_count": 0,
            "classified_holding_count": 0,
            "top1_mv_total_units": None,
            "top3_mv_total_units": None,
            "top1_mv_equity_units": None,
            "top3_mv_equity_units": None,
            "hhi_total_units": None,
            "hhi_equity_units": None,
            "industry_count": 0,
            "industry_top1_units": None,
            "industry_hhi_units": None,
            "status": EXPOSURE_STATUS_BLOCKED,
            "status_reason": status_reason,
            "missing": blocked_missing,
            "data_as_of": data_as_of,
            "sector_as_of": sector_as_of,
            "definition_version": HOLDING_FORMULA_VERSION,
            "rebuilt_at": rebuilt_at,
        }
        projection.exposure_row = exposure_row
        projection.exposure_status = EXPOSURE_STATUS_BLOCKED
        projection.weights_by_code = {}
        projection.snapshot_rows = _snapshot_rows(
            user_id=user_id,
            trade_date=trade_date,
            rebuilt_at=rebuilt_at,
            blocked=True,
            day_trades=day_trades,
            steps=steps,
            ladder=ladder,
            industry=industry,
            prev_weights=prev_weights,
            prev_exposure_status=prev_exposure_status,
            total_assets=0,
            equity_market_value=0,
            equity_cost=0,
            mapped_market_value=0,
            data_as_of=data_as_of,
            sector_as_of=sector_as_of,
            holdings_built_through=holdings_built_through,
            asset_definition_version=asset_definition_version,
            holding_def_version=holding_def_version,
        )
        return projection

    # ── 非 blocked：逐标的 holding 行 + 组合暴露 ─────────────────────────────
    effective_industry = industry
    per_code: dict[str, IndustryMatch] = {}
    mapped_market_value_calc = 0
    for code, qty in holdings.items():
        if qty <= 0:
            continue
        match = (
            effective_industry.resolve(code, trade_date)
            if effective_industry is not None
            else _NOT_APPLICABLE
        )
        per_code[code] = match
        if _asset_class(code) == "stock" and match.status == INDUSTRY_PIT:
            value = values.get(code)
            if value is not None:
                mapped_market_value_calc += value.market_value_units
    if mapped_market_value_calc != mapped_market_value:
        mapped_market_value = mapped_market_value_calc

    holding_rows: list[dict[str, object]] = []
    industry_values: dict[str, int] = {}
    equity_market_values: list[int] = []
    for code in sorted(holdings):
        qty = holdings[code]
        if qty <= 0:
            continue
        value = values.get(code)
        if value is None:  # 非 blocked 日不应缺估值；跳过避免伪造 0
            continue
        cost = int(cost_basis.get(code, 0))
        asset_class = _asset_class(code)
        match = per_code.get(code, _NOT_APPLICABLE)
        weights = _weights_for_code(
            asset_class=asset_class,
            market_value=value.market_value_units,
            cost=cost,
            total_assets=total_assets,
            equity_market_value=equity_market_value,
            equity_cost=equity_cost,
            mapped_market_value=mapped_market_value,
            industry_match=match,
        )
        if asset_class == "stock":
            equity_market_values.append(value.market_value_units)
        if weights["industry_weight"] is not None and match.code is not None:
            industry_values[match.code] = industry_values.get(match.code, 0) + (
                value.market_value_units
            )
        holding_rows.append(
            {
                "id": _holding_id(user_id, trade_date, code),
                "user_id": user_id,
                "trade_date": trade_date,
                "security_code": code,
                "security_name": security_names.get(code) or code,
                "asset_class": asset_class,
                "quantity_units": qty,
                "cost_units": cost,
                "avg_cost_units": avg_cost_units(cost, qty) or 0,
                "close_price_units": value.close_units,
                "market_value_units": value.market_value_units,
                "unrealized_pnl_units": value.market_value_units - cost,
                "weight_mv_total_units": weights["weight_mv_total"],
                "weight_cost_total_units": weights["weight_cost_total"],
                "weight_mv_equity_units": weights["weight_mv_equity"],
                "weight_cost_equity_units": weights["weight_cost_equity"],
                "weight_industry_units": weights["industry_weight"],
                "industry_code": match.code,
                "industry_name": match.name,
                "industry_status": match.status,
                "industry_effective_from": match.effective_from,
                "classification_version": classification_version,
                "sector_as_of": sector_as_of,
                "valuation_basis": value.source,
                "status": status,
                "status_reason": status_reason,
                "definition_version": HOLDING_FORMULA_VERSION,
                "rebuilt_at": rebuilt_at,
            }
        )
        projection.weights_by_code[code] = weights

    holding_count = len(holding_rows)
    equity_rows = [row for row in holding_rows if row["asset_class"] == "stock"]
    equity_holding_count = len(equity_rows)
    classified_holding_count = sum(
        1 for row in equity_rows if row["industry_status"] == INDUSTRY_PIT
    )
    non_stock_market_value = int(asset_row["market_value_units"]) - equity_market_value
    unclassified_market_value = equity_market_value - mapped_market_value
    coverage = ratio_units(mapped_market_value, equity_market_value)
    missing: list[dict[str, object]] = []
    if unclassified_market_value > 0:
        missing.append({"field": "industry", "code": SECTOR_MEMBERSHIP_MISSING})

    total_values = sorted(
        (int(value.market_value_units) for value in values.values()), reverse=True
    )
    equity_values_desc = sorted(equity_market_values, reverse=True)
    hhi = hhi_indices(
        [int(value.market_value_units) for value in values.values()],
        int(asset_row["cash_units"]),
    )
    industry_weights = sorted(
        (
            weight
            for weight in (
                ratio_units(value, mapped_market_value) for value in industry_values.values()
            )
            if weight is not None
        ),
        reverse=True,
    )
    industry_hhi = None
    if mapped_market_value > 0:
        industry_hhi = hhi_indices(list(industry_values.values()), 0).hhi_total_units
    exposure_row = {
        "id": _exposure_id(user_id, trade_date),
        "user_id": user_id,
        "trade_date": trade_date,
        "asset_daily_id": str(asset_row["id"]),
        "cash_units": int(asset_row["cash_units"]),
        "holding_market_value_units": int(asset_row["market_value_units"]),
        "total_assets_units": int(asset_row["total_assets_units"]),
        "holding_cost_units": int(asset_row["holding_cost_units"]),
        "unrealized_pnl_units": int(asset_row["unrealized_pnl_units"]),
        "equity_market_value_units": equity_market_value,
        "equity_cost_units": equity_cost,
        "non_stock_market_value_units": non_stock_market_value,
        "mapped_market_value_units": mapped_market_value,
        "unclassified_market_value_units": unclassified_market_value,
        "coverage_units": coverage,
        "equity_ratio_units": ratio_units(equity_market_value, total_assets),
        "position_ratio_units": ratio_units(int(asset_row["market_value_units"]), total_assets),
        "cash_ratio_units": ratio_units(int(asset_row["cash_units"]), total_assets),
        "holding_count": holding_count,
        "equity_holding_count": equity_holding_count,
        "classified_holding_count": classified_holding_count,
        "top1_mv_total_units": top_k_share(total_values, total_assets, k=1),
        "top3_mv_total_units": top_k_share(total_values, total_assets, k=3),
        "top1_mv_equity_units": top_k_share(equity_values_desc, equity_market_value, k=1),
        "top3_mv_equity_units": top_k_share(equity_values_desc, equity_market_value, k=3),
        "hhi_total_units": hhi.hhi_total_units,
        "hhi_equity_units": hhi.hhi_eq_units,
        "industry_count": len(industry_values),
        "industry_top1_units": industry_weights[0] if industry_weights else None,
        "industry_hhi_units": industry_hhi,
        "status": status,
        "status_reason": status_reason,
        "missing": missing,
        "data_as_of": data_as_of,
        "sector_as_of": sector_as_of,
        "definition_version": HOLDING_FORMULA_VERSION,
        "rebuilt_at": rebuilt_at,
    }
    projection.holding_rows = holding_rows
    projection.exposure_row = exposure_row
    projection.exposure_status = status
    projection.snapshot_rows = _snapshot_rows(
        user_id=user_id,
        trade_date=trade_date,
        rebuilt_at=rebuilt_at,
        blocked=False,
        day_trades=day_trades,
        steps=steps,
        ladder=ladder,
        industry=industry,
        prev_weights=prev_weights,
        prev_exposure_status=prev_exposure_status,
        total_assets=total_assets,
        equity_market_value=equity_market_value,
        equity_cost=equity_cost,
        mapped_market_value=mapped_market_value,
        data_as_of=data_as_of,
        sector_as_of=sector_as_of,
        holdings_built_through=holdings_built_through,
        asset_definition_version=asset_definition_version,
        holding_def_version=holding_def_version,
    )
    return projection


def _snapshot_rows(
    *,
    user_id: uuid.UUID,
    trade_date: date,
    rebuilt_at: Any,
    blocked: bool,
    day_trades: Sequence[Trade],
    steps: Mapping[str, PositionStep],
    ladder: dict[str, list[tuple[date, int]]] | None,
    industry: IndustryResolver | None,
    prev_weights: Mapping[str, Mapping[str, int | None]] | None,
    prev_exposure_status: str | None,
    total_assets: int,
    equity_market_value: int,
    equity_cost: int,
    mapped_market_value: int,
    data_as_of: date | None,
    sector_as_of: date | None,
    holdings_built_through: date,
    asset_definition_version: str,
    holding_def_version: str,
) -> list[dict[str, object]]:
    """逐笔 before/after（权重由 exposure 分母回填；blocked 日权重 null）。"""
    rows: list[dict[str, object]] = []
    for trade in day_trades:
        step = steps.get(trade.id)
        if step is None:
            continue
        if trade.side not in ("buy", "sell") or trade.quantity_units <= 0:
            continue
        if is_corporate_action(
            category=trade.category,
            summary=trade.summary,
            quantity_units=trade.quantity_units,
            amount_units=trade.amount_units,
        ):
            continue
        code = step.security_code
        asset_class = _asset_class(code)
        if asset_class not in _SNAPSHOT_CLASSES:
            continue
        match_after = (
            industry.resolve(code, trade_date) if industry is not None else _NOT_APPLICABLE
        )
        match_before = (
            industry.resolve(code, trade_date - timedelta(days=1))
            if industry is not None
            else _NOT_APPLICABLE
        )
        before = None
        if not blocked and prev_exposure_status in (
            HOLDING_STATUS_OK,
            HOLDING_STATUS_DEGRADED,
        ):
            if prev_weights is not None and code in prev_weights:
                before = prev_weights[code]
            else:
                before = _zero_weights(
                    asset_class,
                    industry_mapped=match_before.status == INDUSTRY_PIT,
                )
        after = None
        if not blocked:
            close = close_on_or_before(ladder, code, trade_date) if ladder is not None else None
            after = _weights_for_code(
                asset_class=asset_class,
                market_value=_value_after(step, close),
                cost=step.cost_after_units,
                total_assets=total_assets,
                equity_market_value=equity_market_value,
                equity_cost=equity_cost,
                mapped_market_value=mapped_market_value,
                industry_match=match_after,
            )
        missing: list[dict[str, object]] = []
        if blocked:
            missing.append({"field": "weight", "code": HOLDING_VALUATION_BLOCKED})
        elif match_after.missing_code is not None:
            missing.append({"field": "industry", "code": match_after.missing_code})
        rows.append(
            {
                "id": _snapshot_id(user_id, trade.dedupe_key or trade.id, holding_def_version),
                "user_id": user_id,
                "trade_dedupe_key": trade.dedupe_key or trade.id,
                "trade_id": trade.id,
                "trade_version": trade.version,
                "trade_date": trade_date,
                "side": trade.side,
                "security_code": code,
                "quantity_before_units": step.quantity_before_units,
                "quantity_after_units": step.quantity_after_units,
                "cost_before_units": step.cost_before_units,
                "cost_after_units": step.cost_after_units,
                "avg_cost_before_units": step.avg_cost_before_units,
                "avg_cost_after_units": step.avg_cost_after_units,
                "weight_mv_total_before_units": (
                    None if before is None else before["weight_mv_total"]
                ),
                "weight_mv_total_after_units": (
                    None if after is None else after["weight_mv_total"]
                ),
                "weight_cost_total_before_units": (
                    None if before is None else before["weight_cost_total"]
                ),
                "weight_cost_total_after_units": (
                    None if after is None else after["weight_cost_total"]
                ),
                "weight_mv_equity_before_units": (
                    None if before is None else before["weight_mv_equity"]
                ),
                "weight_mv_equity_after_units": (
                    None if after is None else after["weight_mv_equity"]
                ),
                "weight_cost_equity_before_units": (
                    None if before is None else before["weight_cost_equity"]
                ),
                "weight_cost_equity_after_units": (
                    None if after is None else after["weight_cost_equity"]
                ),
                "industry_weight_before_units": (
                    None if before is None else before["industry_weight"]
                ),
                "industry_weight_after_units": (
                    None if after is None else after["industry_weight"]
                ),
                "industry_status_before": match_before.status,
                "industry_status_after": match_after.status,
                "streak_start_date": step.streak_start_date,
                "streak_first_buy_net_units": step.streak_first_buy_net_units,
                "status": SNAPSHOT_STATUS_BLOCKED if blocked else SNAPSHOT_STATUS_OK,
                "missing": missing,
                "holding_definition_version": holding_def_version,
                "asset_definition_version": asset_definition_version,
                "holdings_built_through": holdings_built_through,
                "data_as_of": data_as_of,
                "sector_as_of": sector_as_of,
                "rebuilt_at": rebuilt_at,
            }
        )
    return rows


def _value_after(step: PositionStep, close_units: int | None) -> int:
    """成交后市值：数量 × 当日收盘（scale=6 → scale=2）；清仓为 0。

    snapshot 行域只含 stock/fund（均需行情）；缺收盘（不应发生）回退含费成本。
    """
    if step.quantity_after_units <= 0:
        return 0
    if close_units is None:
        return step.cost_after_units
    return step.quantity_after_units * close_units // 10**8


@dataclass(slots=True)
class SectorRefreshSummary:
    """API-134 `scope=sector` 刷新摘要（worker job.result 出口）。"""

    updated_rows: int
    industry_count: int
    degraded: bool
    sector_as_of: date | None
    status: str


async def refresh_holdings_sector(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Any,
) -> SectorRefreshSummary:
    """只刷新行业派生列/聚合（T-CS-06）：不重放交易、不改金额、不动水位线行数。

    - 与 API-082/083 共用 `{user}:assets` 事务级 advisory lock；
    - 未构建持仓基线 → `HOLDINGS_BASE_NOT_READY`；
    - 行业缓存缺失 fail-open：行业字段 null + `SECTOR_DATA_MISSING`，金额不变。
    """
    from stock_contracts.errors import ApiError, ErrorCode

    from stock_review.application.assets import acquire_assets_lock
    from stock_review.repositories.assets import AssetRepository

    if not await acquire_assets_lock(session, user_id):
        raise ApiError(ErrorCode.JOB_ALREADY_RUNNING, detail="资产构建正在执行")
    state = await AssetRepository(session).get_state(user_id)
    if (
        state is None
        or state.holdings_built_through is None
        or state.holding_rows_count == 0
    ):
        raise ApiError(ErrorCode.HOLDINGS_BASE_NOT_READY)

    holding_repo = HoldingDailyRepository(session)
    exposure_repo = PortfolioExposureRepository(session)
    rows = await holding_repo.load_all_for_user(user_id)
    if not rows:
        raise ApiError(ErrorCode.HOLDINGS_BASE_NOT_READY)

    symbols = sorted({row.security_code for row in rows})
    industry = await load_industry_context(session, symbols=symbols)
    by_date: dict[date, list[Any]] = {}
    for row in rows:
        by_date.setdefault(row.trade_date, []).append(row)
    exposures = {
        row.trade_date: row
        for row in await exposure_repo.load_range(
            user_id, date_from=min(by_date), date_to=max(by_date)
        )
    }

    updated = 0
    degraded = False
    industry_codes: set[str] = set()
    for trade_date in sorted(by_date):
        day_rows = by_date[trade_date]
        exposure = exposures.get(trade_date)
        equity_mv = int(exposure.equity_market_value_units) if exposure is not None else 0
        matches = {
            row.security_code: industry.resolver.resolve(row.security_code, trade_date)
            for row in day_rows
        }
        mapped = sum(
            int(row.market_value_units)
            for row in day_rows
            if row.asset_class == "stock"
            and matches[row.security_code].status == INDUSTRY_PIT
        )
        day_industry_values: dict[str, int] = {}
        for row in day_rows:
            match = matches[row.security_code]
            weight = None
            if (
                row.asset_class == "stock"
                and match.status == INDUSTRY_PIT
                and match.code is not None
            ):
                weight = ratio_units(int(row.market_value_units), mapped)
                day_industry_values[match.code] = day_industry_values.get(
                    match.code, 0
                ) + int(row.market_value_units)
                industry_codes.add(match.code)
            if row.asset_class == "stock" and match.status != INDUSTRY_PIT:
                degraded = True
            await holding_repo.update_industry(
                user_id,
                row_id=row.id,
                values={
                    "industry_code": match.code,
                    "industry_name": match.name,
                    "industry_status": match.status,
                    "industry_effective_from": match.effective_from,
                    "classification_version": industry.classification_version,
                    "sector_as_of": industry.sector_as_of,
                    "weight_industry_units": weight,
                },
            )
            updated += 1
        if exposure is not None:
            unclassified = max(0, equity_mv - mapped)
            weights = sorted(
                (
                    weight
                    for weight in (
                        ratio_units(value, mapped)
                        for value in day_industry_values.values()
                    )
                    if weight is not None
                ),
                reverse=True,
            )
            industry_hhi = (
                hhi_indices(list(day_industry_values.values()), 0).hhi_total_units
                if mapped > 0
                else None
            )
            await exposure_repo.update_industry(
                user_id,
                trade_date=trade_date,
                values={
                    "mapped_market_value_units": mapped,
                    "unclassified_market_value_units": unclassified,
                    "coverage_units": ratio_units(mapped, equity_mv),
                    "classified_holding_count": sum(
                        1
                        for row in day_rows
                        if row.asset_class == "stock"
                        and matches[row.security_code].status == INDUSTRY_PIT
                    ),
                    "industry_count": len(day_industry_values),
                    "industry_top1_units": weights[0] if weights else None,
                    "industry_hhi_units": industry_hhi,
                    "missing": (
                        [{"field": "industry", "code": SECTOR_MEMBERSHIP_MISSING}]
                        if unclassified > 0
                        else []
                    ),
                    "sector_as_of": industry.sector_as_of,
                },
            )

    status = HOLDING_STATUS_DEGRADED if degraded else HOLDING_STATUS_OK
    await AssetRepository(session).update_state_cas(
        user_id,
        expected_version=state.version,
        holdings_status=status,
        holdings_status_reason=("部分股票未映射行业" if degraded else None),
        sector_as_of=industry.sector_as_of,
    )
    return SectorRefreshSummary(
        updated_rows=updated,
        industry_count=len(industry_codes),
        degraded=degraded,
        sector_as_of=industry.sector_as_of,
        status=status,
    )


async def refresh_holdings_sector_job(
    queue: Any,
    session: AsyncSession,
    job: dict[str, Any],
    clock: Any,
    _services: Any = None,
) -> dict[str, Any]:
    """worker handler：recomputing(10) → 取消检查 → writing(80) → finalizing(100)。"""
    from stock_contracts.enums import JobStatus

    user_id = uuid.UUID(str(job["user_id"]))
    job_id = str(job["id"])
    await queue.progress_committed(user_id, job_id, percent=10, stage="recomputing", message=None)
    if await queue.is_cancel_requested(session, job_id):
        await queue.finish(session, job_id, status=JobStatus.CANCELLED, result={"cancelled": True})
        return {"job_id": job_id, "cancelled": True}
    await queue.progress_committed(user_id, job_id, percent=80, stage="writing", message=None)
    summary = await refresh_holdings_sector(session, user_id=user_id, clock=clock)
    await queue.progress_committed(user_id, job_id, percent=100, stage="finalizing", message=None)
    payload = {
        "scope": "sector",
        "rows_updated": summary.updated_rows,
        "industry_count": summary.industry_count,
        "status": summary.status,
        "sector_as_of": summary.sector_as_of.isoformat() if summary.sector_as_of else None,
    }
    await queue.finish(session, job_id, status=JobStatus.SUCCEEDED, result=payload)
    return {"job_id": job_id, **payload}


__all__ = [
    "DEFAULT_CLASSIFICATION_VERSION",
    "EXPOSURE_STATUS_BLOCKED",
    "HOLDING_FORMULA_VERSION",
    "HOLDING_STATUS_DEGRADED",
    "HOLDING_STATUS_OK",
    "HOLDING_VALUATION_BLOCKED",
    "INDUSTRY_MISSING",
    "INDUSTRY_NOT_APPLICABLE",
    "INDUSTRY_NOT_COVERED",
    "INDUSTRY_PIT",
    "SECTOR_DATA_MISSING",
    "SECTOR_HISTORY_NOT_COVERED",
    "SECTOR_MEMBERSHIP_MISSING",
    "SECTOR_SYMBOL_NOT_MAPPED",
    "DayProjection",
    "IndustryContext",
    "IndustryMatch",
    "IndustryResolver",
    "SectorRefreshSummary",
    "holding_definition_version",
    "load_industry_context",
    "project_day",
    "ratio_units",
    "refresh_holdings_sector",
    "refresh_holdings_sector_job",
]
