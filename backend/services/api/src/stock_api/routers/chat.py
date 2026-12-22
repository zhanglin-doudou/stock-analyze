"""智能分析助手端点（API-077/078/112~115）。

单会话：一个用户只有一条 `chat_conversation`；工具/LLM 调用由 ChatRuntime
在 graph 结束后短事务落库，消息/轮次在请求事务内提交。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
from collections.abc import AsyncIterator
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import StreamingResponse
from stock_contracts.chat.catalog import render_capability_catalog
from stock_contracts.chat.enums import ChatStatus, ToolName
from stock_contracts.chat.tokens import estimate_json_tokens, estimate_tokens
from stock_contracts.errors import ApiError, ErrorCode
from stock_delivery.chat.graph import build_graph
from stock_delivery.chat.runtime import ChatRuntime, TurnCancelledError, to_jsonable
from stock_delivery.chat.tools import ToolExecutor, ToolRegistry
from stock_platform import audit
from stock_platform.ids import new_id
from stock_platform.obs import current_request_id
from stock_platform.repositories.chat import ChatRepository
from stock_platform.repositories.users import UserSettingRepository
from stock_platform.tenant import TenantContext
from stock_review.application.chat.facade import ChatQueryFacade
from stock_review.application.chat.metric_catalog import build_metric_catalog
from stock_review.application.chat.provider import BUILTIN_SPECS, BuiltinToolProvider

from stock_api.deps import get_state, get_tenant
from stock_api.routing import StrictQueryRoute
from stock_api.schemas import (
    ChatCapabilitiesOut,
    ChatCitationOut,
    ChatClaimOut,
    ChatClarifyIn,
    ChatContextUsageOut,
    ChatConversationOut,
    ChatEventsOut,
    ChatHistoryMessageOut,
    ChatMessageIn,
    ChatMessageOut,
    ChatPendingTurnOut,
    ChatReplayIn,
    ChatReplayOut,
    ChatSessionOut,
    ChatStopOut,
    ChatTimelineEventOut,
    ChatTimelineSummaryOut,
    ChatTraceOut,
)

router = APIRouter(tags=["chat"], route_class=StrictQueryRoute)


@router.post("/chat/sessions", response_model=ChatSessionOut, operation_id="createChatSession")
async def create_session(
    request: Request,
    response: Response,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> ChatSessionOut:
    """API-077：确保当前用户单会话存在（首次 201，已存在 200）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        repo = ChatRepository(session)
        conversation, created = await repo.get_or_create_conversation(
            user_id, window_turns=state.settings.llm_history_turns
        )
    response.status_code = 201 if created else 200
    return ChatSessionOut(
        conversation_id=str(conversation["id"]),
        created=created,
        title=str(conversation["title"]),
        window_turns=int(conversation["window_turns"]),
    )


@router.get(
    "/chat/capabilities",
    response_model=ChatCapabilitiesOut,
    operation_id="getChatCapabilities",
)
async def get_capabilities(
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> ChatCapabilitiesOut:
    """API-120：能力目录（domains/intents/tools/limits/suggestions，只读、部署级静态）。"""
    ctx.forbid_admin_trades()
    ctx.require_user()
    payload = render_capability_catalog(BUILTIN_SPECS, external_tools_enabled=False)
    return ChatCapabilitiesOut.model_validate(payload)


@router.post(
    "/chat/sessions/{session_id}/messages",
    response_model=ChatMessageOut,
    operation_id="sendChatMessage",
)
async def send_message(
    session_id: str,
    payload: ChatMessageIn,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ChatMessageOut | StreamingResponse:
    """API-078：发消息；工具/LLM 过程落库。

    `Accept: text/event-stream` 时返回 SSE（meta/delta/done）；默认仍返回 JSON，
    供回放、测试和旧客户端使用。
    """
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    state = get_state(request)
    question = payload.message.strip()
    if not question:
        raise ApiError(ErrorCode.MESSAGE_TOO_LONG, detail="消息不能为空")

    async with state.db.session(user_id=user_id, begin=True) as session:
        repo = ChatRepository(session)
        conversation = await repo.get_conversation(user_id, for_update=True)
        if conversation is None or str(conversation["id"]) != session_id:
            raise ApiError(ErrorCode.NOT_FOUND, detail="对话不存在")

        allowed, retry_after = await state.limiter.hit(
            session,
            f"chat:{user_id}",
            limit=state.settings.chat_rpm,
            window_seconds=60,
        )
        if not allowed:
            raise ApiError(
                ErrorCode.RATE_LIMITED,
                detail="对话请求过于频繁",
                headers={"Retry-After": str(retry_after)},
            )
        daily_ok, daily_retry = await state.limiter.hit(
            session,
            f"chat-day:{user_id}",
            limit=state.settings.chat_daily_turns,
            window_seconds=86400,
        )
        if not daily_ok:
            raise ApiError(
                ErrorCode.QUOTA_EXCEEDED,
                detail="今日对话次数已达上限",
                headers={"Retry-After": str(daily_retry)},
            )

        request_hash = hashlib.sha256(
            json.dumps(
                {
                    "message": question,
                    "context": payload.context.model_dump() if payload.context else None,
                },
                sort_keys=True,
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()
        cached = None
        if idempotency_key:
            if not 16 <= len(idempotency_key) <= 128:
                raise ApiError(ErrorCode.VALIDATION_ERROR, detail="Idempotency-Key 长度非法")
            cached = await state.idempotency.begin(
                session,
                user_id=user_id,
                endpoint="chat.message",
                key=idempotency_key,
                request_hash=request_hash,
            )
            if cached is not None:
                body = state.idempotency.payload_of(cached) or {}
                cached_result = ChatMessageOut.model_validate(body)
                return _stream_or_json(cached_result, request)

        # 在途并发闸门（单进程内）：先生成 turn_id 占位，建回合与执行共用同一 id，
        # 避免 429 时留下孤儿回合。预检阶段抛错会在下面 except 里释放槽位。
        turn_id = new_id("trn")
        acquired = await state.chat_inflight.acquire(
            user_id, turn_id, state.settings.chat_max_inflight
        )
        if not acquired:
            raise ApiError(
                ErrorCode.CHAT_TURN_IN_PROGRESS,
                detail="已有对话在进行中，请稍后再试",
                headers={"Retry-After": "5"},
            )
        cancel_event = state.chat_inflight.cancel_event(turn_id)
        try:
            # 规则（2026-12-07）：开启新 turn 即放弃未完成的旧 turn。
            # 旧 turn 处于 paused / awaiting_input 时置为 abort（终结态），不可再
            # resume / clarify；仍在 running 的旧 turn 已被上面的在途闸门拦截（429）。
            previous = await repo.latest_pending_turn(user_id, str(conversation["id"]))
            if previous is not None:
                await repo.update_turn(
                    user_id,
                    str(previous["id"]),
                    status=ChatStatus.ABORT.value,
                    pending_prompt=None,
                )
                # 旧轮次未跑到 persist 就被终结，补一条 assistant 消息，
                # 否则它在问答历史里只剩提问（与澄清占位同源问题）。
                was_clarifying = previous.get("status") == ChatStatus.AWAITING_INPUT.value
                await repo.append_message(
                    user_id=user_id,
                    conversation_id=str(conversation["id"]),
                    turn_id=str(previous["id"]),
                    role="assistant",
                    content=(
                        "本轮澄清已作废（收到新的提问，不再等待补充）。"
                        if was_clarifying
                        else "本轮对话已停止（收到新的提问）。"
                    ),
                    content_json={"status": ChatStatus.ABORT.value},
                    status=ChatStatus.ABORT.value,
                )
            turn = await repo.create_turn(
                user_id=user_id,
                conversation_id=str(conversation["id"]),
                question=question,
                turn_id=turn_id,
            )
            user_message = await repo.append_message(
                user_id=user_id,
                conversation_id=str(conversation["id"]),
                turn_id=str(turn["id"]),
                role="user",
                content=question,
                content_json={"context": payload.context.model_dump() if payload.context else None},
            )
            await repo.update_turn(user_id, str(turn["id"]), user_message_id=user_message["id"])
        except Exception:
            await state.chat_inflight.release(user_id, turn_id)
            raise

        # 预检/建回合提交后，SSE 走独立会话实时推事件；JSON 走短事务跑图。
        turn_id = str(turn["id"])
        user_message_id = str(user_message["id"])

    if _wants_sse(request):
        return StreamingResponse(
            _stream_live_turn(
                state=state,
                user_id=user_id,
                conversation=conversation,
                turn_id=turn_id,
                user_message_id=user_message_id,
                question=question,
                idempotency_key=idempotency_key,
                cancel_event=cancel_event,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    runtime, final = await _run_turn(
        state=state,
        user_id=user_id,
        conversation=conversation,
        turn_id=turn_id,
        user_message_id=user_message_id,
        question=question,
        cancel_event=cancel_event,
    )
    result = _message_out(
        runtime=runtime,
        conversation_id=str(conversation["id"]),
        turn_id=str(turn["id"]),
        final=final,
    )
    if idempotency_key:
        async with state.db.session(user_id=user_id, begin=True) as idem_session:
            await state.idempotency.complete(
                idem_session,
                user_id=user_id,
                endpoint="chat.message",
                key=idempotency_key,
                status_code=200,
                body=result.model_dump(mode="json"),
            )
    return _stream_or_json(result, request)


async def _request_pause(state: Any, turn_id: str, user_id: Any) -> ChatStopOut:
    """把在途 turn 置为暂停：协作式取消 + 释放在途槽（幂等）。

    用户「停止」即「暂停」：turn 保留 checkpoint，可稍后 resume；不再写「用户已停止」
    的终结消息。不在途/非本人/不存在一律 already_terminal（不泄露存在性）。
    """
    paused = await state.chat_inflight.request_cancel(turn_id, user_id)
    if paused:
        await state.chat_inflight.mark_paused(user_id, turn_id)
    return ChatStopOut(
        status="paused" if paused else "already_terminal", already_terminal=not paused
    )


@router.post(
    "/chat/turns/{turn_id}/stop",
    response_model=ChatStopOut,
    operation_id="stopChatTurn",
)
async def stop_chat_turn(
    turn_id: str,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> ChatStopOut:
    """API-122 停止当前在途对话（语义=暂停，可恢复；幂等）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    return await _request_pause(get_state(request), turn_id, user_id)


@router.post(
    "/chat/turns/{turn_id}/resume",
    response_model=ChatMessageOut,
    operation_id="resumeChatTurn",
)
async def resume_chat_turn(
    turn_id: str,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    from_seq: Annotated[int, Query(ge=0)] = 0,
) -> ChatMessageOut | StreamingResponse:
    """API-123 从最近 checkpoint 继续暂停的对话（SSE；from_seq 之前的 step 不重推）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    state = get_state(request)
    conversation, turn = await _load_resumable_turn(state, user_id, turn_id)
    acquired = await state.chat_inflight.acquire(user_id, turn_id, state.settings.chat_max_inflight)
    if not acquired:
        raise ApiError(
            ErrorCode.CHAT_TURN_IN_PROGRESS,
            detail="已有对话在进行中，请稍后再试",
            headers={"Retry-After": "5"},
        )
    cancel_event = state.chat_inflight.cancel_event(turn_id)
    if _wants_sse(request):
        return StreamingResponse(
            _stream_resume_turn(
                state=state,
                user_id=user_id,
                conversation=conversation,
                turn_id=turn_id,
                question=str(turn["question"]),
                user_message_id=str(turn.get("user_message_id") or ""),
                graph_input=None,
                from_seq=from_seq,
                cancel_event=cancel_event,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )
    try:
        runtime, final = await _run_resume_turn(
            state=state,
            user_id=user_id,
            conversation=conversation,
            turn_id=turn_id,
            question=str(turn["question"]),
            user_message_id=str(turn.get("user_message_id") or ""),
            graph_input=None,
            cancel_event=cancel_event,
        )
    finally:
        await state.chat_inflight.release(user_id, turn_id)
    return _message_out(
        runtime=runtime,
        conversation_id=str(conversation["id"]),
        turn_id=turn_id,
        final=final,
        pending_prompt=_interrupt_payload(final),
    )


@router.post(
    "/chat/turns/{turn_id}/clarify",
    response_model=ChatMessageOut,
    operation_id="clarifyChatTurn",
)
async def clarify_chat_turn(
    turn_id: str,
    payload: ChatClarifyIn,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    from_seq: Annotated[int, Query(ge=0)] = 0,
) -> ChatMessageOut | StreamingResponse:
    """API-124 提交澄清补充，恢复挂起的澄清节点并续跑（SSE）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    state = get_state(request)
    conversation, turn = await _load_resumable_turn(state, user_id, turn_id)
    if turn.get("status") != "awaiting_input":
        raise ApiError(ErrorCode.CHAT_TURN_NOT_RESUMABLE, detail="该回合不在等待澄清状态")
    acquired = await state.chat_inflight.acquire(user_id, turn_id, state.settings.chat_max_inflight)
    if not acquired:
        raise ApiError(
            ErrorCode.CHAT_TURN_IN_PROGRESS,
            detail="已有对话在进行中，请稍后再试",
            headers={"Retry-After": "5"},
        )
    cancel_event = state.chat_inflight.cancel_event(turn_id)
    graph_input = _clarify_command(payload.answer_text)
    if _wants_sse(request):
        return StreamingResponse(
            _stream_resume_turn(
                state=state,
                user_id=user_id,
                conversation=conversation,
                turn_id=turn_id,
                question=str(turn["question"]),
                user_message_id=str(turn.get("user_message_id") or ""),
                graph_input=graph_input,
                from_seq=from_seq,
                cancel_event=cancel_event,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )
    try:
        runtime, final = await _run_resume_turn(
            state=state,
            user_id=user_id,
            conversation=conversation,
            turn_id=turn_id,
            question=str(turn["question"]),
            user_message_id=str(turn.get("user_message_id") or ""),
            graph_input=graph_input,
            cancel_event=cancel_event,
        )
    finally:
        await state.chat_inflight.release(user_id, turn_id)
    return _message_out(
        runtime=runtime,
        conversation_id=str(conversation["id"]),
        turn_id=turn_id,
        final=final,
        pending_prompt=_interrupt_payload(final),
    )


@router.get(
    "/chat/conversation", response_model=ChatConversationOut, operation_id="getChatConversation"
)
async def get_conversation(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before_id: Annotated[str | None, Query()] = None,
) -> ChatConversationOut:
    """API-112：单会话 + 分页消息。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        repo = ChatRepository(session)
        conversation = await repo.get_conversation(user_id)
        if conversation is None:
            raise ApiError(ErrorCode.NOT_FOUND, detail="尚无对话，请先创建")
        messages = await repo.list_messages(
            user_id, str(conversation["id"]), limit=limit + 1, before_id=before_id
        )
        pending = await repo.latest_pending_turn(user_id, str(conversation["id"]))
    has_more = len(messages) > limit
    if has_more:
        messages = messages[-limit:]
    next_cursor = str(messages[0]["id"]) if has_more else None
    pending_turn = None
    if pending is not None:
        pending_turn = ChatPendingTurnOut(
            turn_id=str(pending["id"]),
            status=cast(Any, pending["status"]),
            question=str(pending["question"]),
            pending_prompt=pending.get("pending_prompt"),
        )
    return ChatConversationOut(
        conversation_id=str(conversation["id"]),
        title=str(conversation["title"]),
        summary=str(conversation["summary"]),
        turn_count=int(conversation["turn_count"]),
        window_turns=int(conversation["window_turns"]),
        next_cursor=next_cursor,
        pending_turn=pending_turn,
        messages=[
            ChatHistoryMessageOut(
                message_id=str(item["id"]),
                turn_id=item.get("turn_id"),
                role=item["role"],
                content=str(item["content"]),
                content_json=item.get("content_json"),
                status=str(item["status"]),
                created_at=item["created_at"],
            )
            for item in messages
        ],
    )


@router.get("/chat/turns/{turn_id}/trace", response_model=ChatTraceOut, operation_id="getChatTrace")
async def get_trace(
    turn_id: str,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> ChatTraceOut:
    """API-113：完整回放轨迹。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        repo = ChatRepository(session)
        trace = await repo.get_trace(user_id, turn_id)
        if trace is None:
            raise ApiError(ErrorCode.NOT_FOUND, detail="回合不存在")
        turn, tools, llms = trace
        events = await repo.list_events(user_id, turn_id)
        _enrich_trace(tools, llms, events)
        if events:
            timeline = _timeline_out(events)
            _link_trace(tools, llms, events, timeline)
        else:
            timeline = _synthetic_timeline(tools, llms)
        answer: dict[str, Any] = {}
        if turn.get("assistant_message_id"):
            message = await repo.get_message(user_id, str(turn["assistant_message_id"]))
            if message is not None:
                answer = message.get("content_json") or {"answer": message.get("content")}
    return ChatTraceOut(
        turn=turn,
        tool_calls=tools,
        llm_calls=llms,
        events=timeline,
        answer=answer,
    )


@router.get(
    "/chat/turns/{turn_id}/events",
    response_model=ChatEventsOut,
    operation_id="getChatTurnEvents",
)
async def get_turn_events(
    turn_id: str,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    after_seq: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
) -> ChatEventsOut:
    """API-116：单轮执行过程事件（owner；after_seq 增量补齐）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        repo = ChatRepository(session)
        trace = await repo.get_trace(user_id, turn_id)
        if trace is None:
            raise ApiError(ErrorCode.NOT_FOUND, detail="回合不存在")
        events = await repo.list_events(user_id, turn_id, after_seq=after_seq, limit=limit)
        _, tools, llms = trace
    synthetic = not events and after_seq == 0
    items = _timeline_out(events) if events else _synthetic_timeline(tools, llms)
    if synthetic:
        items = [item for item in items if item.seq > after_seq][:limit]
    next_seq = items[-1].seq if items else after_seq
    return ChatEventsOut(
        items=items,
        next_seq=next_seq,
        complete=len(items) < limit,
        synthetic=synthetic,
    )


@router.post(
    "/chat/turns/{turn_id}/replay", response_model=ChatReplayOut, operation_id="replayChatTurn"
)
async def replay_turn(
    turn_id: str,
    payload: ChatReplayIn,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> ChatReplayOut:
    """API-114：回放（deterministic/llm/full）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        repo = ChatRepository(session)
        trace = await repo.get_trace(user_id, turn_id)
        if trace is None:
            raise ApiError(ErrorCode.NOT_FOUND, detail="回合不存在")
        _turn, tools, llms = trace
        diffs: list[dict[str, Any]] = []
        replayed: dict[str, Any] = {}
        if payload.mode in {"deterministic", "full"}:
            facade = ChatQueryFacade(
                session,
                user_id=user_id,
                clock=state.clock,
                market_data=state.market_data,
                sector_data=state.sector_data,
                settings=state.settings,
            )
            replay_tools = []
            for item in tools:
                try:
                    tool = ToolName(item["tool"])
                except ValueError:
                    continue
                result = await facade.invoke(tool, item.get("args") or {})
                value = to_jsonable(result)
                replay_tools.append(value)
                expected = json.dumps(
                    _strip_latency(item.get("result") or {}), sort_keys=True, ensure_ascii=False
                )
                actual = json.dumps(_strip_latency(value), sort_keys=True, ensure_ascii=False)
                if expected != actual:
                    diffs.append(
                        {
                            "kind": "tool_result",
                            "tool": item["tool"],
                            "seq": item["seq"],
                            "expected": item.get("result"),
                            "actual": value,
                        }
                    )
            replayed["tool_calls"] = replay_tools
        if payload.mode in {"llm", "full"}:
            answer_call = next(
                (item for item in reversed(llms) if item["purpose"] == "answer"), None
            )
            if answer_call is None:
                diffs.append({"kind": "llm_call", "error": "没有 answer LLM 调用"})
            else:
                try:
                    llm, _ = await _resolve_llm(state, session, user_id)
                    result = await llm.complete_messages(
                        purpose="answer",
                        messages=(answer_call.get("request") or {}).get("messages") or [],
                        max_tokens=state.settings.llm_max_output_tokens,
                        json_mode=True,
                    )
                    replayed["llm"] = {"content": result.content}
                    expected = str((answer_call.get("response") or {}).get("content") or "")
                    if result.content != expected:
                        diffs.append(
                            {
                                "kind": "llm_content",
                                "expected": expected,
                                "actual": result.content,
                            }
                        )
                except Exception as exc:
                    return ChatReplayOut(
                        mode=payload.mode,
                        match=False,
                        diffs=diffs,
                        replayed=replayed,
                        status="failed",
                        error=str(exc)[:200],
                    )
    return ChatReplayOut(mode=payload.mode, match=not diffs, diffs=diffs, replayed=replayed)


@router.delete("/chat/conversation", status_code=204, operation_id="deleteChatConversation")
async def delete_conversation(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> Response:
    """API-115：清空对话（软删消息，保留回放数据）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        repo = ChatRepository(session)
        await audit.record(
            session,
            action="chat.conversation.delete",
            actor_id=user_id,
            target_type="chat_conversation",
            target_id=str(user_id),
            meta={"hard_delete": True, "timeline": "cleared"},
            request_id=current_request_id(),
            source="api",
        )
        await repo.delete_conversation(user_id=user_id)
    return Response(status_code=204)


async def _resolve_llm(state: Any, session: Any, user_id: Any) -> tuple[Any, bool]:
    """按用户 `llm_prefs` 动态路由模型（设计 §5）。

    返回 `(provider, llm_enabled)`：选择为空/无效回落默认 provider；部署
    `llm_enabled=False` 时恒模板-only（Fake 传输）。
    """
    if not state.settings.llm_enabled:
        return state.llm, False
    setting = await UserSettingRepository(session).get_for_read(user_id)
    prefs: dict[str, Any] = dict(setting.llm_prefs or {}) if setting is not None else {}
    resolved = state.llm_factory.resolve(prefs) if state.llm_factory is not None else None
    return (resolved or state.llm), True


async def _cancel_persist(runtime: ChatRuntime, *, state: Any, user_id: Any) -> dict[str, Any]:
    """在全新会话中落库「用户已停止对话」：原图会话已回滚，必须独立提交。"""
    async with state.db.session(user_id=user_id, begin=True) as session:
        return await runtime.cancel_persist(ChatRepository(session))


async def _pause_persist(runtime: ChatRuntime, *, state: Any, user_id: Any) -> dict[str, Any]:
    """暂停落库：独立会话把 turn 置 paused（不写终结消息，可恢复）。"""
    async with state.db.session(user_id=user_id, begin=True) as session:
        return await runtime.pause_persist(ChatRepository(session))


async def _mark_awaiting_input(
    state: Any, user_id: Any, turn_id: str, prompt: dict[str, Any] | None
) -> None:
    """澄清挂起落库：turn → awaiting_input，保存 pending_prompt 供重开对话弹窗。

    同时补一条 ``needs_clarification`` 的 assistant 占位消息（正文=澄清问题）：
    澄清挂起时 graph 在 interrupt 处暂停，不会走 persist 写 assistant 消息，
    若只更新 turn 状态，问答历史里这一轮就只有提问、没有回答（2026-12-22 缺陷）。
    按 ``prompt.round`` 幂等，避免恢复后同一轮重复写入。
    """
    async with state.db.session(user_id=user_id, begin=True) as session:
        repo = ChatRepository(session)
        turn = await repo.get_turn(user_id, turn_id)
        await repo.update_turn(
            user_id,
            turn_id,
            status="awaiting_input",
            pending_prompt=prompt,
        )
        if not prompt or turn is None:
            return
        existing = await repo.assistant_message_for_turn(user_id, turn_id)
        previous = (existing or {}).get("content_json") or {}
        if previous.get("status") == "needs_clarification":
            previous_round = (previous.get("clarification") or {}).get("round")
            if previous_round == prompt.get("round"):
                return
        await repo.append_message(
            user_id=user_id,
            conversation_id=str(turn["conversation_id"]),
            turn_id=turn_id,
            role="assistant",
            content=str(prompt.get("question") or ""),
            content_json={"status": "needs_clarification", "clarification": prompt},
            status="needs_clarification",
        )


def _interrupt_payload(final: dict[str, Any] | None) -> dict[str, Any] | None:
    """从 ``graph.ainvoke`` 结果里提取 interrupt 载荷（无则 None）。"""
    if not final:
        return None
    interrupts = final.get("__interrupt__")
    if not interrupts:
        return None
    first = interrupts[0] if isinstance(interrupts, (list, tuple)) else interrupts
    value = getattr(first, "value", first)
    return dict(value) if isinstance(value, dict) else {"question": str(value)}


def _clarify_command(answer_text: str) -> Any:
    """构造 ``Command(resume=...)`` 载荷（恢复挂起的澄清节点）。"""
    from langgraph.types import Command

    return Command(resume={"text": answer_text})


async def _load_resumable_turn(
    state: Any, user_id: Any, turn_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """加载本人可恢复轮次（paused / awaiting_input）；不存在一律 404。"""
    async with state.db.session(user_id=user_id, begin=True) as session:
        repo = ChatRepository(session)
        conversation = await repo.get_conversation(user_id)
        turn = await repo.get_turn(user_id, turn_id)
    if conversation is None or turn is None:
        raise ApiError(ErrorCode.NOT_FOUND, detail="回合不存在")
    if turn.get("status") not in {"paused", "awaiting_input"}:
        raise ApiError(ErrorCode.CHAT_TURN_NOT_RESUMABLE, detail="该回合当前不可继续")
    return conversation, turn


# 客户端断开后本协程已处于取消态，停止落库必须挂到独立任务上才能跑完。
_ORPHAN_PERSIST_TASKS: set[asyncio.Task[dict[str, Any]]] = set()


def _spawn_cancel_persist(
    runtime: ChatRuntime, *, state: Any, user_id: Any
) -> asyncio.Task[dict[str, Any]]:
    """把停止落库放进独立任务，避免连接断开时的取消态打断数据库提交。"""
    task = asyncio.create_task(_cancel_persist(runtime, state=state, user_id=user_id))
    _ORPHAN_PERSIST_TASKS.add(task)
    task.add_done_callback(_ORPHAN_PERSIST_TASKS.discard)
    return task


def _spawn_pause_persist(
    runtime: ChatRuntime, *, state: Any, user_id: Any
) -> asyncio.Task[dict[str, Any]]:
    """暂停落库独立任务（同停止：避免取消态打断提交）。"""
    task = asyncio.create_task(_pause_persist(runtime, state=state, user_id=user_id))
    _ORPHAN_PERSIST_TASKS.add(task)
    task.add_done_callback(_ORPHAN_PERSIST_TASKS.discard)
    return task


async def _make_runtime(
    *,
    session: Any,
    state: Any,
    user_id: Any,
    conversation: dict[str, Any],
    turn_id: str,
    user_message_id: str,
    question: str,
    on_event: Any = None,
    cancel_event: Any = None,
    checkpointer_enabled: bool = False,
) -> ChatRuntime:
    facade = ChatQueryFacade(
        session,
        user_id=user_id,
        clock=state.clock,
        market_data=state.market_data,
        sector_data=state.sector_data,
        settings=state.settings,
    )
    builtin = BuiltinToolProvider(facade)
    registry = ToolRegistry()
    for spec in builtin.specs():
        registry.register(spec, builtin)
    executor = ToolExecutor(max_calls_per_turn=state.settings.chat_max_tool_calls)
    llm, llm_enabled = await _resolve_llm(state, session, user_id)
    return ChatRuntime(
        repo=ChatRepository(session),
        data_port=facade,
        llm=llm,
        llm_enabled=llm_enabled,
        clock=state.clock,
        settings=state.settings,
        user_id=user_id,
        conversation=conversation,
        turn_id=turn_id,
        question=question,
        user_message_id=user_message_id,
        tool_registry=registry,
        tool_executor=executor,
        on_event=on_event,
        metric_catalog=build_metric_catalog(),
        cancel_event=cancel_event,
        checkpointer_enabled=checkpointer_enabled,
    )


async def _resolve_checkpointer(state: Any) -> Any | None:
    """取已启动的 checkpointer；未启用返回 None（保持旧行为）。"""
    checkpointer = getattr(state, "chat_checkpointer", None)
    if checkpointer is None:
        return None
    return await checkpointer.ensure_started()


def _graph_config(turn_id: str, saver: Any | None) -> dict[str, Any] | None:
    if saver is None:
        return None
    return {"configurable": {"thread_id": turn_id}}


async def _run_turn(
    *,
    state: Any,
    user_id: Any,
    conversation: dict[str, Any],
    turn_id: str,
    user_message_id: str,
    question: str,
    cancel_event: Any,
) -> tuple[ChatRuntime, dict[str, Any]]:
    runtime: ChatRuntime | None = None
    final: dict[str, Any] | None = None
    cancelled = False
    try:
        saver = await _resolve_checkpointer(state)
        async with state.db.session(user_id=user_id, begin=True) as session:
            runtime = await _make_runtime(
                session=session,
                state=state,
                user_id=user_id,
                conversation=conversation,
                turn_id=turn_id,
                user_message_id=user_message_id,
                question=question,
                cancel_event=cancel_event,
                checkpointer_enabled=saver is not None,
            )
            graph = build_graph(runtime, checkpointer=saver)
            try:
                final = await graph.ainvoke(
                    {"question": question}, config=_graph_config(turn_id, saver)
                )
            except TurnCancelledError:
                # 让异常传出 session 块以回滚 A 会话的半写，外层捕获后走取消落库。
                raise
            except Exception as exc:
                await ChatRepository(session).update_turn(
                    user_id,
                    turn_id,
                    status="error",
                    degrade_reason="TOOL_UNAVAILABLE",
                    latency_ms=0,
                )
                raise ApiError(ErrorCode.LLM_UNAVAILABLE, detail=str(exc)[:200]) from exc
    except TurnCancelledError:
        cancelled = True
    finally:
        await state.chat_inflight.release(user_id, turn_id)
    if cancelled:
        assert runtime is not None
        final = await asyncio.shield(_spawn_pause_persist(runtime, state=state, user_id=user_id))
    assert runtime is not None and final is not None
    prompt = _interrupt_payload(final)
    if prompt is not None:
        await _mark_awaiting_input(state, user_id, turn_id, prompt)
        final = {**final, "status": "awaiting_input"}
    return runtime, final


async def _stream_live_turn(
    *,
    state: Any,
    user_id: Any,
    conversation: dict[str, Any],
    turn_id: str,
    user_message_id: str,
    question: str,
    idempotency_key: str | None,
    cancel_event: Any,
) -> AsyncIterator[str]:
    """SSE 实时流：图在后台任务跑，事件一产生就推给前端。

    停止语义（2026-12-07 起=暂停）：用户调 stop 后置位 cancel_event 并
    task.cancel()，协作式检查抛 TurnCancelledError / 中断 await 抛 CancelledError。
    两者都让 A 会话回滚，再在独立会话把 turn 置 ``paused``，最后推 turn.paused +
    done（保留 checkpoint，可 resume 续跑）。澄清挂起则落 ``awaiting_input``。
    """
    yield _sse_event(
        "meta",
        {
            "turn_id": turn_id,
            "conversation_id": str(conversation["id"]),
            "status": "running",
            "llm_used": False,
            "fallback": False,
            "degrade_reason": None,
            "degrade_message": None,
            "timeline_version": 1,
        },
        event_id=0,
    )
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    runtime: ChatRuntime | None = None
    final: dict[str, Any] | None = None
    task: asyncio.Task[dict[str, Any]] | None = None
    cancelled = False
    try:
        try:
            saver = await _resolve_checkpointer(state)
            async with state.db.session(user_id=user_id, begin=True) as session:
                repo = ChatRepository(session)
                runtime = await _make_runtime(
                    session=session,
                    state=state,
                    user_id=user_id,
                    conversation=conversation,
                    turn_id=turn_id,
                    user_message_id=user_message_id,
                    question=question,
                    on_event=queue.put_nowait,
                    cancel_event=cancel_event,
                    checkpointer_enabled=saver is not None,
                )
                graph = build_graph(runtime, checkpointer=saver)
                config = _graph_config(turn_id, saver)

                async def _run() -> dict[str, Any]:
                    try:
                        return cast(
                            dict[str, Any],
                            await graph.ainvoke({"question": question}, config=config),
                        )
                    finally:
                        queue.put_nowait(None)

                task = asyncio.create_task(_run())
                state.chat_inflight.register_task(turn_id, task)
                try:
                    while True:
                        event = await queue.get()
                        if event is None:
                            break
                        yield _sse_event("step", event, event_id=int(event["seq"]))
                    final = await task
                except (TurnCancelledError, asyncio.CancelledError):
                    # 让异常传出 session 块以回滚 A 会话的半写，外层走取消落库。
                    raise
                except Exception as exc:
                    with contextlib.suppress(Exception):
                        await repo.update_turn(
                            user_id,
                            turn_id,
                            status="error",
                            degrade_reason="TOOL_UNAVAILABLE",
                            latency_ms=0,
                        )
                    yield _sse_event(
                        "error",
                        {
                            "code": "LLM_UNAVAILABLE",
                            "user_message": "智能分析服务暂时不可用",
                            "what_to_do": "稍后重试，或缩小时间范围。",
                            "retryable": True,
                            "detail": str(exc)[:200],
                        },
                    )
                    return
                finally:
                    if task is not None and not task.done():
                        task.cancel()
        except (TurnCancelledError, asyncio.CancelledError):
            cancelled = True
        except Exception as exc:
            yield _sse_event(
                "error",
                {
                    "code": "LLM_UNAVAILABLE",
                    "user_message": "智能分析服务暂时不可用",
                    "what_to_do": "稍后重试。",
                    "retryable": True,
                    "detail": str(exc)[:200],
                },
            )
            return
    finally:
        await state.chat_inflight.release(user_id, turn_id)

    if cancelled:
        assert runtime is not None
        # 独立任务 + shield：客户端断开导致本协程取消时，落库仍会在后台完成。
        persist_task = _spawn_pause_persist(runtime, state=state, user_id=user_id)
        try:
            final = await asyncio.shield(persist_task)
        except asyncio.CancelledError:
            return
        result = _message_out(
            runtime=runtime,
            conversation_id=str(conversation["id"]),
            turn_id=turn_id,
            final=final,
        )
        yield _sse_event(
            "step",
            {
                "kind": "turn.paused",
                "phase": "done",
                "payload": {"paused": True, "turn_id": turn_id},
                "seq": (runtime._event_seq + 1) if runtime else 1,
            },
            event_id=(result.timeline[-1].seq + 1) if result.timeline else 1,
        )
        yield _sse_event(
            "done",
            {
                "message": result.model_dump(mode="json"),
                "timeline": result.timeline_summary.model_dump(mode="json")
                if result.timeline_summary
                else None,
            },
            event_id=result.timeline[-1].seq if result.timeline else 0,
        )
        return

    assert runtime is not None and final is not None
    prompt = _interrupt_payload(final)
    if prompt is not None:
        await _mark_awaiting_input(state, user_id, turn_id, prompt)
        result = _message_out(
            runtime=runtime,
            conversation_id=str(conversation["id"]),
            turn_id=turn_id,
            final={**final, "status": "awaiting_input"},
            pending_prompt=prompt,
        )
        yield _sse_event(
            "done",
            {
                "message": result.model_dump(mode="json"),
                "timeline": result.timeline_summary.model_dump(mode="json")
                if result.timeline_summary
                else None,
            },
            event_id=result.timeline[-1].seq if result.timeline else 0,
        )
        return

    result = _message_out(
        runtime=runtime,
        conversation_id=str(conversation["id"]),
        turn_id=turn_id,
        final=final,
    )
    if idempotency_key:
        try:
            async with state.db.session(user_id=user_id, begin=True) as idem_session:
                await state.idempotency.complete(
                    idem_session,
                    user_id=user_id,
                    endpoint="chat.message",
                    key=idempotency_key,
                    status_code=200,
                    body=result.model_dump(mode="json"),
                )
        except Exception:
            # 时间线已经流出，幂等落库失败不阻断 done；下次同 key 仍会重新执行。
            pass
    text = result.answer or ""
    for offset in range(0, len(text), 48):
        yield _sse_event("delta", {"text": text[offset : offset + 48]})
        await asyncio.sleep(0.02)
    yield _sse_event(
        "done",
        {
            "message": result.model_dump(mode="json"),
            "timeline": result.timeline_summary.model_dump(mode="json")
            if result.timeline_summary
            else None,
        },
        event_id=result.timeline[-1].seq if result.timeline else 0,
    )


async def _run_resume_turn(
    *,
    state: Any,
    user_id: Any,
    conversation: dict[str, Any],
    turn_id: str,
    question: str,
    user_message_id: str,
    graph_input: Any,
    cancel_event: Any,
) -> tuple[ChatRuntime, dict[str, Any]]:
    """非 SSE 恢复：从 checkpoint 回灌 runtime 后续跑（resume/clarify 共用）。"""
    saver = await _resolve_checkpointer(state)
    if saver is None:
        raise ApiError(ErrorCode.CHAT_TURN_NOT_RESUMABLE, detail="未启用暂停/恢复能力")
    config = _graph_config(turn_id, saver)
    runtime: ChatRuntime | None = None
    final: dict[str, Any] | None = None
    cancelled = False
    try:
        async with state.db.session(user_id=user_id, begin=True) as session:
            runtime = await _make_runtime(
                session=session,
                state=state,
                user_id=user_id,
                conversation=conversation,
                turn_id=turn_id,
                user_message_id=user_message_id,
                question=question,
                cancel_event=cancel_event,
                checkpointer_enabled=True,
            )
            graph = build_graph(runtime, checkpointer=saver)
            snapshot = await graph.aget_state(config)
            if snapshot is None or not getattr(snapshot, "values", None):
                raise ApiError(ErrorCode.CHAT_TURN_NOT_RESUMABLE, detail="没有可恢复的断点")
            if int(snapshot.values.get("graph_version") or 1) != state.settings.chat_graph_version:
                raise ApiError(
                    ErrorCode.CHAT_TURN_NOT_RESUMABLE,
                    detail="对话结构已升级，旧断点不可恢复，请重新提问",
                )
            runtime.restore_from_state(snapshot.values)
            try:
                final = await graph.ainvoke(graph_input, config=config)
            except TurnCancelledError:
                raise
            except Exception as exc:
                await ChatRepository(session).update_turn(
                    user_id,
                    turn_id,
                    status="error",
                    degrade_reason="TOOL_UNAVAILABLE",
                    latency_ms=0,
                )
                raise ApiError(ErrorCode.LLM_UNAVAILABLE, detail=str(exc)[:200]) from exc
    except TurnCancelledError:
        cancelled = True
    finally:
        await state.chat_inflight.release(user_id, turn_id)
    if cancelled:
        assert runtime is not None
        final = await asyncio.shield(_spawn_pause_persist(runtime, state=state, user_id=user_id))
    assert runtime is not None and final is not None
    prompt = _interrupt_payload(final)
    if prompt is not None:
        await _mark_awaiting_input(state, user_id, turn_id, prompt)
        final = {**final, "status": "awaiting_input"}
    return runtime, final


async def _stream_resume_turn(
    *,
    state: Any,
    user_id: Any,
    conversation: dict[str, Any],
    turn_id: str,
    question: str,
    user_message_id: str,
    graph_input: Any,
    from_seq: int,
    cancel_event: Any,
) -> AsyncIterator[str]:
    """SSE 恢复流：从 checkpoint 续跑，只推 ``seq > from_seq`` 的 step（去重）。"""
    yield _sse_event(
        "meta",
        {
            "turn_id": turn_id,
            "conversation_id": str(conversation["id"]),
            "status": "resuming",
            "from_seq": from_seq,
            "llm_used": False,
            "fallback": False,
            "degrade_reason": None,
            "degrade_message": None,
            "timeline_version": 1,
        },
        event_id=0,
    )
    saver = await _resolve_checkpointer(state)
    if saver is None:
        yield _sse_event(
            "error",
            {
                "code": "CHAT_TURN_NOT_RESUMABLE",
                "user_message": "未启用暂停/恢复能力",
                "what_to_do": "请重新提问。",
                "retryable": False,
            },
        )
        await state.chat_inflight.release(user_id, turn_id)
        return
    config = _graph_config(turn_id, saver)
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    runtime: ChatRuntime | None = None
    final: dict[str, Any] | None = None
    task: asyncio.Task[dict[str, Any]] | None = None
    cancelled = False
    try:
        try:
            async with state.db.session(user_id=user_id, begin=True) as session:
                repo = ChatRepository(session)
                runtime = await _make_runtime(
                    session=session,
                    state=state,
                    user_id=user_id,
                    conversation=conversation,
                    turn_id=turn_id,
                    user_message_id=user_message_id,
                    question=question,
                    on_event=queue.put_nowait,
                    cancel_event=cancel_event,
                    checkpointer_enabled=True,
                )
                graph = build_graph(runtime, checkpointer=saver)
                snapshot = await graph.aget_state(config)
                if snapshot is None or not getattr(snapshot, "values", None):
                    yield _sse_event(
                        "error",
                        {
                            "code": "CHAT_TURN_NOT_RESUMABLE",
                            "user_message": "没有可恢复的断点",
                            "what_to_do": "请重新提问。",
                            "retryable": False,
                        },
                    )
                    return
                if int(snapshot.values.get("graph_version") or 1) != (
                    state.settings.chat_graph_version
                ):
                    yield _sse_event(
                        "error",
                        {
                            "code": "CHAT_TURN_NOT_RESUMABLE",
                            "user_message": "对话结构已升级，旧断点不可恢复",
                            "what_to_do": "请重新提问。",
                            "retryable": False,
                        },
                    )
                    return
                runtime.restore_from_state(snapshot.values)

                async def _run() -> dict[str, Any]:
                    try:
                        return cast(
                            dict[str, Any],
                            await graph.ainvoke(graph_input, config=config),
                        )
                    finally:
                        queue.put_nowait(None)

                task = asyncio.create_task(_run())
                state.chat_inflight.register_task(turn_id, task)
                try:
                    while True:
                        event = await queue.get()
                        if event is None:
                            break
                        # 去重：暂停前已推过的 seq 不重推。
                        if int(event.get("seq", 0)) > from_seq:
                            yield _sse_event("step", event, event_id=int(event["seq"]))
                    final = await task
                except (TurnCancelledError, asyncio.CancelledError):
                    raise
                except Exception as exc:
                    with contextlib.suppress(Exception):
                        await repo.update_turn(
                            user_id,
                            turn_id,
                            status="error",
                            degrade_reason="TOOL_UNAVAILABLE",
                            latency_ms=0,
                        )
                    yield _sse_event(
                        "error",
                        {
                            "code": "LLM_UNAVAILABLE",
                            "user_message": "智能分析服务暂时不可用",
                            "what_to_do": "稍后重试，或缩小时间范围。",
                            "retryable": True,
                            "detail": str(exc)[:200],
                        },
                    )
                    return
                finally:
                    if task is not None and not task.done():
                        task.cancel()
        except (TurnCancelledError, asyncio.CancelledError):
            cancelled = True
    finally:
        await state.chat_inflight.release(user_id, turn_id)

    if cancelled:
        assert runtime is not None
        persist_task = _spawn_pause_persist(runtime, state=state, user_id=user_id)
        try:
            final = await asyncio.shield(persist_task)
        except asyncio.CancelledError:
            return
        result = _message_out(
            runtime=runtime,
            conversation_id=str(conversation["id"]),
            turn_id=turn_id,
            final=final,
        )
        yield _sse_event(
            "step",
            {
                "kind": "turn.paused",
                "phase": "done",
                "payload": {"paused": True, "turn_id": turn_id},
                "seq": (runtime._event_seq + 1) if runtime else 1,
            },
        )
        yield _sse_event(
            "done",
            {"message": result.model_dump(mode="json"), "timeline": None},
        )
        return

    assert runtime is not None and final is not None
    prompt = _interrupt_payload(final)
    if prompt is not None:
        await _mark_awaiting_input(state, user_id, turn_id, prompt)
        result = _message_out(
            runtime=runtime,
            conversation_id=str(conversation["id"]),
            turn_id=turn_id,
            final={**final, "status": "awaiting_input"},
            pending_prompt=prompt,
        )
        yield _sse_event(
            "done",
            {
                "message": result.model_dump(mode="json"),
                "timeline": result.timeline_summary.model_dump(mode="json")
                if result.timeline_summary
                else None,
            },
            event_id=result.timeline[-1].seq if result.timeline else 0,
        )
        return

    result = _message_out(
        runtime=runtime,
        conversation_id=str(conversation["id"]),
        turn_id=turn_id,
        final=final,
    )
    text = result.answer or ""
    for offset in range(0, len(text), 48):
        yield _sse_event("delta", {"text": text[offset : offset + 48]})
        await asyncio.sleep(0.02)
    yield _sse_event(
        "done",
        {
            "message": result.model_dump(mode="json"),
            "timeline": result.timeline_summary.model_dump(mode="json")
            if result.timeline_summary
            else None,
        },
        event_id=result.timeline[-1].seq if result.timeline else 0,
    )


def _wants_sse(request: Request) -> bool:
    accept = request.headers.get("accept", "").lower()
    return "text/event-stream" in accept


def _stream_or_json(result: ChatMessageOut, request: Request) -> ChatMessageOut | StreamingResponse:
    if not _wants_sse(request):
        return result
    return StreamingResponse(
        _sse_events(result),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


def _sse_event(event: str, data: dict[str, Any], *, event_id: int | None = None) -> str:
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def _sse_events(result: ChatMessageOut) -> AsyncIterator[str]:
    yield _sse_event(
        "meta",
        {
            "turn_id": result.turn_id,
            "conversation_id": result.conversation_id,
            "status": result.status,
            "llm_used": result.llm_used,
            "fallback": result.fallback,
            "degrade_reason": result.degrade_reason,
            "degrade_message": result.degrade_message,
            "timeline_version": 1,
        },
        event_id=0,
    )
    for event in result.timeline:
        yield _sse_event("step", event.model_dump(mode="json"), event_id=event.seq)
        await asyncio.sleep(0.005)
    text = result.answer or ""
    for offset in range(0, len(text), 48):
        yield _sse_event("delta", {"text": text[offset : offset + 48]})
        # 让 ASGI 有机会按 chunk flush，前端才能看到增量而不是一帧全量。
        await asyncio.sleep(0.02)
    yield _sse_event(
        "done",
        {
            "message": result.model_dump(mode="json"),
            "timeline": result.timeline_summary.model_dump(mode="json")
            if result.timeline_summary
            else None,
        },
        event_id=result.timeline[-1].seq if result.timeline else 0,
    )


def _strip_latency(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_latency(item)
            for key, item in value.items()
            if key not in {"latency_ms", "created_at"}
        }
    if isinstance(value, list):
        return [_strip_latency(item) for item in value]
    return value


def _synthetic_timeline(
    tools: list[dict[str, Any]], llms: list[dict[str, Any]]
) -> list[ChatTimelineEventOut]:
    """旧回合/超 180 天：用 tool/llm trace 合成最小时间线。

    合成事件同样回填与调用的稳定关联（`ref_type`/`ref_id`，调用侧 `event_seq`），
    使前端在无真实事件时也能把调用挂到对应事件之后。
    """
    items: list[ChatTimelineEventOut] = []
    for seq, tool in enumerate(tools, start=1):
        status = str(tool.get("status") or "")
        kind = "tool.call.succeeded" if status == "ok" else "tool.call.failed"
        call_id = f"call_{tool.get('seq', seq)}"
        ref_id = str(tool.get("id") or "") or None
        tool["call_id"] = call_id
        tool["event_seq"] = seq
        tool["event_kind"] = kind
        items.append(
            ChatTimelineEventOut(
                seq=seq,
                kind=kind,
                phase="execute",
                call_id=call_id,
                step=1,
                at=str(tool.get("created_at") or ""),
                payload={
                    "tool": str(tool.get("tool") or ""),
                    "status": status,
                    "row_count": int(tool.get("row_count") or 0),
                    "latency_ms": int(tool.get("latency_ms") or 0),
                    "error_code": tool.get("error_code"),
                    "synthetic": True,
                },
                ref_type="tool_call" if ref_id else None,
                ref_id=ref_id,
            )
        )
    for offset, llm in enumerate(llms, start=len(items) + 1):
        ref_id = str(llm.get("id") or "") or None
        llm["event_seq"] = offset
        llm["event_kind"] = "model.thinking.completed"
        items.append(
            ChatTimelineEventOut(
                seq=offset,
                kind="model.thinking.completed",
                phase="think",
                at=str(llm.get("created_at") or ""),
                payload={
                    "purpose": str(llm.get("purpose") or ""),
                    "status": str(llm.get("status") or ""),
                    "latency_ms": int(llm.get("latency_ms") or 0),
                    "synthetic": True,
                },
                ref_type="llm_call" if ref_id else None,
                ref_id=ref_id,
            )
        )
    return items


def _timeline_out(events: list[dict[str, Any]]) -> list[ChatTimelineEventOut]:
    out: list[ChatTimelineEventOut] = []
    for event in events:
        payload = event.get("payload") or {}
        out.append(
            ChatTimelineEventOut(
                seq=int(event["seq"]),
                kind=str(event["kind"]),
                phase=str(event["phase"]),
                call_id=payload.get("call_id"),
                step=payload.get("step"),
                at=str(event.get("at") or event.get("created_at")),
                payload=payload,
            )
        )
    return out


def _llm_error_message(response: dict[str, Any]) -> str | None:
    for key in ("error", "message"):
        value = response.get(key)
        if isinstance(value, str) and value:
            return value
    metadata = response.get("metadata")
    if isinstance(metadata, dict):
        for key in ("error", "error_message"):
            value = metadata.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def _llm_retry_counts(events: list[dict[str, Any]], llms: list[dict[str, Any]]) -> list[int]:
    """按 `model.thinking.started.payload.retry` 聚合每个 purpose 的重试序号。

    事件缺失（旧回合 / 时间线关闭）时返回 0；同一 purpose 的新调用
    （如 validate 后重新 answer）`retry=false` 会重置为 0，不误记为传输重试。
    """
    queues: dict[str, list[int]] = {}
    attempt: dict[str, int] = {}
    for event in events:
        if str(event.get("kind") or "") != "model.thinking.started":
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        purpose = str(payload.get("purpose") or "")
        if not purpose:
            continue
        if payload.get("retry"):
            attempt[purpose] = attempt.get(purpose, 0) + 1
        else:
            attempt[purpose] = 0
        queues.setdefault(purpose, []).append(attempt[purpose])
    counts: list[int] = []
    for item in llms:
        purpose = str(item.get("purpose") or "")
        queue = queues.get(purpose)
        counts.append(queue.pop(0) if queue else 0)
    return counts


def _enrich_trace(
    tools: list[dict[str, Any]],
    llms: list[dict[str, Any]],
    events: list[dict[str, Any]],
) -> None:
    """读取时补齐 trace 可观测字段；不新增 DB 列。

    - tool：`error_message` 取 `result.error_message`；`retry_count` 无来源固定 0；
      `result_tokens` 按 result JSON 整数近似估算。
    - llm：`prompt_tokens_estimated` 按 request.messages / request 估算；
      `completion_tokens_estimated` 按 response.content 估算；
      `error_message` 取 response.error / metadata.error；
      `retry_count` 由 `chat_turn_event` 的 `model.thinking.started.retry` 聚合。
    """
    for tool in tools:
        result = tool.get("result")
        result_map = result if isinstance(result, dict) else {}
        message = result_map.get("error_message")
        tool["error_message"] = message if isinstance(message, str) and message else None
        tool["retry_count"] = 0
        tool["result_tokens"] = estimate_json_tokens(result_map)
    for item, retry in zip(llms, _llm_retry_counts(events, llms), strict=True):
        request = item.get("request")
        request_map = request if isinstance(request, dict) else {}
        messages = request_map.get("messages")
        item["prompt_tokens_estimated"] = estimate_json_tokens(messages or request_map)
        response = item.get("response")
        response_map = response if isinstance(response, dict) else {}
        content = response_map.get("content")
        item["completion_tokens_estimated"] = (
            estimate_tokens(content) if isinstance(content, str) else 0
        )
        item["error_message"] = _llm_error_message(response_map)
        item["retry_count"] = retry


_TOOL_TERMINAL_EVENTS = frozenset({"tool.call.succeeded", "tool.call.failed"})
_LLM_TERMINAL_EVENT = "model.thinking.completed"


def _link_trace(
    tools: list[dict[str, Any]],
    llms: list[dict[str, Any]],
    events: list[dict[str, Any]],
    timeline: list[ChatTimelineEventOut],
) -> None:
    """读取时派生「调用记录 ↔ 时间线事件」的稳定关联，不新增 DB 列、不按时间猜测。

    - tool：`tool.call.succeeded` / `tool.call.failed` 事件与工具调用按各自 seq 顺序一一对应
      （同一执行路径上先产生事件再落库），回填 `call_id` / `event_seq` / `event_kind`；
    - llm：按 `model.thinking.completed` 事件的 `purpose + status` 顺序匹配 LLM 调用；
      无对应事件（如上下文压缩调用、时间线关闭）保持 null；
    - 反向：事件侧回填 `ref_type` / `ref_id` 指向调用主键，前端可直接把调用挂到事件之后。
    """
    by_seq = {item.seq: item for item in timeline}
    terminal_events = [
        event for event in events if str(event.get("kind") or "") in _TOOL_TERMINAL_EVENTS
    ]
    for tool, event in zip(tools, terminal_events, strict=False):
        seq = int(event["seq"])
        kind = str(event["kind"])
        payload = event.get("payload")
        payload_map = payload if isinstance(payload, dict) else {}
        call_id = payload_map.get("call_id")
        tool["call_id"] = str(call_id) if call_id else None
        tool["event_seq"] = seq
        tool["event_kind"] = kind
        item = by_seq.get(seq)
        ref_id = str(tool.get("id") or "") or None
        if item is not None and ref_id:
            item.ref_type = "tool_call"
            item.ref_id = ref_id
    completed = [event for event in events if str(event.get("kind") or "") == _LLM_TERMINAL_EVENT]
    cursor = 0
    for call in llms:
        purpose = str(call.get("purpose") or "")
        status = str(call.get("status") or "")
        for index in range(cursor, len(completed)):
            event = completed[index]
            payload = event.get("payload")
            payload_map = payload if isinstance(payload, dict) else {}
            if str(payload_map.get("purpose") or "") != purpose:
                continue
            if str(payload_map.get("status") or "") != status:
                continue
            cursor = index + 1
            call["event_seq"] = int(event["seq"])
            call["event_kind"] = _LLM_TERMINAL_EVENT
            item = by_seq.get(int(event["seq"]))
            ref_id = str(call.get("id") or "") or None
            if item is not None and ref_id:
                item.ref_type = "llm_call"
                item.ref_id = ref_id
            break


def _message_out(
    *,
    runtime: ChatRuntime,
    conversation_id: str,
    turn_id: str,
    final: dict[str, Any],
    pending_prompt: dict[str, Any] | None = None,
) -> ChatMessageOut:
    answer = final.get("answer") or {}
    citations = [
        ChatCitationOut(
            number=int(item.number or index),
            citation_id=item.citation_id,
            label=item.label,
            value=item.value_display,
            source_endpoint=item.source_endpoint,
            source_params=dict(item.source_params),
            definition_version=item.definition_version,
            data_as_of=item.data_as_of.isoformat() if item.data_as_of else None,
        )
        for index, item in enumerate(runtime.citations, start=1)
    ]
    claims = [
        ChatClaimOut(
            claim_id=str(item.get("claim_id") or f"k{index + 1}"),
            text=str(item.get("text") or ""),
            citation_ids=list(item.get("citation_ids") or []),
        )
        for index, item in enumerate(answer.get("claims") or [])
    ]
    usage = answer.get("context_usage") or (
        to_jsonable(runtime.context_usage) if runtime.context_usage else None
    )
    understanding = to_jsonable(runtime.understanding) if runtime.understanding else {}
    timeline = _timeline_out(runtime.events())
    summary = runtime.timeline_summary()
    return ChatMessageOut(
        conversation_id=conversation_id,
        turn_id=turn_id,
        message_id=runtime.assistant_message_id or "",
        answer=str(answer.get("answer_markdown") or ""),
        citations=citations,
        claims=claims,
        status=str(answer.get("status") or final.get("status") or "ok"),
        degrade_reason=answer.get("degrade_reason") or final.get("degrade_reason"),
        degrade_message=answer.get("degrade_message"),
        what_to_do=answer.get("what_to_do"),
        retryable=bool(answer.get("retryable")),
        llm_used=bool(answer.get("llm_used")),
        fallback=bool(answer.get("fallback")),
        understanding=understanding,
        context_usage=ChatContextUsageOut(**usage) if isinstance(usage, dict) else None,
        timeline=timeline,
        timeline_summary=ChatTimelineSummaryOut(**summary),
        pending_prompt=pending_prompt,
    )
