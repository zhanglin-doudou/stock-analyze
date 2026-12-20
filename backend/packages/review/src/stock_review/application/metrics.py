"""指标应用层（Period2-06）：读通缓存 + 引擎编排 + 四个端点的 DTO 组装。

GET 的 read-through 写副作用（C-36）：
- 本层只负责「算」与「读」；UPSERT 由路由在 **ETag 304 判定之后** 调 `persist_safely`，
  保证 304 请求无副作用；
- 写失败不阻断读（日志 + savepoint 回滚），本次仍返回计算结果。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.clock import Clock
from stock_contracts.constants import A_SHUFFLE_DAYS, ENGINE_VERSION
from stock_contracts.errors import ApiError, ErrorCode
from stock_platform.cursor import decode_cursor, encode_cursor
from stock_platform.ports import MarketDataSource

from stock_review.metrics.base import (
    UNIT_PRECISION,
    DrilldownFilters,
    DrilldownItem,
    MetricDef,
    MetricDep,
    format_units,
)
from stock_review.metrics.context import MetricContextData, Period, resolve_period
from stock_review.metrics.datasets import (
    bars_window,
    benchmark_fetch_symbol,
    load_viewset,
    metric_symbols,
)
from stock_review.metrics.engine import (
    CacheKey,
    MetricOutcome,
    evaluate_metrics,
)
from stock_review.metrics.gate import decide
from stock_review.metrics.hash import canonical_json, sha256_hex
from stock_review.metrics.persist import persist_outcome
from stock_review.metrics.presentation import PRESENTATION_VERSION, SEMANTICS, build_presentation
from stock_review.metrics.registry import MetricRegistry, build_registry
from stock_review.metrics.views import ViewSet
from stock_review.repositories.metrics import (
    MetricDatasetRepository,
    MetricResultRepository,
)

logger = logging.getLogger(__name__)

KNOWN_BENCHMARKS: frozenset[str] = frozenset({"hs300_tr", "zz500_tr", "csi1000_tr"})
DOMAIN_FILTERS: frozenset[str] = frozenset(
    {"all", "perf", "timing", "behavior", "selection", "attribution"}
)
# 核心/探索口径（D-08）：18 个 def 中 10 个核心标记 mvp="P0"，8 个 exploratory 标记
# mvp="M1"。`include_exploratory=false`（默认）只返回 P0；显式 `ids=` 不受此过滤影响。
CORE_MVP = "P0"
DRILLDOWN_MAX_ITEMS = 5000

_REGISTRY: MetricRegistry | None = None


def get_registry() -> MetricRegistry:
    """进程级注册表（代码静态；测试可 `set_registry_for_tests` 注入 stub）。"""
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = build_registry()
    return _REGISTRY


def set_registry_for_tests(registry: MetricRegistry | None) -> None:
    global _REGISTRY
    _REGISTRY = registry


@dataclass(slots=True)
class BatchResult:
    period: str
    data_as_of: date
    definition_version: str
    assumptions: dict[str, Any]
    items: list[MetricOutcome]
    all_outcomes: list[MetricOutcome]
    etag: str
    cacheable: bool = True


@dataclass(slots=True)
class ExplainResult:
    metric_id: str
    definition_version: str
    period: str
    meaning: str
    conclusion: str | None
    method: str
    domain: str
    unit: str
    precision: int
    sample: dict[str, Any]
    drilldown: dict[str, Any]
    status: str
    reason: str | None
    what_to_do: str | None
    assumptions: dict[str, Any]
    data_as_of: date
    presentation: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class DrilldownResult:
    metric_id: str
    definition_version: str
    period: str
    status: str
    reason: str | None
    items: list[dict[str, Any]] = field(default_factory=list)
    total: int = 0
    source_endpoints: list[str] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)
    next_cursor: str | None = None
    truncated: bool = False
    assumptions: dict[str, Any] = field(default_factory=dict)
    data_as_of: date | None = None


async def _resolve_benchmark(
    session: AsyncSession,
    user_id: uuid.UUID,
    requested: str | None,
    definitions: Sequence[MetricDef],
) -> str | None:
    """显式基准必须可解析；未显式时跟随用户设置（无行 = 系统默认，绝不静默回退）。"""
    from stock_review.application.benchmark import resolve_benchmark

    needs_benchmark = any(definition.benchmark_required for definition in definitions)
    if requested is None and not needs_benchmark:
        return None
    ref = await resolve_benchmark(session, user_id, requested)
    if ref.status == "not_found":
        raise ApiError(
            ErrorCode.UNKNOWN_BENCHMARK,
            detail=f"未知 benchmark: {requested}",
        )
    return ref.benchmark_id


def _select_definitions(
    registry: MetricRegistry,
    *,
    ids: Sequence[str] | None,
    domain: str | None,
    include_exploratory: bool,
) -> tuple[list[MetricDef], list[str]]:
    """返回（执行用 defs 顺序, 选中 ids 顺序）。执行顺序 = 选中集合的依赖闭包拓扑序。"""
    if ids:
        if domain is not None:
            raise ApiError(ErrorCode.VALIDATION_ERROR, detail="ids 与 domain 只能二选一")
        ordered: list[str] = []
        seen: set[str] = set()
        for metric_id in ids:
            if metric_id in seen:
                continue
            if registry.get(metric_id) is None:
                raise ApiError(ErrorCode.METRIC_NOT_FOUND, detail=f"未知指标: {metric_id}")
            seen.add(metric_id)
            ordered.append(metric_id)
        selected_ids = ordered
    else:
        domain_value = domain or "all"
        if domain_value not in DOMAIN_FILTERS:
            raise ApiError(ErrorCode.VALIDATION_ERROR, detail=f"非法 domain: {domain_value}")
        selected_ids = [
            definition.id
            for definition in registry.by_domain(domain_value)
            if include_exploratory or definition.mvp == CORE_MVP
        ]

    closure: set[str] = set()

    def add(metric_id: str) -> None:
        if metric_id in closure:
            return
        closure.add(metric_id)
        definition = registry.get(metric_id)
        if definition is None:
            return
        for dependency in definition.dependencies:
            if isinstance(dependency, MetricDep):
                add(dependency.metric_id)

    for metric_id in selected_ids:
        add(metric_id)
    ordered_defs = [definition for definition in registry.topological() if definition.id in closure]
    return ordered_defs, selected_ids


async def _build_context(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    period: Period,
    benchmark: str | None,
    clock: Clock,
    market_data: MarketDataSource,
    rf_annual: Decimal,
) -> tuple[ViewSet, MetricContextData]:
    views = await load_viewset(
        session,
        user_id=user_id,
        period_start=period.start,
        period_end=period.end,
        benchmark=benchmark,
        market_data=market_data,
        clock=clock,
    )
    as_of = clock.today()
    if views.market_as_of is not None:
        as_of = min(as_of, views.market_as_of)
    if views.asset_build.data_as_of is not None:
        as_of = min(as_of, views.asset_build.data_as_of)
    ctx = MetricContextData(
        user_id=user_id,
        period=period.label,
        period_start=period.start,
        period_end=period.end,
        as_of=as_of,
        params={},
        benchmark=benchmark,
        rf_annual=rf_annual,
        rounds=views.rounds,
        fills=views.fills,
        trades=views.trades,
        asset_daily=views.asset_daily,
        asset_build=views.asset_build,
        bars=views.bars,
        benchmark_series=views.benchmark,
        calendar=views.calendar,
        period_kind=period.kind,
        flags=dict(views.flags),
        upstream={},
        fingerprints=dict(views.fingerprints),
        market_as_of=views.market_as_of,
        engine_version=ENGINE_VERSION,
        observed_trading_days=views.observed_trading_days,
    )
    return views, ctx


def _item_etag_payload(route: str, items: Sequence[MetricOutcome], extra: Mapping[str, Any]) -> str:
    payload = {
        "route": route,
        **dict(extra),
        "items": [
            {
                "metric_id": item.metric_id,
                "definition_version": item.definition_version,
                "params_hash": item.params_hash,
                "inputs_hash": item.inputs_hash,
                "status": item.status,
            }
            for item in sorted(items, key=lambda outcome: outcome.metric_id)
        ],
    }
    return sha256_hex(canonical_json(payload))[:16]


def _top_level(
    items: Sequence[MetricOutcome],
    *,
    benchmark: str | None,
    registry: MetricRegistry,
    fallback_as_of: date,
) -> tuple[str, date, dict[str, Any]]:
    versions = {item.definition_version for item in items}
    definition_version = versions.pop() if len(versions) == 1 else "mixed"
    data_as_of = min(item.data_as_of for item in items) if items else fallback_as_of
    assumptions: dict[str, Any] = {
        "rf_rate": items[0].assumptions.get("rf_rate", "0.015") if items else "0.015",
        "A": A_SHUFFLE_DAYS,
        "engine_version": ENGINE_VERSION,
        "calendar": "weekday_proxy",
        "registry_version": registry.version,
    }
    if benchmark is not None:
        assumptions["benchmark_id"] = benchmark
    return definition_version, data_as_of, assumptions


def _asset_build_parts(state: Any) -> dict[str, Any] | None:
    if state is None:
        return None
    return {
        "updated_at": state.updated_at,
        "version": state.version,
        "data_as_of": state.data_as_of,
        "last_built_through": state.last_built_through,
        "definition_version": state.definition_version,
        "last_status": state.last_status,
    }


async def batch_etag(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    market_data: MarketDataSource,
    rf_annual: Decimal,
    period: str | None,
    date_from: date | None,
    date_to: date | None,
    benchmark: str | None,
    ids: Sequence[str] | None,
    domain: str | None,
    include_exploratory: bool,
    registry: MetricRegistry | None = None,
) -> str:
    """304 快速路径用的廉价 ETag：只读本地库，不触发任何行情拉取/指标计算。

    指纹覆盖所有会改变响应体的输入：选择参数、注册表版本、流水/回合/资产指纹、
    本地行情内容、市场模式与业务日。任一变化都会得到新 ETag；相同输入跨请求稳定。
    """
    resolved = resolve_period(
        period=period, date_from=date_from, date_to=date_to, today=clock.today()
    )
    active_registry = registry or get_registry()
    executing, selected_ids = _select_definitions(
        active_registry, ids=ids, domain=domain, include_exploratory=include_exploratory
    )
    selected_benchmark = await _resolve_benchmark(session, user_id, benchmark, executing)

    repo = MetricDatasetRepository(session)
    rounds_raw = await repo.rounds_in_period(user_id, resolved.start, resolved.end)
    trades_raw = await repo.trades_in_period(user_id, resolved.start, resolved.end)
    symbols = set(metric_symbols(rounds_raw, trades_raw))
    if selected_benchmark is not None:
        symbols.add(benchmark_fetch_symbol(selected_benchmark, market_data))
    _, bar_end = bars_window(resolved.end, clock.today())
    bars_fp = await repo.market_bars_fingerprint(tuple(symbols), resolved.start, bar_end)

    payload = {
        "route": "metrics",
        "ids": list(selected_ids),
        "domain": domain,
        "period": resolved.label,
        "start": resolved.start,
        "end": resolved.end,
        "benchmark": selected_benchmark,
        "include_exploratory": include_exploratory,
        "registry_version": active_registry.version,
        "engine_version": ENGINE_VERSION,
        "presentation_version": PRESENTATION_VERSION,
        "today": clock.today(),
        "rf_annual": rf_annual,
        "market_mode": market_data.capabilities.mode,
        "market_as_of": market_data.as_of,
        "rounds": await repo.rounds_fingerprint_parts(user_id),
        "fills": await repo.fills_fingerprint_parts(user_id),
        "trades": await repo.trades_fingerprint_parts(user_id),
        "asset_daily": await repo.asset_daily_fingerprint_parts(user_id),
        "asset_build": _asset_build_parts(await repo.asset_build_state(user_id)),
        "bars": bars_fp,
    }
    return sha256_hex(canonical_json(payload))[:16]


async def batch_metrics(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    market_data: MarketDataSource,
    rf_annual: Decimal,
    period: str | None,
    date_from: date | None,
    date_to: date | None,
    benchmark: str | None,
    ids: Sequence[str] | None,
    domain: str | None,
    include_exploratory: bool,
    registry: MetricRegistry | None = None,
    etag: str | None = None,
) -> BatchResult:
    resolved = resolve_period(
        period=period, date_from=date_from, date_to=date_to, today=clock.today()
    )
    active_registry = registry or get_registry()
    executing, selected_ids = _select_definitions(
        active_registry, ids=ids, domain=domain, include_exploratory=include_exploratory
    )
    selected_benchmark = await _resolve_benchmark(session, user_id, benchmark, executing)

    _, ctx = await _build_context(
        session,
        user_id=user_id,
        period=resolved,
        benchmark=selected_benchmark,
        clock=clock,
        market_data=market_data,
        rf_annual=rf_annual,
    )

    repository = MetricResultRepository(session)
    cached: dict[CacheKey, Any] = {}
    if resolved.cacheable:
        cached = await repository.rows_for_period(
            user_id,
            period=resolved.label,
            metric_ids=[definition.id for definition in executing],
        )
    outcomes = evaluate_metrics(
        executing,
        ctx,
        params_by_metric={},
        cached=cached,
        computed_at=clock.now(),
    )
    by_id = {outcome.metric_id: outcome for outcome in outcomes}
    items = [by_id[metric_id] for metric_id in selected_ids if metric_id in by_id]
    definition_version, data_as_of, assumptions = _top_level(
        items,
        benchmark=selected_benchmark,
        registry=active_registry,
        fallback_as_of=min(resolved.end, clock.today()),
    )
    etag_value = etag or _item_etag_payload(
        "metrics",
        items,
        {
            "ids": list(selected_ids),
            "domain": domain,
            "period": resolved.label,
            "benchmark": selected_benchmark,
            "include_exploratory": include_exploratory,
            "registry_version": active_registry.version,
        },
    )
    return BatchResult(
        period=resolved.label,
        data_as_of=data_as_of,
        definition_version=definition_version,
        assumptions=assumptions,
        items=list(items),
        all_outcomes=list(outcomes),
        etag=etag_value,
        cacheable=resolved.cacheable,
    )


async def detail_metric(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    market_data: MarketDataSource,
    rf_annual: Decimal,
    metric_id: str,
    period: str | None,
    date_from: date | None,
    date_to: date | None,
    benchmark: str | None,
    registry: MetricRegistry | None = None,
) -> tuple[MetricOutcome, str, dict[str, Any]]:
    result = await batch_metrics(
        session,
        user_id=user_id,
        clock=clock,
        market_data=market_data,
        rf_annual=rf_annual,
        period=period,
        date_from=date_from,
        date_to=date_to,
        benchmark=benchmark,
        ids=[metric_id],
        domain=None,
        include_exploratory=True,
        registry=registry,
    )
    outcome = result.items[0]
    return outcome, result.etag, result.assumptions


async def persist_safely(
    session: AsyncSession,
    user_id: uuid.UUID,
    outcomes: Sequence[MetricOutcome],
    *,
    cacheable: bool = True,
) -> int:
    """逐指标 savepoint 写回；失败只记日志，不影响响应（E-01）。

    `cacheable=False`（自定义区间）不落库，避免无界缓存。
    """
    if not cacheable:
        return 0
    repository = MetricResultRepository(session)
    written = 0
    for outcome in outcomes:
        if not outcome.persistable:
            continue
        try:
            async with session.begin_nested():
                await persist_outcome(repository, user_id, outcome)
            written += 1
        except Exception:
            logger.warning("metric persist failed: %s", outcome.metric_id, exc_info=True)
    return written


def _language(value: str | None) -> str:
    if value and value.lower().startswith("en"):
        return "en"
    return "zh"


async def explain_metric(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    market_data: MarketDataSource,
    rf_annual: Decimal,
    metric_id: str,
    period: str | None,
    date_from: date | None,
    date_to: date | None,
    benchmark: str | None,
    accept_language: str | None,
    registry: MetricRegistry | None = None,
) -> ExplainResult:
    active_registry = registry or get_registry()
    definition = active_registry.get(metric_id)
    if definition is None:
        raise ApiError(ErrorCode.METRIC_NOT_FOUND, detail=f"未知指标: {metric_id}")
    outcome, _, assumptions = await detail_metric(
        session,
        user_id=user_id,
        clock=clock,
        market_data=market_data,
        rf_annual=rf_annual,
        metric_id=metric_id,
        period=period,
        date_from=date_from,
        date_to=date_to,
        benchmark=benchmark,
        registry=active_registry,
    )
    lang = _language(accept_language)
    explain = definition.explain
    meaning = explain.conclusion_en if lang == "en" else explain.conclusion_zh
    if outcome.conclusion_available:
        conclusion = explain.conclusion_en if lang == "en" else explain.conclusion_zh
        what_to_do = None
        reason = None
    else:
        conclusion = None
        reason = outcome.reason or "INSUFFICIENT_SAMPLE"
        what_to_do = (explain.what_to_do_en if lang == "en" else explain.what_to_do_zh) or (
            "Increase the sample size or wait for the window to complete."
            if lang == "en"
            else "增加样本或等待窗口走完后再看结论。"
        )
    sample_policy = definition.sample_policy
    return ExplainResult(
        metric_id=metric_id,
        definition_version=definition.definition_version,
        period=outcome.period,
        meaning=meaning,
        conclusion=conclusion,
        method=explain.method_en if lang == "en" else explain.method_zh,
        domain=outcome.domain,
        unit=outcome.unit,
        precision=outcome.precision,
        sample={
            "n": outcome.n,
            "n_pending": outcome.n_pending,
            "sample_status": outcome.sample_status,
            "min_n": sample_policy.min_n,
            "ci_min_n": sample_policy.ci_min_n,
            "ci": sample_policy.ci,
        },
        drilldown={
            "endpoint": definition.drilldown.endpoint,
            "params": dict(definition.drilldown.params),
            "description": (
                definition.drilldown.description_en
                if lang == "en"
                else definition.drilldown.description_zh
            ),
        },
        status=outcome.status,
        reason=reason,
        what_to_do=what_to_do,
        assumptions=assumptions,
        data_as_of=outcome.data_as_of,
        presentation=build_presentation(outcome, definition, lang=lang),
    )


def _sort_key(item: DrilldownItem) -> tuple[str, str]:
    return (item.event_date.isoformat() if item.event_date else "", item.key)


def _drilldown_fingerprint(
    *, metric_id: str, period: str, benchmark: str | None, filters: Mapping[str, Any]
) -> str:
    return sha256_hex(
        canonical_json(
            {
                "metric_id": metric_id,
                "period": period,
                "benchmark": benchmark,
                "filters": dict(filters),
            }
        )
    )[:16]


def _format_item(item: DrilldownItem) -> dict[str, Any]:
    precision = UNIT_PRECISION[item.unit]
    payload: dict[str, Any] = {
        "key": item.key,
        "value": format_units(item.value_units, item.unit, precision),
        "unit": item.unit,
        "label": item.label,
    }
    if item.round_id is not None:
        payload["round_id"] = item.round_id
    if item.trade_id is not None:
        payload["trade_id"] = item.trade_id
    if item.event_date is not None:
        payload["event_date"] = item.event_date.isoformat()
    if item.security_code is not None:
        payload["security_code"] = item.security_code
    return payload


async def drilldown_metric(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    market_data: MarketDataSource,
    rf_annual: Decimal,
    metric_id: str,
    period: str | None,
    date_from: date | None,
    date_to: date | None,
    benchmark: str | None,
    round_id: str | None,
    security_code: str | None,
    limit: int,
    cursor: str | None,
    registry: MetricRegistry | None = None,
) -> DrilldownResult:
    active_registry = registry or get_registry()
    definition = active_registry.get(metric_id)
    if definition is None:
        raise ApiError(ErrorCode.METRIC_NOT_FOUND, detail=f"未知指标: {metric_id}")
    resolved = resolve_period(
        period=period, date_from=date_from, date_to=date_to, today=clock.today()
    )
    selected_benchmark = await _resolve_benchmark(session, user_id, benchmark, (definition,))
    _, ctx = await _build_context(
        session,
        user_id=user_id,
        period=resolved,
        benchmark=selected_benchmark,
        clock=clock,
        market_data=market_data,
        rf_annual=rf_annual,
    )

    decision = decide(definition, ctx)

    def _make_result(
        *,
        status: str,
        reason: str | None,
        items: list[dict[str, Any]] | None = None,
        total: int = 0,
        next_cursor: str | None = None,
        truncated: bool = False,
    ) -> DrilldownResult:
        params: dict[str, Any] = {"metric_id": metric_id, "period": resolved.label}
        if selected_benchmark is not None:
            params["benchmark"] = selected_benchmark
        return DrilldownResult(
            metric_id=metric_id,
            definition_version=definition.definition_version,
            period=resolved.label,
            status=status,
            reason=reason,
            items=items or [],
            total=total,
            source_endpoints=[definition.drilldown.endpoint],
            params=params,
            next_cursor=next_cursor,
            truncated=truncated,
            assumptions={
                "rf_rate": format(rf_annual, "f"),
                "A": A_SHUFFLE_DAYS,
                "engine_version": ENGINE_VERSION,
            },
            data_as_of=min(ctx.as_of, resolved.end),
        )

    if decision.status != "ok":
        return _make_result(status=decision.status, reason=decision.reason)

    filters = DrilldownFilters(
        period=resolved.label,
        benchmark=selected_benchmark,
        round_id=round_id,
        security_code=security_code,
    )
    raw_items = list(definition.drilldown.build_items(ctx, filters))
    raw_items.sort(key=_sort_key)
    truncated = len(raw_items) > DRILLDOWN_MAX_ITEMS
    if truncated:
        raw_items = raw_items[:DRILLDOWN_MAX_ITEMS]

    fingerprint = _drilldown_fingerprint(
        metric_id=metric_id,
        period=resolved.label,
        benchmark=selected_benchmark,
        filters={"round_id": round_id, "security_code": security_code},
    )
    start = 0
    if cursor is not None:
        payload = decode_cursor(cursor)
        try:
            if payload.get("f") != fingerprint:
                raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标与本次查询不匹配")
            cursor_key = (str(payload["d"]), str(payload["k"]))
            for index, item in enumerate(raw_items):
                if _sort_key(item) == cursor_key:
                    start = index + 1
                    break
            else:
                raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标位置不存在")
        except (KeyError, ValueError) as exc:
            raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标字段缺失") from exc

    capped = max(1, min(limit, 200))
    page = raw_items[start : start + capped]
    next_cursor = None
    if start + capped < len(raw_items) and page:
        last = page[-1]
        next_cursor = encode_cursor(
            {
                "d": last.event_date.isoformat() if last.event_date else "",
                "k": last.key,
                "f": fingerprint,
            }
        )
    return _make_result(
        status="ok",
        reason=None,
        items=[_format_item(item) for item in page],
        total=len(raw_items),
        next_cursor=next_cursor,
        truncated=truncated,
    )


def catalog_metrics(registry: MetricRegistry | None = None) -> list[dict[str, Any]]:
    """18 个指标的口径说明书（API-086）：静态元数据 + 呈现层语义，无 DB/无用户数据。"""
    active_registry = registry or get_registry()
    items: list[dict[str, Any]] = []
    for definition in active_registry.all():
        sem = SEMANTICS.get(definition.id)
        display_zh = sem.display_zh if sem else definition.id
        display_en = sem.display_en if sem else definition.id
        direction = sem.direction if sem else "neutral"
        bands: list[dict[str, Any]] | None = None
        if sem and sem.bands:
            bands = [
                {
                    "level": band.level,
                    "label": band.label_zh,
                    "from": format_units(band.low_units, definition.unit, definition.precision),
                    "to": format_units(band.high_units, definition.unit, definition.precision),
                }
                for band in sem.bands
            ]
        policy = definition.sample_policy
        items.append(
            {
                "metric_id": definition.id,
                "display_name": display_zh,
                "display_name_en": display_en,
                "domain": definition.domain,
                "direction": direction,
                "unit": definition.unit,
                "precision": definition.precision,
                "definition_version": definition.definition_version,
                "scope": definition.scope.to_dict(),
                "min_n": policy.min_n,
                "ci_min_n": policy.ci_min_n,
                "ci": policy.ci,
                "min_trading_days": policy.min_trading_days,
                "window_kind": ("trailing_60td" if policy.min_trading_days > 0 else "month"),
                "bands": bands,
                "meaning": definition.explain.conclusion_zh,
                "method": definition.explain.method_zh,
                "what_to_do": definition.explain.what_to_do_zh,
                "caveat": sem.caveat_zh if sem else None,
            }
        )
    return items


__all__ = [
    "DRILLDOWN_MAX_ITEMS",
    "KNOWN_BENCHMARKS",
    "BatchResult",
    "DrilldownResult",
    "ExplainResult",
    "batch_etag",
    "batch_metrics",
    "catalog_metrics",
    "detail_metric",
    "drilldown_metric",
    "explain_metric",
    "get_registry",
    "persist_safely",
    "set_registry_for_tests",
]
