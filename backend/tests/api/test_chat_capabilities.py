"""API-120 能力发现目录验收（capacity discovery）。"""

from __future__ import annotations

import httpx
import pytest

pytestmark = pytest.mark.api

_PATH = "/api/v1/chat/capabilities"


async def test_capabilities_happy_and_suggestions_source(client: httpx.AsyncClient, user) -> None:
    resp = await client.get(_PATH, headers=user.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["suggestions"], "建议提问不能为空（空态 chips 与面板同源）"
    assert isinstance(body["limits"]["can_advice"], bool)
    assert body["limits"]["can_advice"] is False
    assert body["limits"]["advice_note"]

    domains = body["domains"]
    assert domains, "能力目录至少一个分组"
    codes = {domain["code"] for domain in domains}
    assert {"portfolio", "risk", "behavior", "data", "advice"} <= codes

    for domain in domains:
        for intent in domain["intents"]:
            assert intent["code"] and intent["label"] and intent["definition"]
            assert intent["examples"], f"意图 {intent['code']} 缺少示例问法"
            if intent["code"] == "advice":
                assert intent["available"] is False

    # 每个建议问法必须能在某个意图示例里找到（同源、点击即命中）。
    all_examples = {
        example
        for domain in domains
        for intent in domain["intents"]
        for example in intent["examples"]
    }
    for suggestion in body["suggestions"]:
        assert suggestion in all_examples, suggestion


async def test_capabilities_tools_have_contract(client: httpx.AsyncClient, user) -> None:
    resp = await client.get(_PATH, headers=user.headers)
    assert resp.status_code == 200, resp.text
    tools = resp.json()["tools"]
    tool_ids = {tool["tool_id"] for tool in tools}
    # 2026-12-15：板块/归因工具临时下线，不再出现在能力目录。
    # 2026-12-22：帮助文档检索 docs_search 已启用（T-HC-06），出现在能力目录。
    assert "builtin.sector_exposure" not in tool_ids
    assert "builtin.attribution_summary" not in tool_ids
    assert "builtin.docs_search" in tool_ids
    assert "builtin.benchmark_summary" in tool_ids
    assert len(tools) == 13
    for tool in tools:
        assert tool["tool_id"].startswith("builtin.")
        assert tool["title"] and tool["answers"]
        assert tool["user_examples"], f"{tool['tool_id']} 缺少示例问法"
        assert tool["source"] == "builtin"
        assert tool["trust"] == "local"
        assert tool["available"] is True


async def test_capabilities_admin_forbidden(client: httpx.AsyncClient, admin) -> None:
    resp = await client.get(_PATH, headers=admin.headers)
    assert resp.status_code == 403
    assert resp.json()["code"] == "ADMIN_CANNOT_READ_TRADES"


async def test_capabilities_requires_auth(client: httpx.AsyncClient) -> None:
    resp = await client.get(_PATH)
    assert resp.status_code == 401
