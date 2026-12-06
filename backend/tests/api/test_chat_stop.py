"""停止对话 / 在途并发闸门 API 验收（API-122 + CHAT_MAX_INFLIGHT + 取消落库 abort 可见）。"""

from __future__ import annotations

import asyncio
import json
import time
import uuid

import httpx
import pytest
from stock_contracts.chat.dto import LlmResult

pytestmark = pytest.mark.api


async def _session(client: httpx.AsyncClient, headers: dict[str, str]) -> dict:
    resp = await client.post("/api/v1/chat/sessions", headers=headers)
    assert resp.status_code in (200, 201), resp.text
    return resp.json()


class _BlockingProvider:
    """LLM 调用永久阻塞（直到 task.cancel() 中断），用于制造稳定的在途轮次。"""

    provider = "fake"
    model = "blocking-test"

    def __init__(self, gate: asyncio.Event) -> None:
        self._gate = gate

    async def complete(self, **_kwargs: object) -> LlmResult:
        return await self.complete_messages(**_kwargs)

    async def complete_messages(self, **_kwargs: object) -> LlmResult:
        await self._gate.wait()  # 永不置位：靠 stop 的 task.cancel() 中断
        raise RuntimeError("unreachable")


class _AlwaysRaiseProvider:
    provider = "fake"
    model = "raise-test"

    async def complete(self, **_kwargs: object) -> LlmResult:
        return await self.complete_messages(**_kwargs)

    async def complete_messages(self, **_kwargs: object) -> LlmResult:
        raise RuntimeError("boom")


async def _wait_inflight(app: object, user_id: uuid.UUID, timeout: float = 5.0) -> str | None:
    reg = app.state.sa.chat_inflight  # type: ignore[attr-defined]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        turns = reg._by_user.get(user_id)
        if turns:
            return next(iter(turns))
        await asyncio.sleep(0.02)
    return None


async def _consume_sse(
    client: httpx.AsyncClient, headers: dict[str, str], cid: str, message: str
) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    async with client.stream(
        "POST",
        f"/api/v1/chat/sessions/{cid}/messages",
        headers={**headers, "Accept": "text/event-stream"},
        json={"message": message},
    ) as resp:
        assert resp.status_code == 200, await resp.aread()
        name = ""
        async for line in resp.aiter_lines():
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                events.append((name, json.loads(line[6:])))
    return events


async def test_stop_unknown_returns_already_terminal(client: httpx.AsyncClient, user) -> None:
    """不存在的 turn 停止 → 200 already_terminal（不 404，不泄露存在性）。"""
    r = await client.post("/api/v1/chat/turns/trn_nope_12345/stop", headers=user.headers)
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "already_terminal", "already_terminal": True}


async def test_stop_completed_or_foreign_returns_already_terminal(
    client: httpx.AsyncClient, user, app, account_factory
) -> None:
    """已结束 turn、他人 turn 停止均 → 200 already_terminal（统一口径，无侧信道）。"""
    app.state.sa.settings.llm_provider = "none"
    conversation = await _session(client, user.headers)
    cid = conversation["conversation_id"]
    resp = await client.post(
        f"/api/v1/chat/sessions/{cid}/messages", headers=user.headers, json={"message": "hi"}
    )
    assert resp.status_code == 200, resp.text
    turn_id = resp.json()["turn_id"]

    r1 = await client.post(f"/api/v1/chat/turns/{turn_id}/stop", headers=user.headers)
    assert r1.status_code == 200, r1.text
    assert r1.json()["status"] == "already_terminal"

    other = await account_factory()
    r2 = await client.post(f"/api/v1/chat/turns/{turn_id}/stop", headers=other.headers)
    assert r2.status_code == 200, r2.text
    assert r2.json()["status"] == "already_terminal"


async def test_inflight_second_send_returns_429(client: httpx.AsyncClient, user, app) -> None:
    """首条在途时第二条 send → 429 CHAT_TURN_IN_PROGRESS + Retry-After，且不留孤儿回合。"""
    app.state.sa.settings.llm_provider = "none"
    conversation = await _session(client, user.headers)
    cid = conversation["conversation_id"]
    reg = app.state.sa.chat_inflight

    held = await reg.acquire(user.user_id, "trn_held_slot", 1)
    assert held is True
    try:
        resp = await client.post(
            f"/api/v1/chat/sessions/{cid}/messages", headers=user.headers, json={"message": "hi"}
        )
        assert resp.status_code == 429, resp.text
        body = resp.json()
        assert body["code"] == "CHAT_TURN_IN_PROGRESS"
        assert resp.headers.get("retry-after") == "5"

        # 429 时不应创建任何回合/消息
        conv = await client.get("/api/v1/chat/conversation", headers=user.headers)
        assert conv.json()["messages"] == []
    finally:
        await reg.release(user.user_id, "trn_held_slot")

    # 释放后再发成功
    ok = await client.post(
        f"/api/v1/chat/sessions/{cid}/messages", headers=user.headers, json={"message": "hi"}
    )
    assert ok.status_code == 200, ok.text


async def test_stop_cancels_inflight_and_persists_abort(
    client: httpx.AsyncClient, user, app
) -> None:
    """端到端：SSE 在途 → stop → 流以 turn.cancelled + done 收尾，turn 落库 abort，记录可见。"""
    gate = asyncio.Event()
    app.state.sa.settings.llm_provider = "auto"
    app.state.sa.llm = _BlockingProvider(gate)
    conversation = await _session(client, user.headers)
    cid = conversation["conversation_id"]

    send_task = asyncio.create_task(_consume_sse(client, user.headers, cid, "分析一下"))
    try:
        turn_id = await _wait_inflight(app, user.user_id)
        assert turn_id is not None, "turn 未进入在途（可能 acquire 未生效）"

        stop = await client.post(f"/api/v1/chat/turns/{turn_id}/stop", headers=user.headers)
        assert stop.status_code == 200, stop.text
        assert stop.json() == {"status": "cancelled", "already_terminal": False}

        events = await asyncio.wait_for(send_task, timeout=10)
    finally:
        if not send_task.done():
            send_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await send_task

    names = [name for name, _ in events]
    step_kinds = [data.get("kind") for name, data in events if name == "step"]
    assert "turn.cancelled" in step_kinds, (names, step_kinds)
    assert names[-1] == "done", names
    done = next(data for name, data in events if name == "done")
    assert done["message"]["status"] == "abort"
    assert done["message"]["answer"] == "用户已停止对话"

    # 槽位释放：再发成功
    app.state.sa.settings.llm_provider = "none"
    again = await client.post(
        f"/api/v1/chat/sessions/{cid}/messages", headers=user.headers, json={"message": "再发"}
    )
    assert again.status_code == 200, again.text

    # 问答记录可见：GET conversation 含该 abort 轮次的 assistant 消息
    conv = await client.get("/api/v1/chat/conversation", headers=user.headers)
    assistant = next(
        m for m in conv.json()["messages"] if m["turn_id"] == turn_id and m["role"] == "assistant"
    )
    assert assistant["status"] == "abort"
    assert assistant["content"] == "用户已停止对话"


async def test_turn_error_releases_inflight_slot(client: httpx.AsyncClient, user, app) -> None:
    """轮次执行异常也必须释放在途槽位，避免锁死后续对话。"""
    app.state.sa.settings.llm_provider = "auto"
    app.state.sa.llm = _AlwaysRaiseProvider()
    conversation = await _session(client, user.headers)
    cid = conversation["conversation_id"]

    resp = await client.post(
        f"/api/v1/chat/sessions/{cid}/messages", headers=user.headers, json={"message": "hi"}
    )
    assert resp.status_code == 503, resp.text

    # 槽位已释放：切回无 LLM 再发成功
    app.state.sa.settings.llm_provider = "none"
    ok = await client.post(
        f"/api/v1/chat/sessions/{cid}/messages", headers=user.headers, json={"message": "hi"}
    )
    assert ok.status_code == 200, ok.text
