"""`performance_metrics` / `metric_explain`：18 指标与口径说明。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from stock_contracts.chat.dto import MissingEntry, ToolResult
from stock_contracts.chat.enums import ToolName
from stock_core.values import Ratio

from stock_review.application.metrics import batch_metrics, explain_metric, get_registry
from stock_review.metrics.base import format_units
from stock_review.metrics.presentation import SEMANTICS

from ._common import ToolContext, iso, make_citation, ok


def _period_kind(period: str) -> str:
    if ".." in period:
        return "custom"
    return "year" if len(period) == 4 else "month"


def _window(metric_id: str, period: str) -> dict[str, Any]:
    """指标窗口口径：滚动窗口（交易日）优先，否则按期间（本期/全年/自定义）。

    `timing.drawdown` 等日频指标是「截至期末回看 N 个交易日」，与本期/全历史不是同一口径；
    报告必须按 `window.label_zh` 引用，不能把滚动窗口回撤写成「本期最大回撤」。
    """
    definition = get_registry().get(metric_id)
    policy = definition.sample_policy if definition is not None else None
    if policy is not None and policy.min_trading_days > 0:
        days = int(policy.min_trading_days)
        return {
            "kind": f"trailing_{days}td",
            "days": days,
            "label_zh": f"滚动窗口（截至期末 {days} 个交易日）",
            "period": period,
        }
    kind = _period_kind(period)
    label = {"month": "本期", "year": "全年"}.get(kind, "自定义区间")
    return {"kind": kind, "days": None, "label_zh": f"{label}（{period}）", "period": period}


def _display(metric_id: str, units: int | None, unit: str, precision: int) -> str | None:
    """证据展示值：百分比语义的 ratio 指标渲染成 `16.16%`，其余保持定点小数。

    参考区间/前端指标卡仍用 `format_units` 原始口径；这里只影响助手证据与 citation，
    避免模型把 `0.16164708` 自动改写为 `16.16%` 后过不了数字白名单。
    """
    if units is None:
        return None
    sem = SEMANTICS.get(metric_id)
    if sem is not None and sem.percent and unit == "ratio":
        return Ratio(units).as_pct(2)
    return format_units(units, unit, precision)


def _ids(args: Mapping[str, Any]) -> list[str] | None:
    raw = args.get("ids")
    if raw is None:
        return None
    if isinstance(raw, str):
        values = [item.strip() for item in raw.split(",") if item.strip()]
    else:
        values = [str(item) for item in raw]
    return values or None


async def run(ctx: ToolContext, args: Mapping[str, Any], *, prefix: str) -> ToolResult:
    result = await batch_metrics(
        ctx.session,
        user_id=ctx.user_id,
        clock=ctx.clock,
        market_data=ctx.market_data,
        rf_annual=ctx.settings.rf_annual,
        period=args.get("period"),
        date_from=args.get("date_from"),
        date_to=args.get("date_to"),
        benchmark=args.get("benchmark"),
        ids=_ids(args),
        domain=args.get("domain"),
        include_exploratory=bool(args.get("include_exploratory", False)),
    )
    citations = []
    items = []
    for index, item in enumerate(result.items, start=1):
        value = _display(item.metric_id, item.value_units, item.unit, item.precision)
        sem = SEMANTICS.get(item.metric_id)
        window = _window(item.metric_id, item.period or result.period)
        items.append(
            {
                "metric_id": item.metric_id,
                "domain": item.domain,
                "display_zh": sem.display_zh if sem else item.metric_id,
                "metric_hint_zh": sem.metric_hint_zh if sem else None,
                "period": item.period,
                "window": window,
                "window_days": window["days"],
                "status": item.status,
                "sample_status": item.sample_status,
                "value": value,
                "unit": item.unit,
                "n": item.n,
                "n_pending": item.n_pending,
                "ci_low": _display(item.metric_id, item.ci_low_units, item.unit, item.precision),
                "ci_high": _display(item.metric_id, item.ci_high_units, item.unit, item.precision),
                "reason": item.reason,
                "definition_version": item.definition_version,
                "data_as_of": iso(item.data_as_of),
            }
        )
        citation = make_citation(
            prefix=prefix,
            index=index,
            label=f"指标 {item.metric_id}",
            value=value,
            endpoint="GET /api/v1/metrics",
            params={"ids": item.metric_id, "period": item.period},
            definition_version=item.definition_version,
            data_as_of=item.data_as_of,
        )
        if citation:
            citations.append(citation)
    missing = [
        MissingEntry(code="METRIC_INSUFFICIENT", message=f"{item.metric_id} 状态 {item.status}")
        for item in result.items
        if item.status != "ok" or item.value_units is None
    ]
    data = {
        "period": result.period,
        "period_kind": _period_kind(result.period),
        "data_as_of": iso(result.data_as_of),
        "definition_version": result.definition_version,
        "assumptions": result.assumptions,
        "items": items,
    }
    return ok(
        ToolName.PERFORMANCE_METRICS,
        data=data,
        citations=citations,
        data_as_of=result.data_as_of,
        definition_version=result.definition_version,
        missing=missing,
        row_count=len(items),
    )


async def run_explain(ctx: ToolContext, args: Mapping[str, Any], *, prefix: str) -> ToolResult:
    metric_id = str(args.get("metric_id") or "")
    if not metric_id:
        raise ValueError("metric_explain 需要 metric_id")
    result = await explain_metric(
        ctx.session,
        user_id=ctx.user_id,
        clock=ctx.clock,
        market_data=ctx.market_data,
        rf_annual=ctx.settings.rf_annual,
        metric_id=metric_id,
        period=args.get("period"),
        date_from=args.get("date_from"),
        date_to=args.get("date_to"),
        benchmark=args.get("benchmark"),
        accept_language=args.get("accept_language"),
    )
    return ok(
        ToolName.METRIC_EXPLAIN,
        data={
            "metric_id": result.metric_id,
            "meaning": result.meaning,
            "method": result.method,
            "conclusion": result.conclusion,
            "status": result.status,
            "sample": result.sample,
            "drilldown": result.drilldown,
            "definition_version": result.definition_version,
            "data_as_of": iso(result.data_as_of),
        },
        data_as_of=result.data_as_of,
        definition_version=result.definition_version,
        row_count=1,
    )
