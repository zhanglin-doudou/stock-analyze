"""解析器单测的计划构造：按 v2 别名目录生成 `MappingPlan`。

legacy 的 `parse_bill(mapping=...)` 已下线；需要指定列映射的测试用这里构造计划，
保持与 API 的 `saveImportMapping` 走同一套 `MappingItem/MappingPlan`。
"""

from __future__ import annotations

from typing import Any

from stock_contracts.import_fields import alias_options
from stock_ledger.parsers.huatai import ParsedBill, parse_bill_with_plan
from stock_ledger.parsers.mapping import MappingItem, MappingPlan, suggest_items
from stock_ledger.parsers.table import inspect_table


def plan_for(data: bytes, file_name: str, mapping: dict[str, str] | None = None) -> MappingPlan:
    """按表头生成计划；`mapping`（表头→字段）覆盖自动建议，同一字段只取首列。"""
    inspection = inspect_table(data, file_name)
    if mapping is None:
        items, unresolved = suggest_items(inspection.headers)
        return MappingPlan(
            header_row_index=inspection.header_row_index,
            items=tuple(items),
            ignored=tuple(unresolved),
        )
    items: list[MappingItem] = []
    ignored: list[str] = []
    used: set[str] = set()
    for index, header in enumerate(inspection.headers):
        field_name = mapping.get(header)
        key = inspection.keys[index]
        if field_name and field_name not in used:
            items.append(
                MappingItem(
                    column_key=key,
                    field=field_name,
                    options=alias_options(field_name, header),
                )
            )
            used.add(field_name)
        else:
            ignored.append(key)
    return MappingPlan(
        header_row_index=inspection.header_row_index,
        items=tuple(items),
        ignored=tuple(ignored),
    )


def parse_file(
    data: bytes,
    file_name: str,
    *,
    mapping: dict[str, str] | None = None,
    date_format: str | None,
    clock: Any,
    broker: str = "huatai",
) -> ParsedBill:
    return parse_bill_with_plan(
        data,
        file_name,
        plan=plan_for(data, file_name, mapping),
        date_format=date_format,
        clock=clock,
        broker=broker,
    )
