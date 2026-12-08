"""导入 v2 流程的测试辅助：把一次预览推进到 `stage=ready`。

legacy 单步流程已下线，API 测试不再能「上传后直接提交」。这里按前端同样的顺序
完成映射确认与类型确认，避免每个测试文件各写一遍请求编排。
"""

from __future__ import annotations

from typing import Any

XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


async def complete_preview(
    client: Any,
    api_prefix: str,
    headers: dict[str, str],
    preview: dict[str, Any],
    *,
    categories: dict[str, str] | None = None,
) -> dict[str, Any]:
    """把预览推进到 ready：先保存建议映射，再确认全部账单类型。

    `categories` 可按 type_key 覆盖分类；未给出的类型优先用推荐分类，否则归为
    `other`（测试只关心是否可提交）。
    """
    body = preview
    if body["stage"] == "mapping":
        items = [
            {
                "column_key": column["key"],
                "target_field": column["suggested_field"],
                "options": dict(column.get("suggested_options") or {}),
            }
            for column in body["columns"]
            if column.get("key") and column.get("suggested_field")
        ]
        unmapped_named = [
            column["key"]
            for column in body["columns"]
            if column.get("key") and column.get("name") and not column.get("suggested_field")
        ]
        response = await client.put(
            f"{api_prefix}/imports/previews/{body['preview_id']}/mapping",
            headers={**headers, "If-Match": f'"{body["mapping_version"]}"'},
            json={
                "mapping_version": body["mapping_version"],
                "items": items,
                "ignored": unmapped_named,
                "acknowledge_unmapped": bool(unmapped_named),
                "date_format": body.get("date_format"),
                "broker": body.get("broker"),
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()

    if body["stage"] == "types":
        overrides = categories or {}
        response = await client.put(
            f"{api_prefix}/imports/previews/{body['preview_id']}/types",
            headers={**headers, "If-Match": f'"{body["mapping_version"]}"'},
            json={
                "mapping_version": body["mapping_version"],
                "resolutions": [
                    {
                        "type_key": item["type_key"],
                        "discard": False,
                        "category": overrides.get(item["type_key"])
                        or item.get("category")
                        or item.get("suggested_category")
                        or "other",
                    }
                    for item in body["types"]
                ],
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()

    assert body["stage"] == "ready", body
    return body
