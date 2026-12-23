"""ReportGenerator plan-execute（Task 8）：确定性 Fake LLM / Fake 工具 / Fake 存储。"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any

import pytest
from stock_contracts.chat.dto import Citation, LlmResult, ToolResult
from stock_contracts.chat.enums import ChatStatus, DegradeReason, ToolSource
from stock_contracts.chat.tools import ToolCall, ToolContext, ToolSpec
from stock_contracts.clock import FrozenClock
from stock_delivery.chat.provider import FakeProvider, LlmError
from stock_delivery.chat.tools import ToolExecutor, ToolRegistry
from stock_delivery.reports import ReportGenerator, ReportRequest
from stock_delivery.reports.generator import (
    _compact_results,
    _compute_data_as_of,
    _previous_period,
)
from stock_platform.config import Settings

pytestmark = pytest.mark.no_db

_MONTHLY_TEMPLATE = """# 月报
1. 调用 load_report 读取 last_month 报告，与本期对比。
2. 用绩效指标与回合数据说明本月表现。
"""


class _FakeChat:
    def __init__(self) -> None:
        self.turns: list[dict[str, Any]] = []
        self.messages: list[dict[str, Any]] = []
        self.turn_updates: list[dict[str, Any]] = []
        self.tool_calls: list[dict[str, Any]] = []
        self.llm_calls: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []

    async def get_or_create_conversation(
        self, user_id: uuid.UUID, *, kind: str = "chat", window_turns: int = 10
    ) -> tuple[Mapping[str, Any], bool]:
        assert kind == "report"
        return {"id": "cnv_report"}, True

    async def create_turn(
        self,
        *,
        user_id: uuid.UUID,
        conversation_id: str,
        question: str,
        user_message_id: str | None = None,
        context_manifest: dict[str, Any] | None = None,
        turn_id: str | None = None,
    ) -> Mapping[str, Any]:
        turn = {"id": turn_id or f"trn_{len(self.turns) + 1}", "question": question}
        self.turns.append(turn)
        return turn

    async def append_message(
        self,
        *,
        user_id: uuid.UUID,
        conversation_id: str,
        turn_id: str,
        role: str,
        content: str,
        content_json: dict[str, Any] | None = None,
        token_count: int = 0,
        status: str = "ok",
    ) -> Mapping[str, Any]:
        message = {"id": f"msg_{len(self.messages) + 1}", "role": role, "content": content}
        self.messages.append(message)
        return message

    async def update_turn(self, user_id: uuid.UUID, turn_id: str, **fields: Any) -> None:
        self.turn_updates.append({"turn_id": turn_id, **fields})

    async def record_tool_call(
        self,
        *,
        user_id: uuid.UUID,
        turn_id: str,
        seq: int,
        tool_name: str,
        args: dict[str, Any],
        result: dict[str, Any],
        status: str,
        error_code: str | None = None,
        row_count: int = 0,
        result_bytes: int = 0,
        latency_ms: int = 0,
    ) -> str:
        self.tool_calls.append(
            {
                "tool_name": tool_name,
                "args": args,
                "result": result,
                "status": status,
                "error_code": error_code,
                "latency_ms": latency_ms,
            }
        )
        return f"tcl_{len(self.tool_calls)}"

    async def record_llm_call(
        self,
        *,
        user_id: uuid.UUID,
        turn_id: str,
        seq: int,
        purpose: str,
        provider: str,
        model: str,
        prompt_version: str | None,
        request: dict[str, Any],
        response: dict[str, Any],
        prompt_tokens: int | None,
        completion_tokens: int | None,
        total_tokens: int | None,
        latency_ms: int,
        status: str,
        error_code: str | None = None,
    ) -> str:
        self.llm_calls.append(
            {
                "purpose": purpose,
                "status": status,
                "error_code": error_code,
                "request": request,
                "response": response,
            }
        )
        return f"llm_{len(self.llm_calls)}"

    async def append_event(
        self,
        *,
        user_id: uuid.UUID,
        turn_id: str,
        seq: int,
        kind: str,
        phase: str,
        payload: dict[str, Any],
    ) -> Mapping[str, Any]:
        self.events.append({"kind": kind, "phase": phase, "payload": payload})
        return {"id": f"evt_{len(self.events)}"}


class _FakeReportStore:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def create_pending(self, **kwargs: Any) -> Mapping[str, Any]:
        self.calls.append(("create_pending", kwargs))
        return kwargs

    async def bind_turn(self, user_id: uuid.UUID, report_id: str, turn_id: str) -> None:
        self.calls.append(("bind_turn", {"report_id": report_id, "turn_id": turn_id}))

    async def mark_running(
        self, user_id: uuid.UUID, report_id: str, *, started_at: datetime
    ) -> None:
        self.calls.append(("mark_running", {"report_id": report_id}))

    async def mark_succeeded(
        self,
        user_id: uuid.UUID,
        report_id: str,
        *,
        data_as_of: date | None,
        finished_at: datetime,
    ) -> None:
        self.calls.append(("mark_succeeded", {"report_id": report_id, "data_as_of": data_as_of}))

    async def mark_failed(
        self, user_id: uuid.UUID, report_id: str, *, error: str, finished_at: datetime
    ) -> None:
        self.calls.append(("mark_failed", {"report_id": report_id, "error": error}))

    async def get_for_user(self, user_id: uuid.UUID, report_id: str) -> Mapping[str, Any] | None:
        return None

    async def list_latest_per_period(
        self, user_id: uuid.UUID, report_type: str, *, limit: int = 2, limit_periods: int = 12
    ) -> Sequence[Mapping[str, Any]]:
        return []

    async def list_all_for_period(
        self, user_id: uuid.UUID, report_type: str, period: str
    ) -> Sequence[Mapping[str, Any]]:
        return []

    async def get_latest_succeeded_for_period(
        self, user_id: uuid.UUID, report_type: str, period: str
    ) -> Mapping[str, Any] | None:
        return None


_LOAD_SPEC = ToolSpec(
    id="builtin.load_report",
    name="load_report",
    title="复盘报告",
    description="读取上期报告正文",
    when_to_use="与上期对比",
    input_schema={
        "type": "object",
        "properties": {"type": {"type": "string"}, "period": {"type": "string"}},
        "required": ["type", "period"],
    },
)
_PERF_SPEC = ToolSpec(
    id="builtin.performance_metrics",
    name="performance_metrics",
    title="绩效指标",
    description="收益率/胜率",
    when_to_use="绩效",
    input_schema={
        "type": "object",
        "properties": {"period": {"type": "string"}},
    },
)
_DQ_SPEC = ToolSpec(
    id="builtin.data_quality",
    name="data_quality",
    title="数据质量",
    description="数据覆盖",
    when_to_use="覆盖检查",
    input_schema={
        "type": "object",
        "properties": {"period": {"type": "string"}},
    },
)
_TRADES_SPEC = ToolSpec(
    id="builtin.trades_query",
    name="trades_query",
    title="流水查询",
    description="交易流水",
    when_to_use="交易操作",
    input_schema={
        "type": "object",
        "properties": {
            "period": {"type": "string"},
            "mode": {"type": "string", "enum": ["summary", "full"]},
            "view": {"type": "string", "enum": ["default", "report"]},
        },
    },
)


class _Tools:
    source = ToolSource.BUILTIN

    def __init__(
        self,
        *,
        found: bool = True,
        coverage: Mapping[str, Any] | None = None,
    ) -> None:
        self.found = found
        self.coverage = coverage
        self.calls: list[ToolCall] = []

    async def list_tools(self, ctx: ToolContext) -> Sequence[ToolSpec]:
        return (_LOAD_SPEC, _PERF_SPEC)

    async def invoke(self, call: ToolCall, ctx: ToolContext) -> ToolResult:
        self.calls.append(call)
        citation = Citation(
            citation_id=f"c_{call.call_id}",
            label="指标",
            value_display="1,234.56",
            source_endpoint="GET /api/v1/performance",
            data_as_of=date(2026, 6, 30),
        )
        if call.tool_id == "builtin.data_quality":
            return ToolResult(
                tool="data_quality",
                status=ChatStatus.OK,
                data={"coverage": self.coverage or {"period_covered": True}},
                citations=(),
                data_as_of=date(2026, 6, 30),
                row_count=1,
            )
        if call.tool_id == "builtin.load_report":
            if not self.found:
                return ToolResult(
                    tool="load_report",
                    status=ChatStatus.OK,
                    data={"found": False, "type": "monthly", "reason": "not_found"},
                    citations=(),
                    row_count=0,
                )
            return ToolResult(
                tool="load_report",
                status=ChatStatus.OK,
                data={"found": True, "content": "上期收益 1,234.56 元"},
                citations=(citation,),
                data_as_of=date(2026, 5, 31),
                row_count=1,
            )
        return ToolResult(
            tool="performance_metrics",
            status=ChatStatus.OK,
            data={"win_ratio_pct": "55.00%", "total_profit": "1,234.56"},
            citations=(citation,),
            data_as_of=date(2026, 6, 30),
            row_count=1,
        )

    async def health(self, ctx: ToolContext) -> Any:
        return None


class _FailingProvider:
    provider = "fake"
    model = "fake-chat"

    async def complete_messages(
        self,
        *,
        purpose: str,
        messages: Sequence[Mapping[str, str]],
        max_tokens: int,
        json_mode: bool = True,
    ) -> LlmResult:
        raise LlmError(DegradeReason.LLM_UNAVAILABLE, "upstream boom")

    async def complete(
        self,
        *,
        purpose: str,
        system: str,
        user: str,
        max_tokens: int,
        json_mode: bool = True,
    ) -> LlmResult:
        return await self.complete_messages(
            purpose=purpose,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=max_tokens,
            json_mode=json_mode,
        )


def _plan(*steps: tuple[str, dict[str, Any]]) -> str:
    return json.dumps(
        {
            "steps": [{"tool": tool, "params": params, "rationale": ""} for tool, params in steps],
            "insufficient": False,
        }
    )


def _generator(
    settings: Settings,
    llm: Any,
    chat: _FakeChat,
    store: _FakeReportStore,
    *,
    tools: _Tools | None = None,
    event_sink: Any = None,
    extra_specs: Sequence[ToolSpec] = (),
) -> ReportGenerator:
    tools = tools or _Tools()
    registry = ToolRegistry()
    registry.register(_LOAD_SPEC, tools)  # type: ignore[arg-type]
    registry.register(_PERF_SPEC, tools)  # type: ignore[arg-type]
    for spec in extra_specs:
        registry.register(spec, tools)  # type: ignore[arg-type]
    return ReportGenerator(
        chat=chat,  # type: ignore[arg-type]
        report_store=store,  # type: ignore[arg-type]
        llm=llm,
        clock=FrozenClock(datetime(2026, 7, 2, 10, 0, tzinfo=UTC)),
        settings=settings,
        tool_registry=registry,
        tool_executor=ToolExecutor(max_calls_per_turn=8),
        event_sink=event_sink,
    )


def _request(cutoff: date | None = None) -> ReportRequest:
    return ReportRequest(
        user_id=uuid.uuid4(),
        report_id="rpt_1",
        report_type="monthly",
        period="2026-06",
        trigger="manual",
        skill_content=_MONTHLY_TEMPLATE,
        skill_hash="sha256:test",
        data_cutoff=cutoff,
    )


def test_compute_data_as_of_caps_to_cutoff() -> None:
    results = [{"data_as_of": "2026-06-30"}]
    assert _compute_data_as_of("2026-06", []) is None
    assert _compute_data_as_of("2026-06", results) == date(2026, 6, 30)
    assert _compute_data_as_of("2026-06", results, date(2026, 6, 15)) == date(2026, 6, 15)
    # 历史期间的期末早于截止日 → 仍取期末，不受影响
    assert _compute_data_as_of("2026-05", results, date(2026, 6, 15)) == date(2026, 5, 31)


def test_compact_results_caps_tool_data_as_of() -> None:
    compact = _compact_results(
        [{"tool": "trades_query", "status": "ok", "data_as_of": "2026-06-30", "data": {}}],
        data_cutoff=date(2026, 6, 15),
    )
    assert compact[0]["data_as_of"] == "2026-06-15"


async def test_data_as_of_capped_at_closed_trading_day(settings: Settings) -> None:
    llm = FakeProvider(
        [
            _plan(("builtin.performance_metrics", {"period": "2026-06"})),
            "本月胜率 55.00%。",
        ]
    )
    chat = _FakeChat()
    store = _FakeReportStore()
    result = await _generator(settings, llm, chat, store).generate(
        _request(cutoff=date(2026, 6, 15))
    )

    assert result.status == "succeeded"
    assert result.data_as_of == date(2026, 6, 15)
    succeeded = [call for call in store.calls if call[0] == "mark_succeeded"]
    assert succeeded and succeeded[0][1]["data_as_of"] == date(2026, 6, 15)


async def test_default_template_triggers_comparison(settings: Settings) -> None:
    settings.chat_timeline_enabled = True
    llm = FakeProvider(
        [
            _plan(
                ("builtin.load_report", {"type": "monthly", "period": "last_month"}),
                ("builtin.performance_metrics", {"period": "2026-06"}),
            ),
            "## 本月概览\n与上期相比，收益保持稳定（1,234.56 元），胜率 55.00%。",
        ]
    )
    chat = _FakeChat()
    store = _FakeReportStore()
    result = await _generator(settings, llm, chat, store).generate(_request())

    assert result.status == "succeeded"
    assert result.content
    assert "与上期相比" in result.content
    assert any(item["tool_name"] == "load_report" for item in chat.tool_calls)
    assert any(item["tool_name"] == "performance_metrics" for item in chat.tool_calls)
    tool_call = next(item for item in chat.tool_calls if item["tool_name"] == "performance_metrics")
    assert tool_call["status"] == "ok"
    assert tool_call["error_code"] is None
    assert isinstance(tool_call["result"], dict)
    compose = next(item for item in chat.llm_calls if item["purpose"] == "report.compose")
    assert compose["status"] == "ok"
    assert compose["request"]["messages"]
    assert compose["response"]["content"]
    assert any(kind == "report.completed" for kind in (e["kind"] for e in chat.events))
    succeeded = [call for call in store.calls if call[0] == "mark_succeeded"]
    assert succeeded and succeeded[0][1]["data_as_of"] == date(2026, 6, 30)
    assistant = [m for m in chat.messages if m["role"] == "assistant"]
    assert assistant and assistant[-1]["content"] == result.content


async def test_report_trades_query_uses_default_summary_mode(settings: Settings) -> None:
    """报告不再强制 trades_query 走 full：重写参数时不显式注入 mode，交由工具默认 summary。"""
    llm = FakeProvider(
        [
            _plan(("builtin.trades_query", {"period": "2026-06"})),
            "## 本月概览\n本月收益 1,234.56 元，胜率 55.00%。",
        ]
    )
    tools = _Tools()
    store = _FakeReportStore()
    result = await _generator(
        settings,
        llm,
        _FakeChat(),
        store,
        tools=tools,
        extra_specs=(_TRADES_SPEC,),
    ).generate(_request())

    assert result.status == "succeeded"
    call = next(item for item in tools.calls if item.tool_id == "builtin.trades_query")
    # generator 不注入 mode：工具侧按契约默认 summary 生效，避免报告静默拉全量逐笔。
    assert call.args.get("mode") is None
    assert call.args["view"] == "report"


async def test_report_generation_llm_failure_degrades(settings: Settings) -> None:
    chat = _FakeChat()
    store = _FakeReportStore()
    result = await _generator(settings, _FailingProvider(), chat, store).generate(_request())

    assert result.status == "failed"
    assert result.error and "boom" in result.error
    assert not [m for m in chat.messages if m["role"] == "assistant"]
    failed = [call for call in store.calls if call[0] == "mark_failed"]
    assert failed and "boom" in failed[0][1]["error"]


async def test_report_content_validation(settings: Settings) -> None:
    bad = "建议买入该股票，目标价 10 元。"
    llm = FakeProvider(
        [
            _plan(("builtin.performance_metrics", {"period": "2026-06"})),
            bad,
            bad,
        ]
    )
    chat = _FakeChat()
    store = _FakeReportStore()
    result = await _generator(settings, llm, chat, store).generate(_request())

    assert result.status == "failed"
    assert result.error and "banned_advice" in result.error
    assert not [m for m in chat.messages if m["role"] == "assistant"]
    assert any(call[0] == "mark_failed" for call in store.calls)


class _RetryThenOkProvider:
    """首次返回可重试错误，之后按脚本返回；用于验证重试留痕。"""

    provider = "fake"
    model = "fake-chat"

    def __init__(self, responses: Sequence[str]) -> None:
        self._responses = list(responses)
        self.calls = 0

    async def complete_messages(
        self,
        *,
        purpose: str,
        messages: Sequence[Mapping[str, str]],
        max_tokens: int,
        json_mode: bool = True,
    ) -> LlmResult:
        self.calls += 1
        if self.calls == 1:
            raw_request = {
                "purpose": purpose,
                "messages": [dict(item) for item in messages],
            }
            raise LlmError(
                DegradeReason.LLM_RATE_LIMITED,
                "rate limited",
                retryable=True,
                raw_request=raw_request,
                raw_response={"error": "rate limited"},
            )
        content = self._responses.pop(0)
        return LlmResult(
            content=content,
            provider=self.provider,
            model=self.model,
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
            latency_ms=1,
            raw_request={
                "purpose": purpose,
                "messages": [dict(item) for item in messages],
            },
            raw_response={"content": content},
        )

    async def complete(
        self,
        *,
        purpose: str,
        system: str,
        user: str,
        max_tokens: int,
        json_mode: bool = True,
    ) -> LlmResult:
        return await self.complete_messages(
            purpose=purpose,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=max_tokens,
            json_mode=json_mode,
        )


async def test_llm_retry_and_error_are_traced(settings: Settings) -> None:
    settings.llm_retry_on_429 = 1
    settings.llm_retry_backoff_seconds = 0.0
    llm = _RetryThenOkProvider(
        [
            _plan(("builtin.performance_metrics", {"period": "2026-06"})),
            "本月胜率 55.00%。",
        ]
    )
    chat = _FakeChat()
    store = _FakeReportStore()
    result = await _generator(settings, llm, chat, store).generate(_request())

    assert result.status == "succeeded"
    errors = [item for item in chat.llm_calls if item["status"] == "error"]
    assert errors
    assert errors[0]["error_code"] == DegradeReason.LLM_RATE_LIMITED.value
    assert errors[0]["response"]["error"] == "rate limited"
    succeeded = [item for item in chat.llm_calls if item["status"] == "ok"]
    assert succeeded[0]["request"]["messages"]
    assert succeeded[0]["response"]["content"]
    retry_events = [
        event
        for event in chat.events
        if event["kind"] == "model.thinking.started" and event["payload"].get("retry")
    ]
    assert retry_events


def test_plan_prompt_prioritizes_previous_report() -> None:
    """报告 plan 提示词：需要对比时优先读上期报告；规划上限 10 个工具。"""
    from stock_delivery.reports.prompts import PLAN_SYSTEM

    assert "builtin.load_report" in PLAN_SYSTEM
    assert "优先" in PLAN_SYSTEM
    assert "与上期报告的对比" in PLAN_SYSTEM
    assert '"maxItems": 10' in PLAN_SYSTEM
    assert "最多选择 10 个工具" in PLAN_SYSTEM


# ── 2026-12-15：tool_skipped 根因回归 + 实时进度出口 ──────────────────────


class _FakeSink:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def emit_event(self, event: Mapping[str, Any]) -> None:
        self.events.append(dict(event))


def test_previous_period_handles_monthly_and_annual() -> None:
    assert _previous_period("monthly", "2026-06") == "2026-05"
    assert _previous_period("monthly", "2026-01") == "2025-12"
    assert _previous_period("annual", "2026") == "2025"
    assert _previous_period("monthly", "bad") is None
    assert _previous_period("annual", "2026-06") is None


async def test_short_name_tools_are_resolved_not_skipped(settings: Settings) -> None:
    """默认模板写短名 `load_report`：必须解析到 `builtin.load_report`，不得 skip。"""
    settings.chat_timeline_enabled = True
    llm = FakeProvider(
        [
            _plan(
                ("load_report", {"type": "monthly", "period": "last_month"}),
                ("performance_metrics", {"period": "2026-06"}),
            ),
            "本月胜率 55.00%。",
        ]
    )
    chat = _FakeChat()
    tools = _Tools()
    result = await _generator(settings, llm, chat, _FakeReportStore(), tools=tools).generate(
        _request()
    )

    assert result.status == "succeeded"
    assert [call.tool_id for call in tools.calls] == [
        "builtin.load_report",
        "builtin.performance_metrics",
    ]
    assert not [e for e in chat.events if e["kind"] == "report.plan.tool_skipped"]


async def test_unknown_tool_still_emits_skipped(settings: Settings) -> None:
    settings.chat_timeline_enabled = True
    llm = FakeProvider(
        [
            _plan(("not_a_real_tool", {})),
            "本月胜率 55.00%。",
        ]
    )
    chat = _FakeChat()
    result = await _generator(settings, llm, chat, _FakeReportStore()).generate(_request())

    assert result.status == "succeeded"
    skipped = [e for e in chat.events if e["kind"] == "report.plan.tool_skipped"]
    assert skipped and skipped[0]["payload"]["tool"] == "not_a_real_tool"
    assert skipped[0]["payload"]["reason"] == "not_in_catalog"


async def test_unregistered_steps_do_not_consume_tool_budget(settings: Settings) -> None:
    """计划里混入已下线工具时不占预算；排在末尾的 load_report 必须执行。"""
    settings.chat_timeline_enabled = True
    steps: list[tuple[str, dict[str, Any]]] = [
        ("attribution_summary", {"period": "2026-06"}),
        ("sector_exposure", {"period": "2026-06"}),
    ]
    steps += [("performance_metrics", {"period": "2026-06"})] * 6
    steps.append(("load_report", {"type": "monthly", "period": "last_month"}))
    llm = FakeProvider([_plan(*steps), "本月胜率 55.00%。"])
    chat = _FakeChat()
    tools = _Tools()
    result = await _generator(settings, llm, chat, _FakeReportStore(), tools=tools).generate(
        _request()
    )

    assert result.status == "succeeded"
    assert tools.calls[-1].tool_id == "builtin.load_report"
    reasons = {
        e["payload"]["tool"]: e["payload"]["reason"]
        for e in chat.events
        if e["kind"] == "report.plan.tool_skipped"
    }
    assert reasons == {
        "attribution_summary": "not_in_catalog",
        "sector_exposure": "not_in_catalog",
    }


async def test_budget_exhausted_is_reported(settings: Settings) -> None:
    settings.chat_timeline_enabled = True
    settings.report_generate_max_tool_calls = 1
    llm = FakeProvider(
        [
            _plan(
                ("performance_metrics", {"period": "2026-06"}),
                ("load_report", {"type": "monthly", "period": "last_month"}),
            ),
            "本月胜率 55.00%。",
        ]
    )
    chat = _FakeChat()
    result = await _generator(settings, llm, chat, _FakeReportStore()).generate(_request())

    assert result.status == "succeeded"
    skipped = [e for e in chat.events if e["kind"] == "report.plan.tool_skipped"]
    assert [e["payload"] for e in skipped] == [
        {"tool": "load_report", "reason": "budget_exhausted"}
    ]


async def test_relative_period_anchored_to_report_period(settings: Settings) -> None:
    """生成 2026-06 月报时 `last_month` 必须锚定 2026-05，而不是按今天解析。"""
    llm = FakeProvider(
        [
            _plan(("load_report", {"type": "monthly", "period": "last_month"})),
            "本月胜率 55.00%。",
        ]
    )
    tools = _Tools()
    result = await _generator(settings, llm, _FakeChat(), _FakeReportStore(), tools=tools).generate(
        _request()
    )

    assert result.status == "succeeded"
    assert tools.calls[0].args["period"] == "2026-05"
    assert tools.calls[0].args["type"] == "monthly"


async def test_relative_period_crosses_year_boundary(settings: Settings) -> None:
    llm = FakeProvider(
        [
            _plan(("load_report", {"type": "monthly", "period": "prev_year"})),
            "本月胜率 55.00%。",
        ]
    )
    tools = _Tools()
    request = ReportRequest(
        user_id=uuid.uuid4(),
        report_id="rpt_1",
        report_type="monthly",
        period="2026-01",
        trigger="manual",
        skill_content=_MONTHLY_TEMPLATE,
    )
    result = await _generator(settings, llm, _FakeChat(), _FakeReportStore(), tools=tools).generate(
        request
    )

    assert result.status == "succeeded"
    assert tools.calls[0].args["period"] == "2025-12"


async def test_missing_previous_report_is_not_skipped(settings: Settings) -> None:
    """无上期报告：工具正常执行返回 found=false，语义上不得误报 skipped。"""
    settings.chat_timeline_enabled = True
    llm = FakeProvider(
        [
            _plan(("load_report", {"type": "monthly", "period": "last_month"})),
            "本月胜率 55.00%。",
        ]
    )
    chat = _FakeChat()
    tools = _Tools(found=False)
    result = await _generator(settings, llm, chat, _FakeReportStore(), tools=tools).generate(
        _request()
    )

    assert result.status == "succeeded"
    assert tools.calls and tools.calls[0].tool_id == "builtin.load_report"
    assert not [e for e in chat.events if e["kind"] == "report.plan.tool_skipped"]
    assert any(item["tool_name"] == "load_report" for item in chat.tool_calls)


async def test_progress_sink_receives_events_even_without_timeline(settings: Settings) -> None:
    settings.chat_timeline_enabled = False
    sink = _FakeSink()
    llm = FakeProvider(
        [
            _plan(("load_report", {"type": "monthly", "period": "last_month"})),
            "本月胜率 55.00%。",
        ]
    )
    chat = _FakeChat()
    result = await _generator(settings, llm, chat, _FakeReportStore(), event_sink=sink).generate(
        _request()
    )

    assert result.status == "succeeded"
    kinds = [event["kind"] for event in sink.events]
    assert "report.started" in kinds
    assert "report.plan.created" in kinds
    assert "report.completed" in kinds
    assert all(event["message"] for event in sink.events)
    assert all(event["report_id"] == "rpt_1" for event in sink.events)
    assert all(event["period"] == "2026-06" for event in sink.events)
    # 关闭 timeline 时只外推、不落内存留痕
    assert chat.events == []


# ── P0：覆盖闸门 / 真数字校验 / 截断重试 ─────────────────────────


async def test_fabricated_number_is_rejected(settings: Settings) -> None:
    """正文出现工具结果之外的数字 → unknown_number，重试 1 次仍失败则 failed。"""
    bad = "## 本月概览\n本月胜率 77.00%，与工具结果不符。"
    llm = FakeProvider(
        [
            _plan(("builtin.performance_metrics", {"period": "2026-06"})),
            bad,
            bad,
        ]
    )
    chat = _FakeChat()
    store = _FakeReportStore()
    result = await _generator(settings, llm, chat, store).generate(_request())

    assert result.status == "failed"
    assert result.error and "unknown_number" in result.error
    assert not [m for m in chat.messages if m["role"] == "assistant"]
    assert any(call[0] == "mark_failed" for call in store.calls)


async def test_fabricated_number_can_be_repaired_on_retry(settings: Settings) -> None:
    """第一次编造数字失败，第二次改为工具结果内数字 → 成功（仅重试 1 次）。"""
    llm = FakeProvider(
        [
            _plan(("builtin.performance_metrics", {"period": "2026-06"})),
            "本月胜率 77.00%。",
            "本月胜率 55.00%。",
        ]
    )
    chat = _FakeChat()
    result = await _generator(settings, llm, chat, _FakeReportStore()).generate(_request())

    assert result.status == "succeeded"
    assert "55.00%" in result.content


class _FinishReasonProvider:
    """返回带 finish_reason 的 LlmResult（模拟输出被 max_tokens 截断）。"""

    provider = "fake"
    model = "fake-chat"

    def __init__(self, responses: Sequence[tuple[str, str | None]]) -> None:
        self._responses = list(responses)

    async def complete_messages(
        self,
        *,
        purpose: str,
        messages: Sequence[Mapping[str, str]],
        max_tokens: int,
        json_mode: bool = True,
    ) -> LlmResult:
        content, finish_reason = self._responses.pop(0)
        return LlmResult(
            content=content,
            provider=self.provider,
            model=self.model,
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
            latency_ms=1,
            raw_request={"purpose": purpose, "messages": [dict(item) for item in messages]},
            raw_response={
                "content": content,
                "metadata": {"finish_reason": finish_reason} if finish_reason else {},
            },
        )

    async def complete(self, **kwargs: Any) -> LlmResult:
        raise NotImplementedError


async def test_truncated_output_is_retried_then_fails(settings: Settings) -> None:
    llm = _FinishReasonProvider(
        [
            (_plan(("builtin.performance_metrics", {"period": "2026-06"})), None),
            ("## 本月概览\n本月胜率 55.00%", "length"),
            ("## 本月概览\n本月胜率 55.00%", "length"),
        ]
    )
    chat = _FakeChat()
    store = _FakeReportStore()
    result = await _generator(settings, llm, chat, store).generate(_request())

    assert result.status == "failed"
    assert result.error and "truncated_output" in result.error
    assert not [m for m in chat.messages if m["role"] == "assistant"]
    assert any(call[0] == "mark_failed" for call in store.calls)


async def test_period_coverage_gate_generates_empty_period_report(settings: Settings) -> None:
    """本期没有任何账单数据 → 不失败；按「本期内没有任何操作」生成，正文顶部加引用提示。"""
    coverage = {
        "period": "2026-06",
        "period_start": "2026-06-01",
        "period_end": "2026-06-30",
        "period_covered": False,
        "status": "insufficient",
        "has_period_data": False,
        "reason": "账单止于 2026-05-20，未覆盖本期开始 2026-06-01。",
        "what_to_do": "先导入 2026-06 账单（需覆盖 2026-06-01 至 2026-06-30），再重新生成报告。",
    }
    tools = _Tools(coverage=coverage)
    llm = FakeProvider(
        [
            _plan(("builtin.performance_metrics", {"period": "2026-06"})),
            "## 本月概览\n本期没有交易操作，账户保持平稳。",
        ]
    )
    chat = _FakeChat()
    store = _FakeReportStore()
    result = await _generator(
        settings, llm, chat, store, tools=tools, extra_specs=(_DQ_SPEC,)
    ).generate(_request())

    assert result.status == "succeeded"
    # 正文顶部固定是 Markdown 引用提示。
    assert result.content.startswith("> 本期没有账单数据")
    assistant = [m for m in chat.messages if m["role"] == "assistant"]
    assert assistant and assistant[-1]["content"].startswith("> 本期没有账单数据")
    # compose 提示明确要求按「本期内没有任何操作」生成。
    compose = next(call for call in llm.calls if call["purpose"] == "report.compose")
    assert "本期内没有任何操作" in compose["messages"][1]["content"]
    assert not [call for call in store.calls if call[0] == "mark_failed"]


async def test_period_coverage_gate_allows_covered_period(settings: Settings) -> None:
    tools = _Tools(coverage={"period_covered": True, "status": "ok"})
    llm = FakeProvider(
        [
            _plan(("builtin.performance_metrics", {"period": "2026-06"})),
            "本月胜率 55.00%。",
        ]
    )
    result = await _generator(
        settings, llm, _FakeChat(), _FakeReportStore(), tools=tools, extra_specs=(_DQ_SPEC,)
    ).generate(_request())

    assert result.status == "succeeded"
    assert tools.calls and tools.calls[0].tool_id == "builtin.data_quality"


async def test_partial_coverage_uses_bill_cutoff_and_notes_it(settings: Settings) -> None:
    """本期有账单但未覆盖期末 → 正常生成；正文标注账单止日，data_as_of 仍按资产表口径。"""
    coverage = {
        "period": "2026-06",
        "period_start": "2026-06-01",
        "period_end": "2026-06-30",
        "period_covered": False,
        "status": "insufficient",
        "has_period_data": True,
        "data_cutoff": "2026-06-15",
        "bill_end": "2026-06-15",
        "reason": "账单止于 2026-06-15，本期需覆盖到 2026-06-30。",
        "what_to_do": "先导入 2026-06 账单（需覆盖到 2026-06-30）。",
    }
    tools = _Tools(coverage=coverage)
    llm = FakeProvider(
        [
            _plan(("builtin.performance_metrics", {"period": "2026-06"})),
            "本月胜率 55.00%。",
        ]
    )
    chat = _FakeChat()
    store = _FakeReportStore()
    result = await _generator(
        settings, llm, chat, store, tools=tools, extra_specs=(_DQ_SPEC,)
    ).generate(_request(cutoff=date(2026, 6, 28)))

    assert result.status == "succeeded"
    # 资产表口径不被账单止日收窄：data_as_of = min(期末, 资产表截止日, 工具最新日)。
    assert result.data_as_of == date(2026, 6, 28)
    assistant = next(item for item in chat.messages if item["role"] == "assistant")
    assert "2026-06-15" in assistant["content"]
    assert "数据说明" in assistant["content"]
    compose = next(call for call in llm.calls if call["purpose"] == "report.compose")
    assert "2026-06-15" in compose["messages"][-1]["content"]
    succeeded = [call for call in store.calls if call[0] == "mark_succeeded"]
    assert succeeded and succeeded[0][1]["data_as_of"] == date(2026, 6, 28)


# ── 2026-12-15 P1：证据包去噪 / 重试预算 ──────────────────────────


def test_compact_results_keeps_degradation_and_avoids_double_escaping() -> None:
    results = [
        {
            "tool": "rounds_query",
            "status": "degraded",
            "data_as_of": "2026-06-30",
            "row_count": 2,
            "truncated": True,
            "error_code": "TOOL_TIMEOUT",
            "missing": [{"code": "FLAG_STALE", "message": "旧阈值", "what_to_do": "重算"}],
            "data": {
                "period": "2026-06",
                "items": [{"security_name": "浦发银行", "flags": ["chase"]}],
            },
        }
    ]
    entry = _compact_results(results)[0]

    assert isinstance(entry["data"], dict)
    assert entry["missing"] == [{"code": "FLAG_STALE", "message": "旧阈值"}]
    assert entry["truncated"] is True
    assert entry["error_code"] == "TOOL_TIMEOUT"
    assert entry["row_count"] == 2
    # data 是对象而不是 JSON 字符串：整包序列化后不应出现 \" 转义。
    assert '\\"' not in json.dumps(entry, ensure_ascii=False)


def test_compact_results_zero_row_only_returns_summary() -> None:
    results = [
        {
            "tool": "trades_query",
            "status": "ok",
            "row_count": 0,
            "data": {
                "period": "2026-06",
                "items": [],
                "flag_glossary": [{"code": "chase", "label_zh": "追涨"}],
                "flag_config": {"window_trading_days": "5"},
                "summary": {"count": 0, "buy_amount": "0.00"},
            },
        }
    ]
    data = _compact_results(results)[0]["data"]

    assert "items" not in data
    assert "flag_glossary" not in data
    assert "flag_config" not in data
    assert data["summary"] == {"count": 0, "buy_amount": "0.00"}


def test_compact_results_keeps_head_and_tail_per_side_limit() -> None:
    """列表上限是单边条数：超过 2×N 取头尾各 N 条；不超过 2×N 原样保留。"""
    long_items = [{"index": i} for i in range(150)]
    mid_items = [{"index": i} for i in range(20)]
    results = [
        {"tool": "rounds_query", "status": "ok", "row_count": 150, "data": {"items": long_items}},
        {"tool": "rounds_query", "status": "ok", "row_count": 20, "data": {"items": mid_items}},
    ]
    long_data, mid_data = (_compact_results(results)[i]["data"] for i in range(2))

    # items 单边 10：150 条 → 前 10（0..9）+ 后 10（140..149）。
    assert [item["index"] for item in long_data["items"]] == list(range(10)) + list(range(140, 150))
    assert long_data["items_truncated"] is True
    # 正好 2×N（20 条）不截断，避免头尾重叠。
    assert [item["index"] for item in mid_data["items"]] == list(range(20))
    assert "items_truncated" not in mid_data


def _legacy_compact(results: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """改前实现（data 先 `json.dumps` 成字符串、6000 字截断），用于对比输入体积。"""
    out: list[dict[str, Any]] = []
    for item in results:
        text = json.dumps(item.get("data") or {}, ensure_ascii=False, default=str)
        if len(text) > 6000:
            text = text[:6000] + "…（已截断）"
        out.append({"tool": item.get("tool"), "status": item.get("status"), "data": text})
    return out


def _report_evidence() -> list[dict[str, Any]]:
    """典型月报证据包：净值逐日、持仓、回合/流水明细与词表、18 指标。"""
    points = [
        {
            "trade_date": f"2026-06-{day:02d}",
            "total_assets": f"{100_000 + day * 113}.45",
            "daily_return_pct": "0.12%",
            "daily_pnl": "113.45",
            "status": "ok",
        }
        for day in range(1, 31)
    ]
    glossary = [
        {"code": f"flag_{index}", "label_zh": f"旗标{index}", "description_zh": "说明文本" * 3}
        for index in range(10)
    ]
    rounds = [
        {
            "index": index,
            "security_code": f"60000{index}",
            "security_name": f"证券{index}",
            "status": "closed",
            "open_date": "2026-06-01",
            "close_date": "2026-06-20",
            "holding_trading_days": 12,
            "bucket": "short",
            "pnl": "1,234.56",
            "return_rate_pct": "5.00%",
            "flags": ["flag_0"],
            "status_counts": {"hit": 1},
        }
        for index in range(20)
    ]
    trades = [
        {
            "trade_date": f"2026-06-{index % 28 + 1:02d}",
            "security_code": f"60000{index % 10}",
            "security_name": f"证券{index % 10}",
            "side": "buy",
            "category_label": "买入",
            "quantity": "100",
            "price": "12.34",
            "amount": "1,234.00",
            "flags": ["flag_0"],
        }
        for index in range(50)
    ]
    metrics = [
        {
            "metric_id": f"perf.metric_{index}",
            "domain": "perf",
            "display_zh": f"指标{index}",
            "metric_hint_zh": "口径提示文本" * 2,
            "period": "2026-06",
            "window": {"kind": "month", "days": None, "label_zh": "本期（2026-06）"},
            "status": "ok",
            "sample_status": "ok",
            "value": "12.34%",
            "unit": "ratio",
            "n": 20,
            "n_pending": 0,
            "reason": None,
            "data_as_of": "2026-06-30",
        }
        for index in range(18)
    ]
    return [
        {
            "tool": "nav_summary",
            "status": "ok",
            "data_as_of": "2026-06-30",
            "row_count": len(points),
            "data": {
                "period": "2026-06",
                "period_start": "2026-06-01",
                "period_end": "2026-06-30",
                "points": points,
                "summary": {"latest_total_assets": "103,403.45", "days": len(points)},
                "data_as_of": "2026-06-30",
            },
        },
        {
            "tool": "portfolio_snapshot",
            "status": "ok",
            "data_as_of": "2026-06-30",
            "row_count": 6,
            "data": {
                "asset": {
                    "total_assets": "103,403.45",
                    "holdings": [
                        {
                            "security_code": f"60000{index}",
                            "security_name": f"证券{index}",
                            "quantity": "100",
                            "cost": "1,000.00",
                            "market_value": "1,100.00",
                            "weight_pct": "10.00%",
                        }
                        for index in range(6)
                    ],
                },
                "history": {
                    "win_ratio_pct": "55.00%",
                    "top_rounds": [
                        {"round_id": f"r{index}", "pnl": "500.00"} for index in range(8)
                    ],
                    "bottom_rounds": [
                        {"round_id": f"b{index}", "pnl": "-200.00"} for index in range(8)
                    ],
                },
            },
        },
        {
            "tool": "rounds_query",
            "status": "ok",
            "data_as_of": "2026-06-30",
            "row_count": len(rounds),
            "data": {
                "period": "2026-06",
                "items": rounds,
                "flag_glossary": glossary,
                "summary": {"swing": {"closed": 20, "win_rate_pct": "55.00%"}},
            },
        },
        {
            "tool": "trades_query",
            "status": "ok",
            "data_as_of": "2026-06-30",
            "row_count": len(trades),
            "data": {
                "period": "2026-06",
                "items": trades,
                "flag_glossary": glossary,
                "summary": {"count": 50, "buy_amount": "61,700.00"},
            },
        },
        {
            "tool": "performance_metrics",
            "status": "ok",
            "data_as_of": "2026-06-30",
            "row_count": len(metrics),
            "data": {"period": "2026-06", "items": metrics},
        },
    ]


def test_compact_results_reduces_compose_input(capsys: pytest.CaptureFixture[str]) -> None:
    """改前后 compose 输入字符数：目标降幅 ≥ 35%。"""
    evidence = _report_evidence()
    before = len(json.dumps(_legacy_compact(evidence), ensure_ascii=False, default=str))
    after = len(json.dumps(_compact_results(evidence), ensure_ascii=False, default=str))
    with capsys.disabled():
        print(f"[evidence] compose input chars: before={before} after={after}")
    assert after <= before * 0.65, (before, after)


async def test_validation_retry_is_capped_at_two_composes(settings: Settings) -> None:
    """校验失败只重试 1 次：最多 2 次 compose，不会出现第 3 次。"""
    llm = FakeProvider(
        [
            _plan(("builtin.performance_metrics", {"period": "2026-06"})),
            "本月胜率 77.00%。",
            "本月胜率 78.00%。",
            "本月胜率 79.00%。",
        ]
    )
    result = await _generator(settings, llm, _FakeChat(), _FakeReportStore()).generate(_request())

    assert result.status == "failed"
    compose_calls = [call for call in llm.calls if call["purpose"] == "report.compose"]
    assert len(compose_calls) == 2


async def test_retry_sends_only_errors_and_previous_draft(settings: Settings) -> None:
    """重试不整包重发证据：只回错误项 + 上一版正文。"""
    llm = FakeProvider(
        [
            _plan(("builtin.performance_metrics", {"period": "2026-06"})),
            "本月胜率 77.00%。",
            "本月胜率 55.00%。",
        ]
    )
    result = await _generator(settings, llm, _FakeChat(), _FakeReportStore()).generate(_request())

    assert result.status == "succeeded"
    compose_calls = [call for call in llm.calls if call["purpose"] == "report.compose"]
    assert len(compose_calls) == 2
    first_user = compose_calls[0]["messages"][-1]["content"]
    retry_user = compose_calls[1]["messages"][-1]["content"]
    assert "工具结果（JSON）" in first_user
    assert "工具结果（JSON）" not in retry_user
    assert "上一版正文" in retry_user
    assert "本月胜率 77.00%" in retry_user
    assert "unknown_number" in retry_user


def test_retry_skipped_when_budget_insufficient(settings: Settings) -> None:
    """剩余预算不足一次 LLM 调用时不再重试，避免重试必撞总超时。"""
    generator = _generator(settings, FakeProvider([]), _FakeChat(), _FakeReportStore())
    settings.llm_timeout_seconds = 90.0

    generator._deadline = time.monotonic() + 10
    assert generator.route_after_validate({"status": "failed", "retry_count": 1}) == "failed"
    assert generator._retry_budget_available() is False

    generator._deadline = time.monotonic() + 180
    assert generator.route_after_validate({"status": "failed", "retry_count": 1}) == "retry"


def test_default_timeout_budget_allows_two_composes() -> None:
    """默认单次 90s、总 240s：至少容纳 plan + 一次重试 compose。"""
    fields = Settings.model_fields
    llm_timeout = fields["llm_timeout_seconds"].default
    report_timeout = fields["report_generate_timeout_seconds"].default

    assert llm_timeout == 90.0
    assert report_timeout == 240.0
    assert report_timeout >= llm_timeout * 2


def test_compose_prompt_forbids_internal_identifiers() -> None:
    """compose 提示词硬约束：正文不得泄露工具名与字段路径，附录集中承载。"""
    from stock_delivery.reports.prompts import COMPOSE_SYSTEM

    assert "工具名" in COMPOSE_SYSTEM
    assert "字段路径" in COMPOSE_SYSTEM
    assert "反引号" in COMPOSE_SYSTEM
    assert "中文括号备注" in COMPOSE_SYSTEM
    assert "滚动窗口 60 交易日" in COMPOSE_SYSTEM

