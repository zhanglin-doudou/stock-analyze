"""唯一工具调用口：授权、schema、超时、去重、预算、留痕。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any, Protocol

from stock_contracts.chat.dto import MissingEntry, ToolResult
from stock_contracts.chat.enums import ChatStatus, ToolSource
from stock_contracts.chat.tools import ToolCall, ToolContext, ToolSpec

from .registry import ToolCatalog
from .schema import validate_args


class ToolTraceSink(Protocol):
    """执行器不直接写 DB；聊天/ MCP 各自注入留痕实现。"""

    async def record_tool_call(
        self, call: ToolCall, result: ToolResult, ctx: ToolContext
    ) -> None: ...

    async def emit(self, event: Mapping[str, Any]) -> None: ...


class ToolExecutor:
    def __init__(self, *, max_calls_per_turn: int = 6) -> None:
        self.max_calls_per_turn = max_calls_per_turn

    async def execute(
        self,
        calls: Sequence[ToolCall],
        catalog: ToolCatalog,
        ctx: ToolContext,
        *,
        trace: ToolTraceSink | None = None,
    ) -> list[ToolResult]:
        results: list[ToolResult] = []
        seen: dict[tuple[str, str], ToolResult] = {}
        per_tool_used: dict[str, int] = {}

        async def _record(result: ToolResult, *, with_started: bool = False) -> None:
            """所有终态（含前置校验失败/缓存命中）都要留痕：trace 页面必须能看到报错。

            2026-12-18 实测排障：`TOOL_ARGUMENT_INVALID` 等前置失败曾走 `continue` 跳过
            `record_tool_call`，导致 `chat_tool_call` 0 行、时间线无 tool.call 事件，
            用户只能从回答正文里读到报错。
            """
            if trace is None:
                return
            if with_started:
                await trace.emit(
                    {
                        "kind": "tool.call.started",
                        "call_id": call.call_id,
                        "tool_id": call.tool_id,
                        "tool": result.tool,
                        "title": result.title,
                        "source": result.source.value,
                    }
                )
            await trace.emit(
                {
                    "kind": (
                        "tool.call.succeeded"
                        if result.status is not ChatStatus.ERROR
                        else "tool.call.failed"
                    ),
                    "call_id": call.call_id,
                    "tool_id": call.tool_id,
                    "tool": result.tool,
                    "title": result.title,
                    "source": result.source.value,
                    "status": result.status.value,
                    "row_count": result.row_count,
                    "latency_ms": result.latency_ms,
                    "error_code": result.error_code,
                    "cache_hit": result.cache_hit,
                }
            )
            await trace.record_tool_call(call, result, ctx)

        for index, call in enumerate(calls):
            if index >= self.max_calls_per_turn:
                budget_tool = catalog.get(call.tool_id)
                result = _error(
                    budget_tool.spec if budget_tool else None,
                    call,
                    "TURN_BUDGET_EXCEEDED",
                    f"单轮工具调用超过 {self.max_calls_per_turn} 次",
                )
                results.append(result)
                await _record(result, with_started=True)
                continue
            key = (call.tool_id, _canonical(call.args))
            if key in seen:
                result = replace(seen[key], cache_hit=True)
                results.append(result)
                await _record(result, with_started=True)
                continue
            registered = catalog.get(call.tool_id)
            if registered is None:
                result = _error(None, call, "TOOL_NOT_ALLOWED", "工具不在本轮目录中")
                results.append(result)
                await _record(result, with_started=True)
                continue
            spec = registered.spec
            # 同一工具单轮调用上限（ToolSpec.max_calls_per_turn，2026-12-18 起 3 次并在此拦截）。
            used = per_tool_used.get(spec.id, 0)
            if used >= max(1, spec.max_calls_per_turn):
                result = _error(
                    spec,
                    call,
                    "TOOL_CALL_LIMIT",
                    f"同一工具单轮最多调用 {spec.max_calls_per_turn} 次",
                )
                results.append(result)
                await _record(result, with_started=True)
                continue
            per_tool_used[spec.id] = used + 1
            errors = validate_args(spec.input_schema, call.args)
            if errors:
                result = _error(spec, call, "TOOL_ARGUMENT_INVALID", "; ".join(errors[:5]))
                results.append(result)
                await _record(result, with_started=True)
                continue
            if spec.side_effect != "read":
                result = _error(spec, call, "TOOL_NOT_ALLOWED", "只允许只读工具")
                results.append(result)
                await _record(result, with_started=True)
                continue
            if trace is not None:
                await trace.emit(
                    {
                        "kind": "tool.call.started",
                        "call_id": call.call_id,
                        "tool_id": spec.id,
                        "tool": spec.name,
                        "title": spec.title,
                        "source": spec.source.value,
                    }
                )
            started = time.monotonic()
            try:
                timeout = min(spec.timeout_ms / 1000, max(0.1, ctx.deadline - time.monotonic()))
                async with asyncio.timeout(timeout):
                    result = await registered.provider.invoke(call, ctx)
            except TimeoutError:
                result = _error(spec, call, "TOOL_TIMEOUT", "工具响应超时", retryable=True)
            except Exception as exc:
                result = _error(
                    spec,
                    call,
                    "TOOL_UNAVAILABLE",
                    str(exc)[:200] or "工具执行失败",
                    retryable=True,
                )
            latency = int((time.monotonic() - started) * 1000)
            result = replace(
                result,
                tool_id=spec.id,
                tool=spec.name,
                title=spec.title,
                source=spec.source,
                trust=spec.trust,
                latency_ms=latency,
            )
            if result.error_code is None and result.status is ChatStatus.ERROR:
                result = replace(
                    result, error_code="TOOL_UNAVAILABLE", error_message="工具执行失败"
                )
            seen[key] = result
            results.append(result)
            await _record(result)
        return results


def _canonical(args: Mapping[str, Any]) -> str:
    try:
        return json.dumps(dict(args), sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return repr(args)


def _error(
    spec: ToolSpec | None,
    call: ToolCall,
    code: str,
    message: str,
    *,
    retryable: bool = False,
) -> ToolResult:
    return ToolResult(
        tool=spec.name if spec else call.tool_id.rsplit(".", 1)[-1],
        tool_id=call.tool_id,
        title=spec.title if spec else call.tool_id,
        source=spec.source if spec else ToolSource.BUILTIN,
        status=ChatStatus.ERROR,
        data={},
        missing=(MissingEntry(code=code, message=message),),
        error_code=code,
        error_message=message,
        retryable=retryable,
    )
