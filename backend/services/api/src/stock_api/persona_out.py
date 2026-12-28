"""人物画像 API 出参映射（API-158/159/171 共用）。"""

from __future__ import annotations

from typing import Any

from stock_contracts.strategy_persona import (
    DIMENSION_LABELS,
    PERSONA_DIMENSIONS,
    TAG_CATALOG,
    classify_persona_period,
)

from stock_api.schemas import (
    PersonaDimensionOut,
    PersonaMissingOut,
    PersonaSampleOut,
    PersonaSummaryOut,
    PersonaTagOut,
)


def persona_tag_out(tag: dict[str, Any]) -> PersonaTagOut:
    """标签出参：旧快照无 negativity 时按目录兜底，避免历史数据丢失颜色语义。"""
    payload = dict(tag)
    if "negativity" not in payload:
        definition = TAG_CATALOG.get(payload.get("code", ""))
        payload["negativity"] = definition.negativity if definition is not None else 0.5
    return PersonaTagOut(**payload)


def persona_summary_out(row: dict[str, Any]) -> PersonaSummaryOut:
    sample = row["sample"] or {}
    dimension_map = row["dimensions"] or {}
    dimensions = [
        PersonaDimensionOut(
            dimension=dimension_map[key]["dimension"],
            # 读路径用当前目录文案，保证旧快照也能同步维度改名。
            label=DIMENSION_LABELS.get(key, dimension_map[key]["label"]),
            status=dimension_map[key]["status"],
            sample=dimension_map[key].get("sample") or {},
            main_tag=(
                persona_tag_out(dimension_map[key]["main_tag"])
                if dimension_map[key].get("main_tag")
                else None
            ),
            aux_tags=[persona_tag_out(tag) for tag in dimension_map[key].get("aux_tags") or []],
            evidence=dimension_map[key].get("evidence") or {},
        )
        for key in PERSONA_DIMENSIONS
        if key in dimension_map
    ]
    known_dimensions = set(PERSONA_DIMENSIONS)
    return PersonaSummaryOut(
        persona_id=row["persona_id"],
        period_start=row["period_start"],
        period_end=row["period_end"],
        status=row["status"],
        engine_version=row["engine_version"],
        features_version=row["features_version"],
        inputs_hash=row["inputs_hash"],
        sample=PersonaSampleOut(
            # 读路径按实际起止日期归一（不信任 DB 旧值；旧月/季→custom）。
            period_kind=classify_persona_period(row["period_start"], row["period_end"]),
            days=int(sample.get("days") or 0),
            entries=int(sample.get("entries") or 0),
            exits=int(sample.get("exits") or 0),
            rounds=int(sample.get("rounds") or 0),
            flags=int(sample.get("flags") or 0),
            rule_measurable=int(sample.get("rule_M") or 0),
            rule_data_coverage=int(sample.get("rule_data_coverage") or 0),
        ),
        dimensions=dimensions,
        tags=[
            persona_tag_out(tag)
            for tag in row["tags"] or []
            if tag.get("dimension") in known_dimensions
        ],
        missing=[
            PersonaMissingOut(code=item["code"], dimension=item.get("dimension"))
            for item in row["missing"] or []
            if item.get("dimension") is None or item.get("dimension") in known_dimensions
        ],
        computed_at=row["computed_at"],
    )


__all__ = ["persona_summary_out", "persona_tag_out"]
