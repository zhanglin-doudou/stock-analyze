from __future__ import annotations

from typing import Any

import pytest
from stock_api.routers.chat import _enrich_trace

pytestmark = pytest.mark.no_db


def _event(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {"kind": kind, "phase": "think", "payload": payload}


def test_enrich_trace_derives_tool_fields_from_result_json() -> None:
    tools = [
        {
            "tool": "performance_metrics",
            "status": "error",
            "result": {"error_message": "工具执行失败", "retryable": True},
        },
        {"tool": "assets_query", "status": "ok", "result": {}},
    ]
    _enrich_trace(tools, [], [])

    assert tools[0]["error_message"] == "工具执行失败"
    assert tools[0]["retry_count"] == 0
    assert tools[0]["result_tokens"] > 0
    assert tools[1]["error_message"] is None
    assert tools[1]["result_tokens"] > 0


def test_enrich_trace_estimates_llm_tokens_and_reads_error() -> None:
    llms = [
        {
            "purpose": "answer",
            "request": {"messages": [{"role": "user", "content": "本月赚了多少？"}]},
            "response": {"content": "本月已实现收益 1,234.56 元。"},
        },
        {
            "purpose": "answer",
            "request": {"messages": [{"role": "user", "content": "再解释一下"}]},
            "response": {"error": "rate limited"},
        },
    ]
    events = [
        _event("model.thinking.started", {"purpose": "answer"}),
        _event("model.thinking.completed", {"purpose": "answer", "status": "ok"}),
        _event("model.thinking.started", {"purpose": "answer"}),
        _event("model.thinking.completed", {"purpose": "answer", "status": "error"}),
    ]
    _enrich_trace([], llms, events)

    assert llms[0]["prompt_tokens_estimated"] > 0
    assert llms[0]["completion_tokens_estimated"] > 0
    assert llms[0]["error_message"] is None
    assert llms[1]["error_message"] == "rate limited"
    assert llms[1]["completion_tokens_estimated"] == 0
    assert [item["retry_count"] for item in llms] == [0, 0]


def test_enrich_trace_aggregates_retry_from_events_and_resets_on_new_call() -> None:
    llms = [{"purpose": "answer", "request": {}, "response": {}} for _ in range(4)]
    events = [
        _event("model.thinking.started", {"purpose": "answer"}),
        _event("model.thinking.started", {"purpose": "answer", "retry": True}),
        _event("model.thinking.started", {"purpose": "answer", "retry": True}),
        _event("model.thinking.started", {"purpose": "answer"}),
    ]
    _enrich_trace([], llms, events)

    assert [item["retry_count"] for item in llms] == [0, 1, 2, 0]
