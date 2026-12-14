"""报告模板 API 验收：API-125 GET / API-126 PUT / API-127 revert（2026-12-13 报告设计）。"""

from __future__ import annotations

import httpx
import pytest
from stock_contracts.reports import REPORT_TEMPLATE_MAX_CHARS

pytestmark = pytest.mark.api

_BASE = "/api/v1/report-templates"


async def _get(client: httpx.AsyncClient, headers: dict[str, str], report_type: str) -> dict:
    resp = await client.get(f"{_BASE}/{report_type}", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_report_template_get_default(client: httpx.AsyncClient, user) -> None:
    body = await _get(client, user.headers, "monthly")
    assert body["type"] == "monthly"
    assert body["is_default"] is True
    assert body["content"].strip()
    assert body["skill_hash"].startswith("sha256:")
    assert body["updated_at"] is None

    annual = await _get(client, user.headers, "annual")
    assert annual["type"] == "annual"
    assert annual["is_default"] is True


async def test_report_template_invalid_type(client: httpx.AsyncClient, user) -> None:
    resp = await client.get(f"{_BASE}/weekly", headers=user.headers)
    assert resp.status_code == 422, resp.text


async def test_report_template_put_and_conflict(client: httpx.AsyncClient, user) -> None:
    default = await _get(client, user.headers, "monthly")
    new_content = "# 我的月报\n\n先调用 load_report 对比 last_month。"

    saved_resp = await client.put(
        f"{_BASE}/monthly",
        headers={**user.headers, "If-Match": default["skill_hash"]},
        json={"content": new_content},
    )
    assert saved_resp.status_code == 200, saved_resp.text
    saved = saved_resp.json()
    assert saved["is_default"] is False
    assert saved["content"] == new_content
    assert saved["skill_hash"] != default["skill_hash"]
    assert saved["updated_at"] is not None

    # 再次 GET 返回用户副本
    current = await _get(client, user.headers, "monthly")
    assert current["is_default"] is False
    assert current["content"] == new_content

    # 过期 If-Match → 412 且不覆盖
    conflict = await client.put(
        f"{_BASE}/monthly",
        headers={**user.headers, "If-Match": default["skill_hash"]},
        json={"content": "覆盖尝试"},
    )
    assert conflict.status_code == 412, conflict.text
    assert conflict.json()["code"] == "REPORT_TEMPLATE_CONFLICT"
    assert (await _get(client, user.headers, "monthly"))["content"] == new_content


async def test_report_template_put_validation(client: httpx.AsyncClient, user) -> None:
    current = await _get(client, user.headers, "annual")

    missing = await client.put(f"{_BASE}/annual", headers=user.headers, json={"content": "x"})
    assert missing.status_code == 422, missing.text

    overlong = await client.put(
        f"{_BASE}/annual",
        headers={**user.headers, "If-Match": current["skill_hash"]},
        json={"content": "a" * (REPORT_TEMPLATE_MAX_CHARS + 1)},
    )
    assert overlong.status_code == 422, overlong.text

    blank = await client.put(
        f"{_BASE}/annual",
        headers={**user.headers, "If-Match": current["skill_hash"]},
        json={"content": "   "},
    )
    assert blank.status_code == 422, blank.text


async def test_report_template_revert(client: httpx.AsyncClient, user) -> None:
    default = await _get(client, user.headers, "monthly")
    await client.put(
        f"{_BASE}/monthly",
        headers={**user.headers, "If-Match": default["skill_hash"]},
        json={"content": "# 临时模板\n\n调用 load_report。"},
    )

    reverted = await client.post(f"{_BASE}/monthly/revert", headers=user.headers)
    assert reverted.status_code == 200, reverted.text
    body = reverted.json()
    assert body["is_default"] is True
    assert body["content"] == default["content"]
    assert body["skill_hash"] == default["skill_hash"]

    # 幂等：重复 revert 仍 200
    again = await client.post(f"{_BASE}/monthly/revert", headers=user.headers)
    assert again.status_code == 200, again.text
    assert again.json()["is_default"] is True


async def test_report_template_admin_forbidden(client: httpx.AsyncClient, admin) -> None:
    resp = await client.get(f"{_BASE}/monthly", headers=admin.headers)
    assert resp.status_code == 403
    assert resp.json()["code"] == "ADMIN_CANNOT_READ_TRADES"


async def test_report_template_isolated_between_users(
    client: httpx.AsyncClient, user, account_factory
) -> None:
    other = await account_factory()
    default = await _get(client, user.headers, "monthly")
    await client.put(
        f"{_BASE}/monthly",
        headers={**user.headers, "If-Match": default["skill_hash"]},
        json={"content": "# 用户A的私房模板"},
    )

    other_view = await _get(client, other.headers, "monthly")
    assert other_view["is_default"] is True
    assert other_view["content"] == default["content"]


async def test_report_template_requires_auth(client: httpx.AsyncClient) -> None:
    resp = await client.get(f"{_BASE}/monthly")
    assert resp.status_code == 401
