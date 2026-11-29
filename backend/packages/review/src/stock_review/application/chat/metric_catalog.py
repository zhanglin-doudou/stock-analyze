"""把指标注册表渲染成 LLM Planner 用的 MetricCatalogEntry 列表（P1 §4.4）。

放在 review 层（能依赖 registry + presentation），由 API 层在构造 ChatRuntime 时调用，
注入 runtime → 理解/规划 prompt。contracts 层只定义数据结构，不硬编码指标，避免漂移。
"""

from __future__ import annotations

from stock_contracts.chat.catalog import MetricCatalogEntry

from stock_review.application.metrics import get_registry
from stock_review.metrics.presentation import SEMANTICS


def build_metric_catalog() -> tuple[MetricCatalogEntry, ...]:
    """由 MetricRegistry + presentation SEMANTICS 生成指标目录（id/label/unit/domain）。"""
    entries: list[MetricCatalogEntry] = []
    for definition in get_registry().all():
        semantics = SEMANTICS.get(definition.id)
        label = semantics.display_zh if semantics is not None else definition.id
        meaning = semantics.metric_hint_zh or "" if semantics is not None else ""
        unit = getattr(definition.unit, "value", str(definition.unit))
        entries.append(
            MetricCatalogEntry(
                id=definition.id,
                label=label,
                unit=unit,
                domain=str(getattr(definition, "domain", "")),
                meaning=meaning,
            )
        )
    # 稳定顺序：按 domain 再按 id，便于 prompt/golden 稳定。
    entries.sort(key=lambda item: (item.domain, item.id))
    return tuple(entries)
