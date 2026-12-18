"""停止对话 / 在途并发闸门 API 验收（API-122 + CHAT_MAX_INFLIGHT；停止=暂停可恢复）。"""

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


class _ScriptProvider:
    """按调用次序返回脚本内容：第 1 次澄清、第 2 次理解、之后回答。"""

    provider = "fake"
    model = "script-test"

    def __init__(self, contents: list[str]) -> None:
        self._contents = contents
        self.calls = 0

    async def complete(self, **kwargs: object) -> LlmResult:
        return await self.complete_messages(**kwargs)

    async def complete_messages(self, **_kwargs: object) -> LlmResult:
        index = min(self.calls, len(self._contents) - 1)
        self.calls += 1
        return LlmResult(
            content=self._contents[index],
            provider=self.provider,
            model=self.model,
            prompt_tokens=1,
            completion_tokens=1,
        )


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


async def test_stop_cancels_inflight_and_marks_paused(client: httpx.AsyncClient, user, app) -> None:
    """端到端：SSE 在途 → stop（=暂停）→ 流以 turn.paused + done 收尾，turn 落库 paused。"""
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
        assert stop.json() == {"status": "paused", "already_terminal": False}

        events = await asyncio.wait_for(send_task, timeout=10)
    finally:
        if not send_task.done():
            send_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await send_task

    names = [name for name, _ in events]
    step_kinds = [data.get("kind") for name, data in events if name == "step"]
    assert "turn.paused" in step_kinds, (names, step_kinds)
    assert names[-1] == "done", names
    done = next(data for name, data in events if name == "done")
    assert done["message"]["status"] == "paused"

    # 暂停不落终结消息；待处理轮次以 paused 透出，供前端「继续」
    conv = await client.get("/api/v1/chat/conversation", headers=user.headers)
    body = conv.json()
    assert not any(m["turn_id"] == turn_id and m["role"] == "assistant" for m in body["messages"])
    assert body["pending_turn"] is not None
    assert body["pending_turn"]["turn_id"] == turn_id
    assert body["pending_turn"]["status"] == "paused"

    # 槽位释放：再发成功；同时按新规则，新 turn 开启会把旧 pending turn 终结为 abort
    app.state.sa.settings.llm_provider = "none"
    again = await client.post(
        f"/api/v1/chat/sessions/{cid}/messages", headers=user.headers, json={"message": "再发"}
    )
    assert again.status_code == 200, again.text

    body2 = (await client.get("/api/v1/chat/conversation", headers=user.headers)).json()
    assert body2["pending_turn"] is None, "新 turn 开启后旧 pending turn 必须被终结"
    # 旧轮次不可再恢复
    resumed = await client.post(f"/api/v1/chat/turns/{turn_id}/resume", headers=user.headers)
    assert resumed.status_code == 409, resumed.text
    assert resumed.json()["code"] == "CHAT_TURN_NOT_RESUMABLE"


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


async def _consume_resume_sse(
    client: httpx.AsyncClient, headers: dict[str, str], turn_id: str, from_seq: int = 0
) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    async with client.stream(
        "POST",
        f"/api/v1/chat/turns/{turn_id}/resume?from_seq={from_seq}",
        headers={**headers, "Accept": "text/event-stream"},
    ) as resp:
        assert resp.status_code == 200, await resp.aread()
        name = ""
        async for line in resp.aiter_lines():
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                events.append((name, json.loads(line[6:])))
    return events


async def test_pause_then_resume_from_checkpoint(
    client: httpx.AsyncClient, user, app, settings
) -> None:
    """启用 checkpointer：停止=暂停 → resume 从断点续跑并落库 assistant 消息。"""
    from stock_platform.chat_checkpointer import ChatCheckpointer

    checkpointer = ChatCheckpointer(settings.checkpointer_dsn())
    app.state.sa.chat_checkpointer = checkpointer
    try:
        gate = asyncio.Event()
        app.state.sa.settings.llm_provider = "auto"
        app.state.sa.llm = _BlockingProvider(gate)
        conversation = await _session(client, user.headers)
        cid = conversation["conversation_id"]

        send_task = asyncio.create_task(_consume_sse(client, user.headers, cid, "分析一下"))
        try:
            turn_id = await _wait_inflight(app, user.user_id)
            assert turn_id is not None
            stop = await client.post(f"/api/v1/chat/turns/{turn_id}/stop", headers=user.headers)
            assert stop.status_code == 200, stop.text
            first = await asyncio.wait_for(send_task, timeout=10)
        finally:
            if not send_task.done():
                send_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await send_task

        done = next(data for name, data in first if name == "done")
        assert done["message"]["status"] == "paused"

        # 恢复前切到确定性模板路径（不调 LLM），从 checkpoint 续跑
        app.state.sa.settings.llm_provider = "none"
        resumed = await _consume_resume_sse(client, user.headers, turn_id)
        names = [name for name, _ in resumed]
        assert names[0] == "meta" and names[-1] == "done", names
        resumed_done = next(data for name, data in resumed if name == "done")
        assert resumed_done["message"]["status"] in {"ok", "degraded"}, resumed_done

        conv = await client.get("/api/v1/chat/conversation", headers=user.headers)
        body = conv.json()
        assistant = next(
            m for m in body["messages"] if m["turn_id"] == turn_id and m["role"] == "assistant"
        )
        assert assistant["status"] in {"ok", "degraded"}
        assert body["pending_turn"] is None
    finally:
        app.state.sa.chat_checkpointer = None
        await checkpointer.stop()


async def test_resume_foreign_turn_returns_404(client: httpx.AsyncClient, user, app) -> None:
    """恢复他人/不存在的轮次一律 404（不泄露存在性）。"""
    resp = await client.post("/api/v1/chat/turns/trn_does_not_exist/resume", headers=user.headers)
    assert resp.status_code == 404, resp.text
    assert resp.json()["code"] == "NOT_FOUND"


async def _consume_clarify_sse(
    client: httpx.AsyncClient, headers: dict[str, str], turn_id: str, answer_text: str
) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    async with client.stream(
        "POST",
        f"/api/v1/chat/turns/{turn_id}/clarify",
        headers={**headers, "Accept": "text/event-stream"},
        json={"answer_text": answer_text},
    ) as resp:
        assert resp.status_code == 200, await resp.aread()
        name = ""
        async for line in resp.aiter_lines():
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                events.append((name, json.loads(line[6:])))
    return events


async def test_clarify_interrupt_then_resume(
    client: httpx.AsyncClient, user, app, settings
) -> None:
    """澄清挂起：understand 触发 clarify → interrupt → awaiting_input → clarify 续跑到终态。"""
    from stock_platform.chat_checkpointer import ChatCheckpointer

    checkpointer = ChatCheckpointer(settings.checkpointer_dsn())
    app.state.sa.chat_checkpointer = checkpointer
    try:
        app.state.sa.settings.llm_provider = "auto"
        app.state.sa.llm = _ScriptProvider(
            [
                json.dumps(
                    {
                        "intents": ["portfolio"],
                        "confidence": 0.4,
                        "period": None,
                        "entities": [],
                        "resolved_query": "帮我看看",
                        "needs_clarification": True,
                        "clarification": "你问的是哪个时间范围？",
                        "constraints": {},
                        "capability_hints": [],
                        "ambiguities": [
                            {
                                "field": "period",
                                "question": "时间范围？",
                                "options": ["本月", "今年"],
                            }
                        ],
                        "plan": {
                            "action": "clarify",
                            "clarification": "你问的是哪个时间范围？",
                            "reason": "缺时间范围",
                        },
                    }
                ),
                json.dumps(
                    {
                        "intents": ["portfolio"],
                        "confidence": 0.9,
                        "period": {"kind": "month", "value": "2026-11", "label": "本月"},
                        "entities": [],
                        "resolved_query": "帮我看看（补充：本月）",
                        "needs_clarification": False,
                        "constraints": {},
                        "capability_hints": [],
                        "plan": {
                            "action": "call",
                            "tool_calls": [
                                {"tool_id": "builtin.assets_query", "args": {"period": "2026-11"}},
                                {"tool_id": "builtin.portfolio_snapshot", "args": {}},
                            ],
                            "answer": None,
                            "needs_clarification": False,
                            "clarification": None,
                            "reason": "资产与概览",
                        },
                    }
                ),
                json.dumps(
                    {
                        "answer_markdown": "本月组合整体平稳。",
                        "claims": [],
                        "used_citations": [],
                        "confidence": "medium",
                        "followups": [],
                    }
                ),
            ]
        )
        conversation = await _session(client, user.headers)
        cid = conversation["conversation_id"]

        events = await _consume_sse(client, user.headers, cid, "帮我看看")
        done = next(data for name, data in events if name == "done")
        assert done["message"]["status"] == "awaiting_input", done
        assert done["message"]["pending_prompt"]["question"], done

        body = (await client.get("/api/v1/chat/conversation", headers=user.headers)).json()
        assert body["pending_turn"] is not None
        assert body["pending_turn"]["status"] == "awaiting_input"
        turn_id = body["pending_turn"]["turn_id"]

        resumed = await _consume_clarify_sse(client, user.headers, turn_id, "本月")
        resumed_done = next(data for name, data in resumed if name == "done")
        assert resumed_done["message"]["status"] in {"ok", "degraded", "abort"}

        body2 = (await client.get("/api/v1/chat/conversation", headers=user.headers)).json()
        assert body2["pending_turn"] is None
        assert any(m["turn_id"] == turn_id and m["role"] == "assistant" for m in body2["messages"])
    finally:
        app.state.sa.chat_checkpointer = None
        await checkpointer.stop()


async def test_new_message_aborts_awaiting_input_turn(
    client: httpx.AsyncClient, user, app, settings
) -> None:
    """awaiting_input 旧轮次：用户不答澄清、改发新问题 → 旧轮次置 abort，不可再 clarify。"""
    from stock_platform.chat_checkpointer import ChatCheckpointer

    checkpointer = ChatCheckpointer(settings.checkpointer_dsn())
    app.state.sa.chat_checkpointer = checkpointer
    try:
        app.state.sa.settings.llm_provider = "auto"
        app.state.sa.llm = _ScriptProvider(
            [
                json.dumps(
                    {
                        "intents": ["portfolio"],
                        "confidence": 0.4,
                        "period": None,
                        "entities": [],
                        "resolved_query": "帮我看看",
                        "needs_clarification": True,
                        "clarification": "你问的是哪个时间范围？",
                        "constraints": {},
                        "capability_hints": [],
                        "plan": {
                            "action": "clarify",
                            "clarification": "你问的是哪个时间范围？",
                            "reason": "缺时间范围",
                        },
                    }
                )
            ]
        )
        conversation = await _session(client, user.headers)
        cid = conversation["conversation_id"]

        events = await _consume_sse(client, user.headers, cid, "帮我看看")
        done = next(data for name, data in events if name == "done")
        assert done["message"]["status"] == "awaiting_input", done
        body = (await client.get("/api/v1/chat/conversation", headers=user.headers)).json()
        turn_id = body["pending_turn"]["turn_id"]

        # 用户不答澄清，改发新问题：旧轮次必须被终结为 abort
        app.state.sa.settings.llm_provider = "none"
        again = await client.post(
            f"/api/v1/chat/sessions/{cid}/messages",
            headers=user.headers,
            json={"message": "本月收益如何"},
        )
        assert again.status_code == 200, again.text

        body2 = (await client.get("/api/v1/chat/conversation", headers=user.headers)).json()
        assert body2["pending_turn"] is None
        clar = await client.post(
            f"/api/v1/chat/turns/{turn_id}/clarify",
            headers=user.headers,
            json={"answer_text": "本月"},
        )
        assert clar.status_code == 409, clar.text
        assert clar.json()["code"] == "CHAT_TURN_NOT_RESUMABLE"
    finally:
        app.state.sa.chat_checkpointer = None
        await checkpointer.stop()
