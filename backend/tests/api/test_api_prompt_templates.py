"""通用提示词模板 API 验收：API-125 GET / API-126 PUT / API-127 revert（2026-12-28 通用化）。"""

from __future__ import annotations

import hashlib

import httpx
import pytest
from stock_contracts.prompts import (
    PERSONA_COMMENT_DEFAULT_USER_PROMPT,
    PERSONA_COMMENT_PLACEHOLDERS,
    PERSONA_COMMENT_SYSTEM_PROMPT,
    PERSONA_PROMPT_MAX_CHARS,
)
from stock_contracts.reports import REPORT_TEMPLATE_MAX_CHARS

pytestmark = pytest.mark.api

_BASE = "/api/v1/prompt-templates"
_PERSONA_HASH = "sha256:494054b833fc81c0ef16a994995a46b96ad0da15cda8f8ae5b5330a5c1cecf4e"


async def _get(client: httpx.AsyncClient, headers: dict[str, str], path: str) -> dict:
    resp = await client.get(f"{_BASE}/{path}", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_report_prompt_template_get_default(client: httpx.AsyncClient, user) -> None:
    body = await _get(client, user.headers, "report/monthly")
    assert body["purpose"] == "report"
    assert body["template_key"] == "monthly"
    assert body["is_default"] is True
    assert body["content"] == body["default_content"]
    assert body["content"].strip()
    assert body["content_hash"].startswith("sha256:")
    assert (
        body["content_hash"]
        == "sha256:" + hashlib.sha256(body["content"].encode("utf-8")).hexdigest()
    )
    assert body["variables"] == []
    assert body["system_prompt"] is None
    assert body["max_length"] == REPORT_TEMPLATE_MAX_CHARS
    assert body["updated_at"] is None

    annual = await _get(client, user.headers, "report/annual")
    assert annual["purpose"] == "report"
    assert annual["template_key"] == "annual"
    assert annual["is_default"] is True


async def test_persona_comment_prompt_template_get_default(client: httpx.AsyncClient, user) -> None:
    body = await _get(client, user.headers, "persona/comment")
    assert body["purpose"] == "persona"
    assert body["template_key"] == "comment"
    assert body["is_default"] is True
    assert body["content"] == PERSONA_COMMENT_DEFAULT_USER_PROMPT
    assert body["default_content"] == PERSONA_COMMENT_DEFAULT_USER_PROMPT
    assert body["content_hash"] == _PERSONA_HASH
    assert body["variables"] == list(PERSONA_COMMENT_PLACEHOLDERS)
    assert body["system_prompt"] == PERSONA_COMMENT_SYSTEM_PROMPT
    assert body["max_length"] == PERSONA_PROMPT_MAX_CHARS
    assert body["updated_at"] is None


@pytest.mark.parametrize(
    "path",
    ["report/weekly", "persona/monthly", "review/comment", "unknown/comment"],
)
async def test_prompt_template_invalid_combo(client: httpx.AsyncClient, user, path: str) -> None:
    resp = await client.get(f"{_BASE}/{path}", headers=user.headers)
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "VALIDATION_ERROR"


async def test_prompt_template_put_and_conflict(client: httpx.AsyncClient, user) -> None:
    default = await _get(client, user.headers, "report/monthly")
    new_content = "# 我的月报\n\n先调用 load_report 对比 last_month。"

    saved_resp = await client.put(
        f"{_BASE}/report/monthly",
        headers={**user.headers, "If-Match": default["content_hash"]},
        json={"content": new_content},
    )
    assert saved_resp.status_code == 200, saved_resp.text
    saved = saved_resp.json()
    assert saved["is_default"] is False
    assert saved["content"] == new_content
    assert saved["default_content"] == default["default_content"]
    assert saved["content_hash"] != default["content_hash"]
    assert saved["updated_at"] is not None

    current = await _get(client, user.headers, "report/monthly")
    assert current["is_default"] is False
    assert current["content"] == new_content

    # 过期 If-Match → 412 且不覆盖
    conflict = await client.put(
        f"{_BASE}/report/monthly",
        headers={**user.headers, "If-Match": default["content_hash"]},
        json={"content": "覆盖尝试"},
    )
    assert conflict.status_code == 412, conflict.text
    assert conflict.json()["code"] == "PROMPT_TEMPLATE_CONFLICT"
    assert (await _get(client, user.headers, "report/monthly"))["content"] == new_content


async def test_prompt_template_put_validation(client: httpx.AsyncClient, user) -> None:
    current = await _get(client, user.headers, "report/annual")

    missing = await client.put(
        f"{_BASE}/report/annual", headers=user.headers, json={"content": "x"}
    )
    assert missing.status_code == 422, missing.text

    overlong = await client.put(
        f"{_BASE}/report/annual",
        headers={**user.headers, "If-Match": current["content_hash"]},
        json={"content": "a" * (REPORT_TEMPLATE_MAX_CHARS + 1)},
    )
    assert overlong.status_code == 422, overlong.text

    blank = await client.put(
        f"{_BASE}/report/annual",
        headers={**user.headers, "If-Match": current["content_hash"]},
        json={"content": "   "},
    )
    assert blank.status_code == 422, blank.text

    # persona 校验：超长 / 未知占位符 / 缺上下文占位符 / 未闭合
    persona = await _get(client, user.headers, "persona/comment")
    for bad in (
        "x" * (PERSONA_PROMPT_MAX_CHARS + 1),
        "{{period}}{{foo}}",
        "只用期间 {{period}}",
        "未闭合 {{tags",
    ):
        resp = await client.put(
            f"{_BASE}/persona/comment",
            headers={**user.headers, "If-Match": persona["content_hash"]},
            json={"content": bad},
        )
        assert resp.status_code == 422, f"{bad!r}: {resp.text}"

    # 带空格的占位符合法；保存后 persona hash 更新
    ok = await client.put(
        f"{_BASE}/persona/comment",
        headers={**user.headers, "If-Match": persona["content_hash"]},
        json={"content": "自定义：{{ tags }} / {{ sample }}"},
    )
    assert ok.status_code == 200, ok.text
    assert (
        ok.json()["content_hash"]
        == "sha256:" + hashlib.sha256("自定义：{{ tags }} / {{ sample }}".encode()).hexdigest()
    )


async def test_prompt_template_revert(client: httpx.AsyncClient, user) -> None:
    default = await _get(client, user.headers, "persona/comment")
    put_resp = await client.put(
        f"{_BASE}/persona/comment",
        headers={**user.headers, "If-Match": default["content_hash"]},
        json={"content": "# 自定义\n{{tags}} {{result}}"},  # 非法占位符
    )
    assert put_resp.status_code == 422
    put_resp = await client.put(
        f"{_BASE}/persona/comment",
        headers={**user.headers, "If-Match": default["content_hash"]},
        json={"content": "自定义短评：{{tags}} {{sample}}"},
    )
    assert put_resp.status_code == 200, put_resp.text

    reverted = await client.post(f"{_BASE}/persona/comment/revert", headers=user.headers)
    assert reverted.status_code == 200, reverted.text
    body = reverted.json()
    assert body["is_default"] is True
    assert body["content"] == default["content"] == PERSONA_COMMENT_DEFAULT_USER_PROMPT
    assert body["content_hash"] == default["content_hash"] == _PERSONA_HASH
    assert body["system_prompt"] == PERSONA_COMMENT_SYSTEM_PROMPT

    # 幂等：重复 revert 仍 200
    again = await client.post(f"{_BASE}/persona/comment/revert", headers=user.headers)
    assert again.status_code == 200, again.text
    assert again.json()["is_default"] is True


async def test_prompt_template_admin_forbidden(client: httpx.AsyncClient, admin) -> None:
    for method, path in (
        ("get", "report/monthly"),
        ("put", "persona/comment"),
        ("post", "persona/comment/revert"),
    ):
        if method == "get":
            resp = await client.get(f"{_BASE}/{path}", headers=admin.headers)
        elif method == "put":
            resp = await client.put(
                f"{_BASE}/{path}",
                headers={**admin.headers, "If-Match": _PERSONA_HASH},
                json={"content": "自定义：{{tags}}"},
            )
        else:
            resp = await client.post(f"{_BASE}/{path}", headers=admin.headers)
        assert resp.status_code == 403, f"{method} {path}: {resp.text}"
        assert resp.json()["code"] == "ADMIN_CANNOT_READ_TRADES"


async def test_prompt_template_isolated_between_users(
    client: httpx.AsyncClient, user, account_factory
) -> None:
    other = await account_factory()
    default = await _get(client, user.headers, "persona/comment")
    await client.put(
        f"{_BASE}/persona/comment",
        headers={**user.headers, "If-Match": default["content_hash"]},
        json={"content": "# 用户A的私房提示词 {{tags}}"},
    )

    other_view = await _get(client, other.headers, "persona/comment")
    assert other_view["is_default"] is True
    assert other_view["content"] == default["content"]

    # report 与 persona 行互不影响
    monthly = await _get(client, user.headers, "report/monthly")
    assert monthly["is_default"] is True

    # B 用自己的默认 hash 可以正常保存，不受 A 覆盖影响
    saved = await client.put(
        f"{_BASE}/persona/comment",
        headers={**other.headers, "If-Match": other_view["content_hash"]},
        json={"content": "用户B 的提示词 {{sample}}"},
    )
    assert saved.status_code == 200, saved.text
    assert (await _get(client, user.headers, "persona/comment"))["content"] == (
        "# 用户A的私房提示词 {{tags}}"
    )


async def test_old_report_template_paths_removed(client: httpx.AsyncClient, user) -> None:
    resp = await client.get("/api/v1/report-templates/monthly", headers=user.headers)
    assert resp.status_code in (404, 405), resp.text
    resp = await client.get("/api/v1/persona/comment-prompt", headers=user.headers)
    assert resp.status_code in (404, 405), resp.text


async def test_prompt_template_requires_auth(client: httpx.AsyncClient) -> None:
    resp = await client.get(f"{_BASE}/report/monthly")
    assert resp.status_code == 401
