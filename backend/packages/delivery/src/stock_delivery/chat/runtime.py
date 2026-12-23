"""单轮 LangGraph 运行时：上下文 → 理解 → 工具 → 模板/LLM → 校验 → 持久化。"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, is_dataclass, replace
from datetime import date, datetime
from enum import Enum
from typing import Any, Literal, NoReturn, cast

from pydantic import BaseModel, Field, ValidationError, field_validator
from stock_contracts.chat.catalog import MetricCatalogEntry
from stock_contracts.chat.dto import (
    AnswerDraft,
    Citation,
    Claim,
    ContextUsage,
    LlmResult,
    PeriodSpec,
    ResolvedEntity,
    ToolResult,
    Understanding,
)
from stock_contracts.chat.enums import ChatStatus, DegradeReason, Intent, ToolName
from stock_contracts.chat.ports import ChatDataPort
from stock_contracts.chat.tools import ToolCall, ToolContext
from stock_contracts.clock import Clock
from stock_platform.config import Settings
from stock_platform.obs import (
    CHAT_ANSWER_CALLS,
    CHAT_LLM_BUDGET_EXCEEDED,
    CHAT_PLANNER_DURATION,
    CHAT_PLANNER_TOTAL,
    get_logger,
)
from stock_platform.repositories.chat import ChatRepository

from .composer import compose
from .context import ContextBundle, ContextManager
from .prompts import ANSWER_NO_CITATIONS, ANSWER_SYSTEM, COMPRESS_SYSTEM
from .provider import LlmError, LlmProvider
from .state import ChatState
from .tools import (
    LlmPlanner,
    RulePlanner,
    ToolCatalog,
    ToolExecutor,
    ToolPlan,
    ToolRegistry,
    ToolTraceSink,
    prune_empty_fields,
)
from .understanding import UnderstandingService
from .validator import sanitize, validate


def to_jsonable(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if is_dataclass(value) and not isinstance(value, type):
        return to_jsonable(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(item) for item in value]
    return value


log = get_logger("stock_delivery.chat.runtime")

#: 单轮最多调用 answer 节点（LLM 作答）的次数：首答 + 1 次修正。
#: 不能只依赖 ``retry_count``——校验状态残留曾导致图内无限重试（2026-12-17 排障）。
_MAX_ANSWER_ATTEMPTS = 2

#: 规则 planner 的「无匹配能力」reason 是内部码，不能直接透给用户。
_PLAN_TEXT_FALLBACK = "这个问题暂时没有可用的查询能力；可以换个问法（如资产概览、期间收益、绩效指标）后重试。"


class TurnCancelledError(Exception):
    """用户主动停止当前轮次：在节点边界/长循环中抛出，跳过正常 persist 走取消落库。"""


def _understanding_payload(state: ChatState) -> dict[str, Any]:
    """state 中的 understanding 快照（dict）；缺失返回空 dict。"""
    return dict(state.get("understanding") or {})


def _template_markdown(state: ChatState) -> str:
    """state 中模板答案的 markdown 文本（dict 快照）。"""
    return str((state.get("template") or {}).get("answer_markdown") or "")


def _citations_from_state(state: ChatState) -> list[Citation]:
    """从 state 快照重建 Citation 列表（校验器需要对象；快照是 JSON dict）。"""
    items = state.get("citations") or []
    out: list[Citation] = []
    for item in items:
        raw_date = item.get("data_as_of")
        data_as_of = date.fromisoformat(raw_date) if isinstance(raw_date, str) else raw_date
        out.append(
            Citation(
                citation_id=str(item.get("citation_id") or ""),
                label=str(item.get("label") or ""),
                value_display=str(item.get("value_display") or ""),
                source_endpoint=str(item.get("source_endpoint") or ""),
                source_params=dict(item.get("source_params") or {}),
                definition_version=item.get("definition_version"),
                data_as_of=data_as_of,
                number=item.get("number"),
            )
        )
    return out


def _as_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def _context_usage_from_dict(data: Mapping[str, Any] | None) -> ContextUsage | None:
    if not data:
        return None
    return ContextUsage(
        window_turns=int(data.get("window_turns") or 0),
        included_turns=int(data.get("included_turns") or 0),
        estimated_input_tokens=int(data.get("estimated_input_tokens") or 0),
        actual_prompt_tokens=data.get("actual_prompt_tokens"),
        actual_completion_tokens=data.get("actual_completion_tokens"),
        compressed=bool(data.get("compressed")),
        context_truncated=bool(data.get("context_truncated")),
        summary_version=int(data.get("summary_version") or 0),
        compression_steps=tuple(data.get("compression_steps") or ()),
    )


def _bundle_from_state(state: ChatState) -> ContextBundle | None:
    data = state.get("bundle")
    if not isinstance(data, Mapping) or not data:
        return None
    usage = _context_usage_from_dict(data.get("usage"))
    if usage is None:
        usage = ContextUsage(window_turns=0, included_turns=0, estimated_input_tokens=0)
    history = [dict(item) for item in data.get("history") or [] if isinstance(item, Mapping)]
    return ContextBundle(
        summary=str(data.get("summary") or ""),
        focus=dict(data.get("focus") or {}),
        history=history,
        usage=usage,
    )


def _understanding_from_state(state: ChatState) -> Understanding | None:
    data = state.get("understanding")
    if not isinstance(data, Mapping) or not data:
        return None
    intents: list[Intent] = []
    for item in data.get("intents") or []:
        try:
            intents.append(Intent(item))
        except ValueError:
            continue
    raw_period = data.get("period")
    period: PeriodSpec | None = None
    if isinstance(raw_period, Mapping) and raw_period:
        period = PeriodSpec(
            kind=cast(Any, raw_period.get("kind") or "none"),
            value=raw_period.get("value"),
            start=_as_date(raw_period.get("start")),
            end=_as_date(raw_period.get("end")),
            label=raw_period.get("label"),
        )
    entities = tuple(
        ResolvedEntity(
            mention=str(item.get("mention") or ""),
            type=cast(Any, item.get("type") or "security"),
            resolved_id=str(item.get("resolved_id") or ""),
            resolved_name=item.get("resolved_name"),
            source=cast(Any, item.get("source") or "focus"),
            confidence=float(item.get("confidence") or 0.0),
        )
        for item in data.get("entities") or []
        if isinstance(item, Mapping)
    )
    return Understanding(
        intents=tuple(intents),
        confidence=float(data.get("confidence") or 0.0),
        period=period,
        entities=entities,
        resolved_query=str(data.get("resolved_query") or ""),
        needs_clarification=bool(data.get("needs_clarification")),
        clarification=data.get("clarification"),
        raw=dict(data.get("raw") or {}),
        constraints=dict(data.get("constraints") or {}),
        capability_hints=tuple(data.get("capability_hints") or ()),
        ambiguities=tuple(
            dict(item) for item in data.get("ambiguities") or [] if isinstance(item, Mapping)
        ),
        needs_citations=bool(data.get("needs_citations", True)),
    )


def _template_from_state(state: ChatState) -> AnswerDraft | None:
    data = state.get("template")
    if not isinstance(data, Mapping) or not data:
        return None
    claims = tuple(
        Claim(
            claim_id=str(item.get("claim_id") or ""),
            text=str(item.get("text") or ""),
            citation_ids=tuple(item.get("citation_ids") or ()),
        )
        for item in data.get("claims") or []
        if isinstance(item, Mapping)
    )
    raw_degrade = data.get("degrade_reason")
    try:
        status = ChatStatus(data.get("status") or "ok")
    except ValueError:
        status = ChatStatus.OK
    return AnswerDraft(
        answer_markdown=str(data.get("answer_markdown") or ""),
        claims=claims,
        used_citations=tuple(data.get("used_citations") or ()),
        confidence=cast(Any, data.get("confidence") or "medium"),
        followups=tuple(data.get("followups") or ()),
        status=status,
        degrade_reason=DegradeReason(raw_degrade) if raw_degrade else None,
        degrade_message=data.get("degrade_message"),
        what_to_do=data.get("what_to_do"),
        retryable=bool(data.get("retryable")),
        fallback=bool(data.get("fallback")),
        llm_used=bool(data.get("llm_used")),
        context_usage=_context_usage_from_dict(data.get("context_usage")),
    )


def _plan_from_state(state: ChatState) -> ToolPlan | None:
    data = state.get("last_plan")
    if not isinstance(data, Mapping) or not data:
        return None
    calls = tuple(
        ToolCall(
            call_id=str(item.get("call_id") or ""),
            tool_id=str(item.get("tool_id") or ""),
            args=dict(item.get("args") or {}),
            step=int(item.get("step") or 1),
            reason=item.get("reason"),
            depends_on=tuple(item.get("depends_on") or ()),
        )
        for item in data.get("calls") or []
        if isinstance(item, Mapping)
    )
    return ToolPlan(
        action=cast(Any, data.get("action") or "answer"),
        calls=calls,
        reason=data.get("reason"),
    )


def _resume_text(value: Any) -> str:
    """从 ``Command(resume=...)`` 的载荷里取出用户输入文本。"""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, Mapping):
        for key in ("text", "answer_text", "answer", "message"):
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                return item.strip()
    return ""


class ChatRuntime:
    def __init__(
        self,
        *,
        repo: ChatRepository,
        data_port: ChatDataPort,
        llm: LlmProvider,
        clock: Clock,
        settings: Settings,
        user_id: uuid.UUID,
        conversation: Mapping[str, Any],
        turn_id: str,
        question: str,
        user_message_id: str | None = None,
        tool_registry: ToolRegistry | None = None,
        tool_executor: ToolExecutor | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        llm_enabled: bool | None = None,
        metric_catalog: Sequence[MetricCatalogEntry] = (),
        cancel_event: asyncio.Event | None = None,
        checkpointer_enabled: bool = False,
    ) -> None:
        self.repo = repo
        self.data_port = data_port
        self.llm = llm
        self.clock = clock
        self.settings = settings
        #: 是否允许调用 LLM（按请求解析；缺省沿用 settings.llm_enabled）。
        self.llm_enabled = settings.llm_enabled if llm_enabled is None else llm_enabled
        self.user_id = user_id
        self.conversation = dict(conversation)
        self.turn_id = turn_id
        self.user_message_id = user_message_id
        self.question = question
        self.tool_registry = tool_registry
        self.tool_executor = tool_executor
        self.metric_catalog = tuple(metric_catalog)
        self.cancel_event = cancel_event
        self.checkpointer_enabled = checkpointer_enabled
        self._on_event = on_event
        self.context_manager = ContextManager(repo, settings, metric_catalog=self.metric_catalog)
        self.understanding_service = UnderstandingService(llm, clock)
        self._bundle: ContextBundle | None = None
        self._understanding: Understanding | None = None
        self._template: AnswerDraft | None = None
        self._citations: list[Citation] = []
        self._llm_seq = 0
        self._tool_seq = 0
        self._tool_logs: list[dict[str, Any]] = []
        self._llm_logs: list[dict[str, Any]] = []
        self._llm_used = False
        self._degrade_reason: DegradeReason | None = None
        self._last_plan: ToolPlan | None = None
        self._last_planner: str | None = None
        self._started = time.monotonic()
        self.assistant_message_id: str | None = None
        self._events: list[dict[str, Any]] = []
        self._event_seq = 0
        self._step = 1

    def _check_cancel(self) -> None:
        """协作式取消：节点边界与长循环中调用，命中即抛 TurnCancelledError。"""
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise TurnCancelledError()

    def _check_budget(self, purpose: str) -> None:
        """单轮 LLM 预算（调用次数 + 墙钟）：超限即降级，禁止继续放大请求。

        2026-12-17 事故：校验状态残留导致 answer 连续调用 32 次、耗时 408s。
        重试逻辑修好后仍需护栏，防止其它原因（模型超时/规划反复）再次放大。
        """
        limit = int(self.settings.chat_max_llm_calls_per_turn)
        if len(self._llm_logs) >= limit:
            self._trip_budget("calls", purpose, f"本轮 LLM 调用已达上限 {limit} 次")
        deadline = float(self.settings.chat_llm_budget_seconds)
        elapsed = time.monotonic() - self._started
        if deadline > 0 and elapsed > deadline:
            self._trip_budget("deadline", purpose, f"本轮耗时 {elapsed:.1f}s 超过预算 {deadline:.0f}s")

    def _trip_budget(self, kind: str, purpose: str, detail: str) -> NoReturn:
        CHAT_LLM_BUDGET_EXCEEDED.labels(reason=kind).inc()
        self._emit(
            "llm.budget.exceeded",
            "think",
            {"reason": kind, "purpose": purpose, "detail": detail},
        )
        log.warning("chat.llm.budget_exceeded", reason=kind, purpose=purpose, detail=detail)
        raise LlmError(DegradeReason.LLM_CALL_BUDGET_EXCEEDED, detail)

    def _tool_patch(self, results: Sequence[ToolResult]) -> dict[str, Any]:
        """工具节点统一出口：把结果/引用/计划/留痕写回 state（供 persist 与恢复消费）。"""
        return {
            "results": [to_jsonable(result) for result in results],
            "citations": [to_jsonable(citation) for citation in self._citations],
            "last_plan": to_jsonable(self._last_plan) if self._last_plan is not None else None,
            "last_planner": self._last_planner,
            "tool_logs": list(self._tool_logs),
            "llm_logs": list(self._llm_logs),
        }

    # ── 恢复：checkpoint 只含 state，新 runtime 需把 dataclass 与实例字段回灌 ──
    def restore_from_state(self, state: ChatState) -> None:
        """从 checkpoint 的 state 重建运行时内部对象（Phase 1 关键路径）。

        LangGraph 恢复时只还原 ``ChatState``；节点内部仍读 ``self._xxx``。
        未回灌会导致新实例的 ``_understanding`` 等为 None，节点直接崩或路由走偏。
        """
        self._bundle = _bundle_from_state(state)
        self._understanding = _understanding_from_state(state)
        self._template = _template_from_state(state)
        self._citations = _citations_from_state(state)
        self._last_plan = _plan_from_state(state)
        self._last_planner = state.get("last_planner")
        self._llm_used = bool(state.get("llm_used"))
        self._tool_logs = [dict(log) for log in state.get("tool_logs") or []]
        self._llm_logs = [dict(log) for log in state.get("llm_logs") or []]
        self._tool_seq = max((int(log.get("seq", 0)) for log in self._tool_logs), default=0)
        self._llm_seq = max((int(log.get("seq", 0)) for log in self._llm_logs), default=0)
        self._events = [dict(event) for event in state.get("events") or []]
        max_seq = max((int(event.get("seq", 0)) for event in self._events), default=0)
        self._event_seq = int(state.get("event_seq") or max_seq)
        raw_degrade = state.get("degrade_reason")
        if raw_degrade in {item.value for item in DegradeReason}:
            self._degrade_reason = DegradeReason(str(raw_degrade))
        question = state.get("question")
        if isinstance(question, str) and question:
            self.question = question
        # 恢复后重新计时，避免 latency 把暂停时长也算进去。
        self._started = time.monotonic()

    def events_snapshot(self) -> list[dict[str, Any]]:
        """当前事件列表快照（graph 节点出口写回 state）。"""
        return [dict(event) for event in self._events]

    @property
    def event_seq(self) -> int:
        return self._event_seq

    # ── nodes ──────────────────────────────────────────────
    async def load_context(self, state: ChatState) -> dict[str, Any]:
        self._check_cancel()
        self._emit("turn.started", "start", {"question_length": len(self.question)})
        bundle = await self.context_manager.build(
            self.user_id,
            self.conversation,
            self.question,
            compressor=self._compress if self.llm_enabled else None,
            exclude_message_id=self.user_message_id,
        )
        self._bundle = bundle
        return {
            "context": to_jsonable(bundle.usage),
            "bundle": to_jsonable(bundle),
            "llm_logs": list(self._llm_logs),
        }

    async def understand(self, state: ChatState) -> dict[str, Any]:
        self._check_cancel()
        assert self._bundle is not None
        self._emit("understanding.started", "understand", {})
        if not self.llm_enabled:
            understanding = self.understanding_service.fallback_understanding(
                self.question, self._bundle.focus
            )
            self._understanding = understanding
            self._emit_understanding_completed(understanding)
            return {
                "understanding": to_jsonable(understanding),
                "llm_used": self._llm_used,
                "llm_logs": list(self._llm_logs),
            }

        messages = self.context_manager.understanding_messages(self._bundle, self.question)
        try:
            result = await self._complete_with_retry(
                purpose="understanding",
                messages=messages,
                max_tokens=self.settings.llm_understanding_max_tokens,
                prompt_version="chat.understand.v4",
            )
            self._llm_used = True
            understanding = self.understanding_service.parse(
                result.content, question=self.question, focus=self._bundle.focus
            )
            if understanding.raw.get("fallback"):
                self._note_understanding_fallback(understanding, "structured_failure")
            self._understanding = understanding
            self._emit_understanding_completed(understanding)
            return {
                "understanding": to_jsonable(understanding),
                "llm_used": self._llm_used,
                "llm_logs": list(self._llm_logs),
            }
        except LlmError as exc:
            self._degrade_reason = exc.reason
            understanding = self.understanding_service.fallback_understanding(
                self.question, self._bundle.focus
            )
            self._note_understanding_fallback(understanding, "llm_error")
            self._understanding = understanding
            self._emit_understanding_completed(understanding)
            return {
                "understanding": to_jsonable(understanding),
                "degrade_reason": exc.reason.value,
                "llm_used": self._llm_used,
                "llm_logs": list(self._llm_logs),
            }
        except (json.JSONDecodeError, ValidationError, ValueError, TypeError) as exc:
            log.error(
                "chat.llm.bad_response",
                purpose="understanding",
                model=self.llm.model,
                error=str(exc)[:300],
            )
            self._degrade_reason = DegradeReason.LLM_BAD_RESPONSE
            understanding = self.understanding_service.fallback_understanding(
                self.question, self._bundle.focus
            )
            self._note_understanding_fallback(understanding, "bad_response")
            self._understanding = understanding
            self._emit_understanding_completed(understanding)
            return {
                "understanding": to_jsonable(understanding),
                "degrade_reason": DegradeReason.LLM_BAD_RESPONSE.value,
                "llm_used": self._llm_used,
                "llm_logs": list(self._llm_logs),
            }

    def _note_understanding_fallback(self, understanding: Understanding, reason: str) -> None:
        """理解阶段回退规则兜底时留痕：日志 + 时间线事件（原先静默，排查困难）。"""
        log.warning(
            "chat.understanding.fallback",
            reason=reason,
            confidence=understanding.confidence,
            intents=[item.value for item in understanding.intents],
        )
        self._emit(
            "understanding.fallback",
            "understand",
            {"reason": reason, "confidence": understanding.confidence},
        )

    def route_after_understand(self, state: ChatState) -> str:
        understanding = _understanding_payload(state)
        if not understanding or understanding.get("needs_clarification"):
            return "clarify"
        return "tools"

    def route_after_clarification(self, state: ChatState) -> str:
        """澄清节点出口：拿到补充后回 understand 重跑；超限/空输入则结束本轮。"""
        if state.get("status") == ChatStatus.ABORT.value:
            return "persist"
        return "understand"

    async def await_clarification(self, state: ChatState) -> dict[str, Any]:
        """澄清等待节点（仅启用 checkpointer 时挂入图）。

        - 首次进入：``interrupt(payload)`` 把提示写入 checkpoint 并挂起；
        - 用户提交 ``Command(resume=...)``：节点重跑，``interrupt`` 返回输入；
        - 把补充并入 ``self.question`` 并回到 ``understand`` 重跑；
        - 追问超过 ``CHAT_CLARIFY_MAX_ROUNDS`` 轮则结束本轮（abort + 提示重新提问）。
        """
        self._check_cancel()
        max_rounds = self.settings.chat_clarify_max_rounds
        count = int(state.get("clarify_count") or 0)
        if count >= max_rounds:
            content = "信息仍不足，已结束本次分析；请重新提问并补充更具体的时间范围或标的。"
            draft = AnswerDraft(
                answer_markdown=content,
                status=ChatStatus.ABORT,
                fallback=True,
                llm_used=self._llm_used,
                context_usage=self._bundle.usage if self._bundle else None,
            )
            self._template = draft
            self._emit("turn.clarification_exhausted", "clarify", {"rounds": count})
            return {
                "answer": to_jsonable(draft),
                "status": ChatStatus.ABORT.value,
                "pending_prompt": None,
            }
        understanding = self._understanding
        question = (
            understanding.clarification
            if understanding is not None and understanding.clarification
            else "请补充更具体的信息（例如时间范围或标的）"
        )
        prompt = {
            "turn_id": self.turn_id,
            "question": question,
            "options": to_jsonable(list(understanding.ambiguities))
            if understanding is not None
            else [],
            "round": count + 1,
            "max_rounds": max_rounds,
        }
        self._emit(
            "turn.needs_clarification",
            "clarify",
            {"question": question, "round": count + 1, "max_rounds": max_rounds},
        )
        from langgraph.types import interrupt

        user_input = interrupt(prompt)
        text = _resume_text(user_input)
        if not text:
            content = "未收到有效补充，已结束本次分析；请重新提问。"
            draft = AnswerDraft(
                answer_markdown=content,
                status=ChatStatus.ABORT,
                fallback=True,
                llm_used=self._llm_used,
                context_usage=self._bundle.usage if self._bundle else None,
            )
            self._template = draft
            return {
                "answer": to_jsonable(draft),
                "status": ChatStatus.ABORT.value,
                "pending_prompt": None,
            }
        merged = f"{self.question}（补充：{text}）"
        self.question = merged
        self._understanding = None
        self._template = None
        self._emit("turn.clarification_received", "clarify", {"round": count + 1})
        return {
            "question": merged,
            "clarify_count": count + 1,
            "pending_prompt": None,
            "understanding": {},
            "template": None,
            "answer": {},
            "status": ChatStatus.OK.value,
            "degrade_reason": None,
            "validation_errors": [],
            "validation_warnings": [],
            "retry_count": 0,
        }

    async def execute_tools(self, state: ChatState) -> dict[str, Any]:
        self._check_cancel()
        assert self._understanding is not None
        if self.tool_registry is not None and self.tool_executor is not None:
            platform_results = await self._execute_via_tool_platform()
            if platform_results:
                self._citations = _number_citations(
                    [citation for result in platform_results for citation in result.citations]
                )
                return self._tool_patch(platform_results)
            # 设计 §5.6：planner 决定不调工具（answer/clarify，或 call 但零调用）时
            # 不回落 legacy 工具链——此时 compose 直接返回规划输出。
            if self._last_plan is not None and (
                self._last_plan.action != "call" or not self._last_plan.calls
            ):
                return self._tool_patch([])
        tools = _tools_for(self._understanding)
        self._emit(
            "plan.created",
            "plan",
            {
                "planner": "legacy",
                "calls": [
                    {"tool_id": f"builtin.{tool.value}", "tool": tool.value, "source": "builtin"}
                    for tool, _ in tools
                ],
            },
        )
        results: list[ToolResult] = []
        for tool, args in tools:
            self._check_cancel()
            self._tool_seq += 1
            self._emit(
                "tool.call.started",
                "execute",
                {
                    "call_id": f"call_{self._tool_seq}",
                    "tool_id": f"builtin.{tool.value}",
                    "tool": tool.value,
                    "title": tool.value,
                    "source": "builtin",
                },
            )
            started = time.monotonic()
            result = await self.data_port.invoke(tool, args)
            latency = int((time.monotonic() - started) * 1000)
            result = ToolResult(
                tool=result.tool,
                status=result.status,
                data=result.data,
                citations=result.citations,
                data_as_of=result.data_as_of,
                definition_version=result.definition_version,
                missing=result.missing,
                truncated=result.truncated,
                row_count=result.row_count,
                latency_ms=latency,
                error_code=result.error_code,
            )
            self._record_tool(tool, args, result, latency)
            self._emit(
                "tool.call.succeeded"
                if result.status is not ChatStatus.ERROR
                else "tool.call.failed",
                "execute",
                {
                    "call_id": f"call_{self._tool_seq}",
                    "tool_id": f"builtin.{tool.value}",
                    "tool": tool.value,
                    "title": tool.value,
                    "source": "builtin",
                    "status": result.status.value,
                    "row_count": result.row_count,
                    "latency_ms": latency,
                    "error_code": result.error_code,
                },
            )
            results.append(result)
        self._citations = _number_citations(
            [citation for result in results for citation in result.citations]
        )
        return self._tool_patch(results)

    async def _execute_via_tool_platform(self) -> list[ToolResult]:
        assert self._understanding is not None
        assert self.tool_registry is not None
        assert self.tool_executor is not None
        ctx = ToolContext(
            user_id=self.user_id,
            request_id=self.turn_id,
            turn_id=self.turn_id,
            scopes=frozenset({"read"}),
            deadline=time.monotonic() + self.settings.chat_turn_deadline_seconds,
        )
        catalog = await self.tool_registry.snapshot(ctx, include_external=False)
        plan, planner_name, meta = await self._select_and_plan(catalog)
        self._last_plan = plan
        self._last_planner = planner_name
        self._record_plan_metric(planner_name, meta)
        self._emit(
            "plan.created",
            "plan",
            {
                "planner": planner_name,
                "action": plan.action,
                "reason": plan.reason,
                "repairs": meta.get("repairs", 0),
                "fallback": meta.get("fallback", False),
                "calls": [
                    {
                        "tool_id": call.tool_id,
                        "args_summary": _args_summary(call.args),
                        "source": "builtin",
                    }
                    for call in plan.calls
                ],
            },
        )
        if plan.action != "call" or not plan.calls:
            return []
        trace = _RuntimeToolTrace(self)
        return await self.tool_executor.execute(plan.calls, catalog, ctx, trace=trace)

    async def _select_and_plan(self, catalog: ToolCatalog) -> tuple[ToolPlan, str, dict[str, Any]]:
        """按 CHAT_PLANNER_MODE 选择 Planner；LLM 失败时 LlmPlanner 内部回退 RulePlanner。"""
        assert self._understanding is not None
        mode = self.settings.chat_planner_mode
        use_llm = (mode == "llm") or (mode == "auto" and self.llm_enabled)
        planner_name = "llm" if use_llm else "rules"
        meta: dict[str, Any] = {"repairs": 0, "fallback": False, "duration_s": 0.0}
        self._emit(
            "plan.started",
            "plan",
            {"planner": planner_name, "mode": mode, "tool_count": len(catalog.tools)},
        )

        def _capture(kind: str, payload: Mapping[str, Any]) -> None:
            if kind == "plan.repair":
                meta["repairs"] = max(meta["repairs"], int(payload.get("attempt", 0)))
            elif kind == "plan.fallback":
                meta["fallback"] = True
            self._emit(kind, "plan", dict(payload))

        t0 = time.monotonic()
        try:
            if use_llm:
                planner = LlmPlanner(
                    self._complete_with_retry,
                    max_tokens=self.settings.chat_planner_llm_max_tokens,
                    max_repair_attempts=self.settings.chat_planner_max_repair,
                )
                plan = await planner.plan(
                    self._understanding,
                    catalog,
                    metric_catalog=self.metric_catalog,
                    on_event=_capture,
                )
                # 设计 §5.6：llm 模式失败不回落 RulePlanner，改为 clarify/降级。
                if mode == "llm" and meta.get("fallback"):
                    plan = ToolPlan(
                        action="clarify",
                        calls=(),
                        reason=plan.reason or "规划失败，请补充更具体的信息",
                    )
            else:
                plan = RulePlanner().plan(self._understanding, catalog)
        finally:
            meta["duration_s"] = round(time.monotonic() - t0, 4)
        return plan, planner_name, meta

    def _record_plan_metric(self, planner_name: str, meta: dict[str, Any]) -> None:
        if planner_name == "rules":
            result = "rules"
        elif meta.get("fallback"):
            result = "fallback"
        elif meta.get("repairs", 0) > 0:
            result = "repaired"
        else:
            result = "success"
        CHAT_PLANNER_TOTAL.labels(mode=planner_name, result=result).inc()
        CHAT_PLANNER_DURATION.labels(mode=planner_name).observe(float(meta.get("duration_s", 0.0)))

    def _plan_direct_answer(self) -> str | None:
        """planner 没产出工具调用时，直接作为回答的文本；None 表示仍需模板+LLM 作答。

        - LLM planner：`action=answer/clarify` 的 `reason` 就是模型的规划输出，直接返回；
        - 规则 planner：`reason` 是内部码（「当前工具目录没有匹配的能力」），
          不能透给用户，换成可读提示。
        """
        plan = self._last_plan
        if plan is None:
            return None
        if plan.action == "call" and plan.calls:
            return None
        reason = (plan.reason or "").strip()
        if self._last_planner == "llm":
            return reason or _PLAN_TEXT_FALLBACK
        return _PLAN_TEXT_FALLBACK

    async def compose(self, state: ChatState) -> dict[str, Any]:
        self._check_cancel()
        assert self._understanding is not None and self._bundle is not None
        direct = self._plan_direct_answer()
        if direct is not None:
            # planner 已判定「不取数」：直接返回规划输出，跳过模板与 answer/validate。
            # 避免把无需工具/超纲问题误呈现为「取数失败」并触发无意义的 LLM 重试
            # （2026-12-17 排障）。
            draft = AnswerDraft(
                answer_markdown=direct,
                status=ChatStatus.OK,
                fallback=False,
                llm_used=self._llm_used,
                context_usage=self._bundle.usage if self._bundle else None,
            )
            self._template = draft
            return {
                "answer": to_jsonable(draft),
                "status": draft.status.value,
                "template": to_jsonable(draft),
            }
        self._emit("answer.started", "answer", {"template": True})
        results = state.get("results") or []
        parsed = [_result_from_dict(item) for item in results]
        template = compose(
            question=self.question,
            understanding=self._understanding,
            results=parsed,
            context=self._bundle,
        )
        self._template = template
        return {
            "answer": to_jsonable(template),
            "status": template.status.value,
            "template": to_jsonable(template),
        }

    def route_after_compose(self, state: ChatState) -> str:
        if self._plan_direct_answer() is not None:
            # 规划输出（无工具调用）直接作答，无需数字校验与 LLM 改写。
            return "persist"
        understanding = _understanding_payload(state)
        if not self.llm_enabled or not understanding:
            return "validate"
        if understanding.get("needs_clarification"):
            return "validate"
        return "answer"

    async def answer(self, state: ChatState) -> dict[str, Any]:
        self._check_cancel()
        assert self._understanding is not None and self._template is not None
        attempts = int(state.get("answer_attempts") or 0) + 1
        evidence: dict[str, Any] = {
            "question": self.question,
            "resolved_query": self._understanding.resolved_query,
            "intents": [item.value for item in self._understanding.intents],
            "status": self._template.status.value,
            "results": _compact_results_for_llm(
                state.get("results") or [], state.get("tool_logs") or []
            ),
        }
        system_prompt = ANSWER_SYSTEM
        if self._understanding.needs_citations and self._citations:
            citations, sources = _citations_for_llm(self._citations)
            evidence["citations"] = citations
            evidence["citation_sources"] = sources
        else:
            # 语义上无需引用，或证据包没有可引用值（如指标样本不足 value=None 时
            # 工具返回 citations=[]）：一律按无引用作答，避免模型编造 [[n]] 后
            # 被校验判为 unknown_citation 而必然重试失败。
            system_prompt += ANSWER_NO_CITATIONS
        repair = state.get("validation_errors") or []
        warnings = state.get("validation_warnings") or []
        user = json.dumps(evidence, ensure_ascii=False)
        if repair:
            # 重试时把全部校验结果（错误 + 警告）交给模型，一次性修正后重写回答。
            user += (
                "\n\n上次输出未通过校验，全部校验结果如下："
                f"\n校验错误（{len(repair)} 项）："
                "\n- "
                + "\n- ".join(repair)
                + f"\n校验警告（{len(warnings)} 项）："
                "\n- "
                + ("\n- ".join(warnings) if warnings else "（无）")
                + "\n请逐条修正后重新输出完整回答：只能使用证据包中的数字；"
                "引用标记必须是证据 citations 中的编号；不要删除证据里的关键数字。"
            )
        try:
            result = await self._complete_with_retry(
                purpose="answer",
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user},
                ],
                max_tokens=self.settings.llm_max_output_tokens,
                prompt_version="chat.answer.v4",
            )
            parsed = _parse_answer(result.content)
            claims = tuple(
                Claim(
                    claim_id=str(item.get("claim_id") or f"k{index + 1}"),
                    text=str(item.get("text") or ""),
                    citation_ids=tuple(item.get("citation_ids") or ()),
                )
                for index, item in enumerate(parsed.get("claims") or [])
            )
            answer_markdown = sanitize(str(parsed.get("answer_markdown") or ""))
            if not answer_markdown.strip() and claims:
                # 小模型偶尔只填 claims 不填 answer_markdown；仅在有实质 claim 时兜底。
                useful = [claim for claim in claims if claim.text.strip() != self.question.strip()]
                if useful:
                    number_of = {
                        citation.citation_id: citation.number for citation in self._citations
                    }
                    answer_markdown = "\n".join(
                        claim.text.strip()
                        + "".join(
                            f"[[{number_of[cid]}]]"
                            for cid in claim.citation_ids
                            if cid in number_of
                        )
                        for claim in useful
                        if claim.text.strip()
                    )
            draft = AnswerDraft(
                answer_markdown=answer_markdown,
                claims=claims,
                used_citations=tuple(parsed.get("used_citations") or ()),
                confidence=cast(
                    Literal["high", "medium", "low"],
                    parsed.get("confidence")
                    if parsed.get("confidence") in {"high", "medium", "low"}
                    else "medium",
                ),
                followups=tuple(parsed.get("followups") or ()),
                status=self._template.status,
                fallback=False,
                llm_used=True,
                context_usage=self._bundle.usage if self._bundle else None,
            )
            template_text = self._template.answer_markdown
            if (
                template_text
                and re.search(r"\d", template_text)
                and not re.search(r"\d", draft.answer_markdown)
            ):
                # 小模型常把数字替换成引用标记；保留模板数字，再接 LLM 解读。
                draft = replace(
                    draft,
                    answer_markdown=template_text + "\n\n" + draft.answer_markdown,
                    claims=self._template.claims + draft.claims,
                )
            self._llm_used = True
            return {
                "answer": to_jsonable(draft),
                "status": draft.status.value,
                "llm_used": True,
                "answer_attempts": attempts,
                "llm_logs": list(self._llm_logs),
            }
        except LlmError as exc:
            self._degrade_reason = exc.reason
            draft = self._fallback_draft(exc.reason)
            return {
                "answer": to_jsonable(draft),
                "degrade_reason": exc.reason.value,
                "status": ChatStatus.DEGRADED.value,
                "llm_used": self._llm_used,
                "answer_attempts": attempts,
                "llm_logs": list(self._llm_logs),
            }
        except (json.JSONDecodeError, ValueError) as exc:
            log.error(
                "chat.llm.bad_response",
                purpose="answer",
                model=self.llm.model,
                error=str(exc)[:300],
            )
            self._degrade_reason = DegradeReason.LLM_BAD_RESPONSE
            draft = self._fallback_draft(DegradeReason.LLM_BAD_RESPONSE)
            return {
                "answer": to_jsonable(draft),
                "degrade_reason": DegradeReason.LLM_BAD_RESPONSE.value,
                "validation_errors": [str(exc)[:200]],
                "status": ChatStatus.DEGRADED.value,
                "llm_used": self._llm_used,
                "answer_attempts": attempts,
                "llm_logs": list(self._llm_logs),
            }

    async def validate(self, state: ChatState) -> dict[str, Any]:
        self._check_cancel()
        self._emit("validation.started", "validate", {"retry": int(state.get("retry_count") or 0)})
        answer = state.get("answer") or {}
        text = str(answer.get("answer_markdown") or "")
        # 证据包已附带工具入参（条件查询的子集），入参里的数字同样允许出现在回答里。
        args_evidence = [log.get("args") or {} for log in state.get("tool_logs") or []]
        allowed = _allowed_numbers([*(state.get("results") or []), *args_evidence])
        understanding = _understanding_payload(state)
        period = understanding.get("period") or {}
        if period.get("value"):
            allowed.add(str(period["value"]))
        claims = answer.get("claims") or []
        # 仅调用帮助文档检索（RAG）时，答案引用的是文档原话，不对业务证据包做数字/引用校验。
        tool_names = {
            str(log.get("tool_name") or "")
            for log in (state.get("tool_logs") or self._tool_logs)
        }
        docs_only = bool(tool_names) and tool_names <= {ToolName.DOCS_SEARCH.value}
        result = validate(
            answer=text,
            claims=claims,
            citations=_citations_from_state(state) or self._citations,
            allow_tokens=allowed,
            check_numbers=not docs_only,
            check_citations=not docs_only,
            check_advice=not docs_only,
        )
        template_text = _template_markdown(state)
        numeric_answer = re.sub(r"\[\[[^\]]+\]\]", "", text)
        warnings = list(result.warnings)
        if re.search(r"\d", template_text) and not re.search(r"\d", numeric_answer):
            warnings.append("missing_numbers")
        retries = int(state.get("retry_count") or 0)
        if result.ok:
            if warnings:
                log.warning(
                    "chat.llm.validation_warning",
                    purpose="answer",
                    model=self.llm.model,
                    warnings=warnings[:8],
                )
            self._emit(
                "validation.passed",
                "validate",
                {"retry": retries, "warnings": len(warnings)},
            )
            return {
                # 校验通过必须清空旧错误：残留的 validation_errors 会让 route_after_validate
                # 永远判定「仍需重试」，图内死循环（2026-12-17 排障）。
                "status": answer.get("status") or ChatStatus.OK.value,
                "validation_errors": [],
                "validation_warnings": [],
            }
        can_retry = (
            retries == 0
            and self.llm_enabled
            and bool(understanding)
            and not understanding.get("needs_clarification")
        )
        if can_retry:
            self._emit(
                "validation.failed",
                "validate",
                {"errors": result.errors[:8], "retry_count": retries, "will_retry": True},
            )
            log.error(
                "chat.llm.validation_failed",
                purpose="answer",
                model=self.llm.model,
                errors=result.errors[:8],
                retry_count=retries,
                will_retry=True,
            )
            return {
                "validation_errors": result.errors,
                "validation_warnings": result.warnings,
                "retry_count": 1,
            }
        self._emit(
            "validation.failed",
            "validate",
            {"errors": result.errors[:8], "retry_count": retries, "will_retry": False},
        )
        log.error(
            "chat.llm.validation_failed",
            purpose="answer",
            model=self.llm.model,
            errors=result.errors[:8],
            warnings=warnings[:8],
            retry_count=retries,
            will_retry=False,
        )
        return {
            "validation_errors": result.errors,
            "validation_warnings": result.warnings,
            "retry_count": retries + 1,
            "status": ChatStatus.DEGRADED.value,
            # 校验失败≠模型格式异常：单独归因，避免误提示「切换模型」。
            "degrade_reason": DegradeReason.ANSWER_VALIDATION_FAILED.value,
        }

    def route_after_validate(self, state: ChatState) -> str:
        errors = state.get("validation_errors") or []
        if not errors:
            return "persist"
        answer = state.get("answer") or {}
        attempts = int(state.get("answer_attempts") or 0)
        if (
            self.llm_enabled
            and int(state.get("retry_count") or 0) == 1
            and attempts < _MAX_ANSWER_ATTEMPTS
            and not answer.get("fallback", False)
        ):
            return "retry"
        return "fallback"

    def _what_to_do(self, reason: DegradeReason, default: str) -> str:
        """降级建议：按原因给动作；仅「模型调用失败」才追加切换模型提示。"""
        base = _REASON_WHAT_TO_DO.get(reason, default)
        hint = _model_switch_hint(reason, self.llm.model)
        return f"{base} {hint}" if hint else base

    def _fallback_draft(self, reason: DegradeReason) -> AnswerDraft:
        template = self._template
        if template is None:
            return AnswerDraft(
                answer_markdown="智能分析服务暂时不可用；你可以用固定问题查看已有数据。",
                status=ChatStatus.DEGRADED,
                degrade_reason=reason,
                degrade_message=_degrade_message(reason),
                what_to_do=self._what_to_do(reason, "稍后重试，或缩小时间范围。"),
                retryable=_retryable(reason),
                fallback=True,
                context_usage=self._bundle.usage if self._bundle else None,
            )
        return AnswerDraft(
            answer_markdown=template.answer_markdown,
            claims=template.claims,
            used_citations=template.used_citations,
            confidence=template.confidence,
            followups=template.followups,
            status=ChatStatus.DEGRADED,
            degrade_reason=reason,
            degrade_message=_degrade_message(reason),
            what_to_do=self._what_to_do(reason, "稍后重试；金额与引用仍来自本地结构化数据。"),
            retryable=_retryable(reason),
            fallback=True,
            llm_used=self._llm_used,
            context_usage=self._bundle.usage if self._bundle else None,
        )

    async def fallback(self, state: ChatState) -> dict[str, Any]:
        self._check_cancel()
        template = self._template
        reason = self._degrade_reason
        if reason is None:
            raw_reason = state.get("degrade_reason")
            reason = (
                DegradeReason(raw_reason)
                if raw_reason in {item.value for item in DegradeReason}
                else DegradeReason.LLM_BAD_RESPONSE
            )
        self._emit(
            "fallback.triggered",
            "validate",
            {"degrade_reason": reason.value, "message": _degrade_message(reason)},
        )
        if template is None:
            draft = AnswerDraft(
                answer_markdown="智能分析服务暂时不可用；你可以用固定问题查看已有数据。",
                status=ChatStatus.DEGRADED,
                degrade_reason=reason,
                degrade_message="模型或数据处理失败，已返回降级提示。",
                what_to_do=self._what_to_do(reason, "稍后重试，或缩小时间范围。"),
                retryable=_retryable(reason),
                fallback=True,
                context_usage=self._bundle.usage if self._bundle else None,
            )
        else:
            draft = AnswerDraft(
                answer_markdown=template.answer_markdown,
                claims=template.claims,
                used_citations=template.used_citations,
                confidence=template.confidence,
                followups=template.followups,
                status=ChatStatus.DEGRADED,
                degrade_reason=reason,
                degrade_message=_degrade_message(reason),
                what_to_do=self._what_to_do(reason, "稍后重试；金额与引用仍来自本地结构化数据。"),
                retryable=_retryable(reason),
                fallback=True,
                llm_used=self._llm_used,
                context_usage=self._bundle.usage if self._bundle else None,
            )
        return {
            "answer": to_jsonable(draft),
            "status": draft.status.value,
            "degrade_reason": reason.value,
            "llm_used": bool(draft.llm_used),
        }

    async def persist(self, state: ChatState) -> dict[str, Any]:
        self._check_cancel()
        # 恢复可能重跑节点；assistant 消息已落库则整轮视为已完成（幂等）。
        existing = await self.repo.get_turn(self.user_id, self.turn_id)
        if existing is not None and existing.get("assistant_message_id"):
            message = await self.repo.get_message(
                self.user_id, str(existing["assistant_message_id"])
            )
            answer = (message or {}).get("content_json") or {}
            self.assistant_message_id = str(existing["assistant_message_id"])
            return {
                "status": existing.get("status") or answer.get("status") or ChatStatus.OK.value,
                "answer": answer,
            }
        tool_logs = state.get("tool_logs") or self._tool_logs
        llm_logs = state.get("llm_logs") or self._llm_logs
        for log in tool_logs:
            await self.repo.record_tool_call(
                user_id=self.user_id,
                turn_id=self.turn_id,
                **log,
            )
        for log in llm_logs:
            await self.repo.record_llm_call(
                user_id=self.user_id,
                turn_id=self.turn_id,
                **log,
            )
        understanding_payload = state.get("understanding") or (
            to_jsonable(self._understanding) if self._understanding else None
        )
        bundle_payload = state.get("bundle") or (
            to_jsonable(self._bundle) if self._bundle else None
        )
        plan_payload = state.get("last_plan") or (
            to_jsonable(self._last_plan) if self._last_plan else None
        )
        planner_payload = state.get("last_planner") or self._last_planner
        answer = state.get("answer") or {}
        text = str(answer.get("answer_markdown") or "")
        status = str(answer.get("status") or state.get("status") or ChatStatus.OK.value)
        degrade = answer.get("degrade_reason") or state.get("degrade_reason")
        # 理解阶段失败但答案成功时草稿不带降级字段；在此统一补模型切换提示。
        hint = _model_switch_hint(degrade, self.llm.model)
        if hint and not answer.get("what_to_do"):
            answer = {
                **answer,
                "what_to_do": hint,
                "degrade_message": answer.get("degrade_message")
                or _degrade_message(DegradeReason(str(degrade))),
            }
        latency = int((time.monotonic() - self._started) * 1000)
        attempts = int(state.get("answer_attempts") or 0)
        if attempts:
            CHAT_ANSWER_CALLS.observe(attempts)
        self._emit(
            "turn.failed" if status == ChatStatus.ERROR.value else "turn.completed",
            "done",
            {
                "status": status,
                "total_ms": latency,
                "steps": self._step,
                "tool_calls": len(tool_logs),
                "llm_calls": len(llm_logs),
                "answer_attempts": attempts,
            },
        )
        append_event = getattr(self.repo, "append_event", None)
        if append_event is not None:
            for event in self._events:
                await append_event(
                    user_id=self.user_id,
                    turn_id=self.turn_id,
                    seq=event["seq"],
                    kind=event["kind"],
                    phase=event["phase"],
                    payload=event["payload"],
                )
        message = await self.repo.append_message(
            user_id=self.user_id,
            conversation_id=str(self.conversation["id"]),
            turn_id=self.turn_id,
            role="assistant",
            content=text,
            content_json=answer,
            status=status,
        )
        self.assistant_message_id = str(message["id"])
        await self.repo.update_turn(
            self.user_id,
            self.turn_id,
            assistant_message_id=message["id"],
            resolved_query=(understanding_payload or {}).get("resolved_query"),
            understanding=understanding_payload,
            context_manifest=(bundle_payload or {}).get("usage"),
            plan=plan_payload,
            planner=planner_payload,
            status=status,
            degrade_reason=degrade,
            llm_used=bool(answer.get("llm_used") or state.get("llm_used") or self._llm_used),
            fallback=bool(answer.get("fallback")),
            latency_ms=latency,
            pending_prompt=None,
        )
        await self.repo.increment_turn_count(user_id=self.user_id)
        if self._understanding:
            focus = _next_focus(self._bundle.focus if self._bundle else {}, self._understanding)
            if focus:
                await self.repo.update_focus(user_id=self.user_id, focus=focus)
        # 回传可能补过提示的 answer，保证即时响应与落库内容一致。
        return {"status": status, "answer": answer}

    async def cancel_persist(
        self, repo: ChatRepository, state: ChatState | None = None
    ) -> dict[str, Any]:
        """用户停止后落库：已收集的日志/事件照常保存（trace 可见），回答写停止说明，turn 标 abort。

        传入的 ``repo`` 应绑定到一个全新的短事务会话：原图会话在取消时已回滚，
        这里用独立会话保证停止状态干净落库。``state`` 为可选的状态快照，优先据此
        读取留痕/理解（恢复场景）；缺省时回落到实例内存。
        """
        snapshot: ChatState = state or {}
        tool_logs = snapshot.get("tool_logs") or self._tool_logs
        llm_logs = snapshot.get("llm_logs") or self._llm_logs
        for log in tool_logs:
            await repo.record_tool_call(user_id=self.user_id, turn_id=self.turn_id, **log)
        for log in llm_logs:
            await repo.record_llm_call(user_id=self.user_id, turn_id=self.turn_id, **log)
        understanding_payload = snapshot.get("understanding") or (
            to_jsonable(self._understanding) if self._understanding else None
        )
        plan_payload = snapshot.get("last_plan") or (
            to_jsonable(self._last_plan) if self._last_plan else None
        )
        planner_payload = snapshot.get("last_planner") or self._last_planner
        append_event = getattr(repo, "append_event", None)
        if append_event is not None:
            for event in self._events:
                await append_event(
                    user_id=self.user_id,
                    turn_id=self.turn_id,
                    seq=event["seq"],
                    kind=event["kind"],
                    phase=event["phase"],
                    payload=event["payload"],
                )
        content = "用户已停止对话"
        answer: dict[str, Any] = {
            "answer_markdown": content,
            "claims": [],
            "status": ChatStatus.ABORT.value,
            "stopped": True,
        }
        message = await repo.append_message(
            user_id=self.user_id,
            conversation_id=str(self.conversation["id"]),
            turn_id=self.turn_id,
            role="assistant",
            content=content,
            content_json=answer,
            status=ChatStatus.ABORT.value,
        )
        self.assistant_message_id = str(message["id"])
        latency = int((time.monotonic() - self._started) * 1000)
        await repo.update_turn(
            self.user_id,
            self.turn_id,
            assistant_message_id=message["id"],
            resolved_query=(understanding_payload or {}).get("resolved_query"),
            understanding=understanding_payload,
            plan=plan_payload,
            planner=planner_payload,
            status=ChatStatus.ABORT.value,
            latency_ms=latency,
        )
        await repo.increment_turn_count(user_id=self.user_id)
        return {"status": ChatStatus.ABORT.value, "answer": answer}

    async def pause_persist(
        self, repo: ChatRepository, state: ChatState | None = None
    ) -> dict[str, Any]:
        """用户「停止」= 暂停：只把 turn 置 ``paused``，不落 assistant 消息。

        与旧 ``cancel_persist`` 不同：暂停不终结本轮，恢复后从 checkpoint 续跑；
        事件/工具/LLM 留痕统一由最终 ``persist`` 落库，避免暂停与恢复重复写。
        """
        await repo.update_turn(
            self.user_id,
            self.turn_id,
            status=ChatStatus.PAUSED.value,
            latency_ms=int((time.monotonic() - self._started) * 1000),
        )
        return {"status": ChatStatus.PAUSED.value, "answer": {}}

    # ── helpers ────────────────────────────────────────────
    def _emit(self, kind: str, phase: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        if not self.settings.chat_timeline_enabled:
            return {}
        self._event_seq += 1
        event = {
            "seq": self._event_seq,
            "kind": kind,
            "phase": phase,
            "turn_id": self.turn_id,
            "at": self.clock.now().isoformat(),
            "payload": to_jsonable(dict(payload)),
        }
        self._events.append(event)
        if self._on_event is not None:
            self._on_event(event)
        return event

    def _emit_understanding_completed(self, understanding: Understanding) -> None:
        period = understanding.period.value if understanding.period else None
        self._emit(
            "understanding.completed",
            "understand",
            {
                "intents": [item.value for item in understanding.intents],
                "period": period,
                "confidence": understanding.confidence,
                "needs_clarification": understanding.needs_clarification,
                "ambiguities": list(understanding.ambiguities),
                "fallback": bool(understanding.raw.get("fallback")),
            },
        )

    def events(self) -> list[dict[str, Any]]:
        return list(self._events)

    def timeline_summary(self) -> dict[str, Any]:
        return {
            "events": len(self._events),
            "steps": self._step,
            "tool_calls": len(self._tool_logs),
            "total_ms": int((time.monotonic() - self._started) * 1000),
            "complete": True,
        }

    @staticmethod
    def _retryable(exc: LlmError) -> bool:
        """超时、429、5xx、坏响应等都重试；鉴权/未配置/内容过滤不重试。"""
        return exc.reason not in {
            DegradeReason.LLM_NOT_CONFIGURED,
            DegradeReason.LLM_AUTH_FAILED,
            DegradeReason.LLM_CONTENT_FILTER,
        }

    async def _complete_with_retry(
        self,
        *,
        purpose: str,
        messages: Sequence[Mapping[str, str]],
        max_tokens: int,
        prompt_version: str,
    ) -> LlmResult:
        """统一 LLM 重试：每次失败落 chat_llm_call，成功后落成功记录。"""
        max_retries = max(0, int(self.settings.llm_retry_on_429))
        self._check_budget(purpose)
        self._emit(
            "model.thinking.started",
            "think",
            {"purpose": purpose, "model": self.llm.model},
        )
        thinking_started = time.monotonic()
        for attempt in range(max_retries + 1):
            self._check_cancel()
            if attempt > 0:
                # 重试也要吃预算：内层退避重试不能绕过单轮上限。
                self._check_budget(purpose)
            self._llm_seq += 1
            try:
                result = await self.llm.complete_messages(
                    purpose=purpose,
                    messages=messages,
                    max_tokens=max_tokens,
                    json_mode=True,
                )
            except LlmError as exc:
                attempt_latency = int((time.monotonic() - thinking_started) * 1000)
                self._record_llm_error(
                    purpose,
                    exc,
                    prompt_version=prompt_version,
                    latency_ms=attempt_latency,
                )
                self._emit(
                    "model.thinking.completed",
                    "think",
                    {
                        "purpose": purpose,
                        "status": "error",
                        "error_code": exc.reason.value,
                        "latency_ms": attempt_latency,
                    },
                )
                if not self._retryable(exc) or attempt >= max_retries:
                    raise
                self._emit(
                    "model.thinking.started",
                    "think",
                    {"purpose": purpose, "model": self.llm.model, "retry": True},
                )
                thinking_started = time.monotonic()
                delay = self.settings.llm_retry_backoff_seconds * (2**attempt)
                log.warning(
                    "chat.llm.retry",
                    purpose=purpose,
                    attempt=attempt + 1,
                    max_attempts=max_retries,
                    error_code=exc.reason.value,
                    delay_seconds=delay,
                )
                await asyncio.sleep(delay)
                continue
            self._record_llm(purpose, result, prompt_version=prompt_version, status="ok")
            self._emit(
                "model.thinking.completed",
                "think",
                {
                    "purpose": purpose,
                    "status": "ok",
                    "latency_ms": int((time.monotonic() - thinking_started) * 1000),
                    "tokens": result.total_tokens,
                },
            )
            return result
        raise AssertionError("unreachable")

    # ── helpers ────────────────────────────────────────────
    async def _compress(self, summary: str, old: Sequence[dict[str, str]]) -> str:
        self._llm_seq += 1
        payload = {"summary": summary, "turns": list(old)}
        result = await self.llm.complete_messages(
            purpose="compression",
            messages=[
                {"role": "system", "content": COMPRESS_SYSTEM},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            max_tokens=2048,
            json_mode=True,
        )
        self._record_llm("compression", result, prompt_version="chat.compress.v1", status="ok")
        try:
            parsed = json.loads(result.content)
        except json.JSONDecodeError:
            return str(result.content)[:2000]
        return str(parsed.get("summary") or "")[:2000]

    def _record_tool(
        self, tool: str | ToolName, args: Mapping[str, Any], result: ToolResult, latency: int
    ) -> None:
        # 先在内存留痕，graph 结束后由 persist 统一短事务落库，避免 LLM 等待期间持有长事务。
        self._tool_logs = getattr(self, "_tool_logs", [])
        payload = to_jsonable(result)
        self._tool_logs.append(
            {
                "seq": self._tool_seq,
                "tool_name": getattr(tool, "value", str(tool)),
                "args": to_jsonable(args),
                "result": payload,
                "status": result.status.value,
                "error_code": result.error_code,
                "row_count": result.row_count,
                "result_bytes": len(json.dumps(payload, ensure_ascii=False).encode("utf-8")),
                "latency_ms": latency,
            }
        )

    def _record_llm(
        self,
        purpose: str,
        result: Any,
        *,
        prompt_version: str,
        status: str,
    ) -> None:
        self._llm_logs = getattr(self, "_llm_logs", [])
        request = to_jsonable(result.raw_request)
        self._llm_logs.append(
            {
                "seq": self._llm_seq,
                "purpose": purpose,
                "provider": result.provider,
                "model": result.model,
                "prompt_version": prompt_version,
                "request": request,
                "response": to_jsonable(result.raw_response),
                "prompt_tokens": result.prompt_tokens,
                "completion_tokens": result.completion_tokens,
                "total_tokens": result.total_tokens,
                "latency_ms": result.latency_ms or 0,
                "status": status,
                "error_code": None,
            }
        )

    def _record_llm_error(
        self,
        purpose: str,
        exc: LlmError,
        *,
        prompt_version: str,
        latency_ms: int = 0,
    ) -> None:
        self._llm_logs = getattr(self, "_llm_logs", [])
        request = to_jsonable(exc.raw_request)
        self._llm_logs.append(
            {
                "seq": self._llm_seq,
                "purpose": purpose,
                "provider": self.llm.provider,
                "model": self.llm.model,
                "prompt_version": prompt_version,
                "request": request,
                "response": to_jsonable(exc.raw_response),
                "prompt_tokens": None,
                "completion_tokens": None,
                "total_tokens": None,
                "latency_ms": latency_ms,
                "status": "error",
                "error_code": exc.reason.value,
            }
        )

    @property
    def understanding(self) -> Understanding | None:
        return self._understanding

    @property
    def citations(self) -> list[Citation]:
        return list(self._citations)

    @property
    def context_usage(self) -> ContextUsage | None:
        return self._bundle.usage if self._bundle else None

    def tool_logs(self) -> list[dict[str, Any]]:
        return list(getattr(self, "_tool_logs", []))

    def llm_logs(self) -> list[dict[str, Any]]:
        return list(getattr(self, "_llm_logs", []))


class _RuntimeToolTrace(ToolTraceSink):
    """把执行器留痕接回 ChatRuntime 的内存日志；事件在 P0-4 再接 SSE。"""

    def __init__(self, runtime: ChatRuntime) -> None:
        self.runtime = runtime

    async def record_tool_call(self, call: ToolCall, result: ToolResult, ctx: ToolContext) -> None:
        self.runtime._tool_seq += 1
        self.runtime._record_tool(result.tool, call.args, result, result.latency_ms or 0)

    async def emit(self, event: Mapping[str, Any]) -> None:
        kind = str(event.get("kind") or "tool.call")
        payload = {key: value for key, value in event.items() if key != "kind"}
        self.runtime._emit(kind, "execute", payload)


def _args_summary(args: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {
        "period",
        "security",
        "round_id",
        "metric_id",
        "taxonomy",
        "sort",
        "sort_dir",
        "flag",
    }
    return {key: value for key, value in args.items() if key in allowed}


def _tools_for(understanding: Understanding) -> list[tuple[ToolName, dict[str, Any]]]:
    period = (
        understanding.period.value if understanding.period and understanding.period.value else None
    )
    args: dict[str, Any] = {"period": period} if period else {}
    security = next(
        (item.resolved_id for item in understanding.entities if item.type == "security"), None
    )
    round_id = next(
        (item.resolved_id for item in understanding.entities if item.type == "round"), None
    )
    metric = next(
        (item.resolved_id for item in understanding.entities if item.type == "metric"), None
    )
    if security:
        args["security"] = security
    for key in ("side", "category"):
        value = understanding.constraints.get(key)
        if isinstance(value, str) and value:
            args[key] = value
    flags = understanding.constraints.get("flags")
    if isinstance(flags, (list, tuple)) and flags:
        args["flags"] = [str(item) for item in flags]
    elif isinstance(flags, str) and flags:
        args["flags"] = [item.strip() for item in flags.split(",") if item.strip()]
    tools: list[tuple[ToolName, dict[str, Any]]] = []
    for intent in understanding.intents[:2]:
        if intent in {Intent.ASSETS, Intent.PORTFOLIO}:
            tools.append((ToolName.ASSETS_QUERY, {**args}))
            tools.append((ToolName.PORTFOLIO_SNAPSHOT, {}))
        elif intent is Intent.PERFORMANCE:
            tools.append((ToolName.PERFORMANCE_METRICS, {**args}))
        elif intent in {Intent.ATTRIBUTION, Intent.SECTORS}:
            # 2026-12-15：归因/板块工具临时下线；与 INTENT_ROUTES 一致，不回落其他工具。
            continue
        elif intent is Intent.ROUNDS:
            round_args: dict[str, Any] = {**args}
            if any(
                word in understanding.resolved_query for word in ("亏损最多", "亏得最多", "最亏")
            ):
                round_args.update({"sort": "pnl", "sort_dir": "asc"})
            elif any(
                word in understanding.resolved_query for word in ("盈利最多", "赚得最多", "最赚")
            ):
                round_args.update({"sort": "pnl", "sort_dir": "desc"})
            tools.append((ToolName.ROUNDS_QUERY, round_args))
        elif intent is Intent.ROUND_DETAIL:
            if round_id:
                tools.append((ToolName.ROUND_DETAIL, {"round_id": round_id}))
            else:
                tools.append((ToolName.ROUNDS_QUERY, {**args}))
        elif intent is Intent.TRADES:
            tools.append((ToolName.TRADES_QUERY, {**args}))
        elif intent is Intent.NAV:
            tools.append((ToolName.NAV_SUMMARY, {**args}))
        elif intent is Intent.METRIC_EXPLAIN:
            tools.append((ToolName.METRIC_EXPLAIN, {**args, "metric_id": metric or "win_rate"}))
        elif intent is Intent.DATA_QUALITY:
            tools.append((ToolName.DATA_QUALITY, {}))
        elif intent is Intent.REPORT:
            tools.append((ToolName.LOAD_REPORT, {"type": "monthly", "period": "last_month"}))
        else:
            tools.append((ToolName.DATA_QUALITY, {}))
            tools.append((ToolName.PORTFOLIO_SNAPSHOT, {}))
    return _dedupe(tools)[:3]


def _dedupe(tools: list[tuple[ToolName, dict[str, Any]]]) -> list[tuple[ToolName, dict[str, Any]]]:
    seen: set[ToolName] = set()
    out: list[tuple[ToolName, dict[str, Any]]] = []
    for tool, args in tools:
        if tool in seen:
            continue
        seen.add(tool)
        out.append((tool, args))
    return out


def _number_citations(values: Sequence[Citation]) -> list[Citation]:
    return [
        Citation(
            citation_id=item.citation_id,
            label=item.label,
            value_display=item.value_display,
            source_endpoint=item.source_endpoint,
            source_params=item.source_params,
            definition_version=item.definition_version,
            data_as_of=item.data_as_of,
            number=index,
        )
        for index, item in enumerate(values, start=1)
    ]


def _result_from_dict(data: Mapping[str, Any]) -> ToolResult:
    return ToolResult(
        tool=ToolName(data["tool"]),
        status=ChatStatus(data["status"]),
        data=data.get("data") or {},
        citations=tuple(
            Citation(**{**item, "source_params": item.get("source_params") or {}})
            for item in data.get("citations") or []
        ),
        data_as_of=data.get("data_as_of"),
        definition_version=data.get("definition_version"),
        missing=(),
        truncated=bool(data.get("truncated")),
        row_count=int(data.get("row_count") or 0),
        latency_ms=data.get("latency_ms"),
        error_code=data.get("error_code"),
    )


class _ClaimIn(BaseModel):
    claim_id: str = ""
    text: str = ""
    citation_ids: list[str] = Field(default_factory=list)

    @field_validator("citation_ids", mode="before")
    @classmethod
    def _ids(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        return [str(item) for item in value]


class _AnswerIn(BaseModel):
    answer_markdown: str = ""
    claims: list[_ClaimIn] = Field(default_factory=list)
    used_citations: list[str] = Field(default_factory=list)
    confidence: str = "medium"
    followups: list[str] = Field(default_factory=list)

    @field_validator("answer_markdown", mode="before")
    @classmethod
    def _text(cls, value: Any) -> str:
        return "" if value is None else str(value)

    @field_validator("used_citations", "followups", mode="before")
    @classmethod
    def _strings(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        return [str(item) for item in value]


def _parse_answer(content: str) -> dict[str, Any]:
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        from json_repair import repair_json

        parsed = json.loads(repair_json(content))
    if not isinstance(parsed, dict):
        raise ValueError("answer 不是 JSON object")
    return _AnswerIn.model_validate(parsed).model_dump()


#: 给 LLM 的证据包里，`data.items` 超过该长度即只保留头尾各 10 条（保留排序两端）。
_LLM_ITEMS_HEAD_TAIL_THRESHOLD = 20
_LLM_ITEMS_HEAD = 10
_LLM_ITEMS_TAIL = 10


def _compact_results_for_llm(
    results: Sequence[Mapping[str, Any]],
    tool_logs: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """给 LLM 的证据包瘦身：去掉逐条 citations 与旗标配置，items 按头尾截断。

    所有工具的 `data.items` 统一策略：超过 20 条时保留前 10 + 后 10，兼顾排序两端
    （既能看到榜首也能看到榜尾），≤20 条原样保留。旗标词表已是精简版
    （code/label_zh/description_zh），保留给模型解释逐个 code；flag_config 是阈值配置，
    回答用不到，继续剔除。只影响送模型的上下文：递归剔除 null / 空字符串字段以省 token；
    落库 result、trace API 与前端展示仍用原始结构。

    每条结果附带该工具本次的入参 `args`（取自 `tool_logs`），让模型知道这是**按条件
    查询的子集**（如限定期间/证券/排序），不要把“没有列出的数据”误判为缺数据；
    同一工具多次调用按出现顺序一一配对。
    """
    pending_args: dict[str, list[dict[str, Any]]] = {}
    for log in tool_logs:
        name = str(log.get("tool_name") or "")
        args = log.get("args")
        if name and isinstance(args, Mapping):
            pending_args.setdefault(name, []).append(dict(args))

    compacted: list[dict[str, Any]] = []
    for result in results:
        # citations 统一走顶层 citations/citation_sources，避免同一批引用重复两遍。
        slim_result = {key: value for key, value in result.items() if key != "citations"}
        queue = pending_args.get(str(result.get("tool") or ""))
        if queue:
            args = queue.pop(0)
            if args:
                slim_result["args"] = args
        data = result.get("data")
        if not isinstance(data, dict):
            compacted.append(slim_result)
            continue
        slim = dict(data)
        slim.pop("flag_config", None)
        items = slim.get("items")
        if isinstance(items, list) and len(items) > _LLM_ITEMS_HEAD_TAIL_THRESHOLD:
            slim["items"] = items[:_LLM_ITEMS_HEAD] + items[-_LLM_ITEMS_TAIL:]
            slim["items_truncated_for_llm"] = True
        compacted.append({**slim_result, "data": slim})
    return [prune_empty_fields(item) for item in compacted]


def _citations_for_llm(
    citations: Sequence[Citation],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """引用按 (source_endpoint, source_params) 聚合后再给 LLM。

    citations 每项只保留展示字段；来源放 citation_sources，避免逐条重复
    endpoint/params。两侧通过 citation_id 关联。
    """
    payload: list[dict[str, Any]] = []
    sources: dict[tuple[str, str], dict[str, Any]] = {}
    for citation in citations:
        params = to_jsonable(dict(citation.source_params))
        key = (
            citation.source_endpoint,
            json.dumps(params, ensure_ascii=False, sort_keys=True, default=str),
        )
        source = sources.get(key)
        if source is None:
            source = {
                "endpoint": citation.source_endpoint,
                "params": params,
                "citation_ids": [],
            }
            sources[key] = source
        source["citation_ids"].append(citation.citation_id)
        payload.append(
            {
                "citation_id": citation.citation_id,
                "number": citation.number,
                "label": citation.label,
                "value_display": citation.value_display,
                "definition_version": citation.definition_version,
                "data_as_of": citation.data_as_of.isoformat() if citation.data_as_of else None,
            }
        )
    return payload, list(sources.values())


def _allowed_numbers(results: Sequence[Mapping[str, Any]]) -> set[str]:
    out: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)
        elif isinstance(value, str):
            for token in re.findall(r"-?\d[\d,]*(?:\.\d+)?%?", value):
                out.add(token.replace(",", "").removesuffix("%"))
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            out.add(str(value))

    walk(results)
    return out


def _next_focus(focus: Mapping[str, Any], understanding: Understanding) -> dict[str, Any]:
    out = dict(focus)
    # 清理旧版本可能写入的空证券/期间词焦点，避免污染下一轮给模型的 focus。
    for key in ("security_code", "security_name", "round_id", "metric_id"):
        if not out.get(key):
            out.pop(key, None)
    if out.get("security_name") in {"本月", "这个月", "上个月", "今年"} and not out.get(
        "security_code"
    ):
        out.pop("security_name", None)
    for entity in understanding.entities:
        if entity.type == "security" and (entity.resolved_id or entity.resolved_name):
            out["security_code"] = entity.resolved_id
            out["security_name"] = entity.resolved_name
        elif entity.type == "round" and entity.resolved_id:
            out["round_id"] = entity.resolved_id
        elif entity.type == "metric" and entity.resolved_id:
            out["metric_id"] = entity.resolved_id
    if understanding.period and understanding.period.value:
        out["period"] = understanding.period.value
    return out


def _degrade_message(reason: DegradeReason) -> str:
    return {
        DegradeReason.LLM_TIMEOUT: "模型响应超时，已返回结构化摘要。",
        DegradeReason.LLM_RATE_LIMITED: "免费模型额度/频率受限，已返回结构化摘要。",
        DegradeReason.LLM_AUTH_FAILED: "模型服务鉴权失败。",
        DegradeReason.LLM_BAD_RESPONSE: "模型输出格式异常，已回退结构化摘要。",
        DegradeReason.ANSWER_VALIDATION_FAILED: "模型输出未通过数字/引用校验，已回退结构化摘要。",
        DegradeReason.LLM_CALL_BUDGET_EXCEEDED: "本轮对话超出模型调用预算，已提前收尾。",
        DegradeReason.LLM_CONTENT_FILTER: "该问题被模型安全策略拦截，已回退结构化摘要。",
        DegradeReason.LLM_UNAVAILABLE: "智能分析服务暂时不可用。",
        DegradeReason.CONTEXT_OVERFLOW: "对话上下文过长，已压缩。",
    }.get(reason, "智能分析服务降级。")


#: 降级兜底推荐模型（智谱免费档最稳）：非该模型调用失败时提示用户在设置中切换。
RECOMMENDED_MODEL = "glm-4-flash"

#: 按降级原因给用户动作建议（缺省用调用方传入的 default）。
_REASON_WHAT_TO_DO: dict[DegradeReason, str] = {
    DegradeReason.ANSWER_VALIDATION_FAILED: "可以换个问法，或缩小时间范围后重试。",
    DegradeReason.LLM_CALL_BUDGET_EXCEEDED: "请把问题拆小（单月/单个标的）后重新提问。",
}

#: 确定性失败：同一问题重试大概率仍失败，标记 `retryable=false`。
_NON_RETRYABLE_REASONS: frozenset[DegradeReason] = frozenset(
    {
        DegradeReason.LLM_NOT_CONFIGURED,
        DegradeReason.LLM_AUTH_FAILED,
        DegradeReason.LLM_CONTENT_FILTER,
        DegradeReason.ANSWER_VALIDATION_FAILED,
        DegradeReason.LLM_CALL_BUDGET_EXCEEDED,
    }
)


def _retryable(reason: DegradeReason) -> bool:
    """是否值得让用户「稍后重试」：只对可恢复的模型/数据故障为 true。"""
    return reason not in _NON_RETRYABLE_REASONS

#: 属于「模型调用失败」的降级原因（CONTEXT_OVERFLOW/TOOL_* 不算）。
_MODEL_FAILURE_REASONS: frozenset[DegradeReason] = frozenset(
    {
        DegradeReason.LLM_NOT_CONFIGURED,
        DegradeReason.LLM_TIMEOUT,
        DegradeReason.LLM_RATE_LIMITED,
        DegradeReason.LLM_AUTH_FAILED,
        DegradeReason.LLM_BAD_RESPONSE,
        DegradeReason.LLM_CONTENT_FILTER,
        DegradeReason.LLM_UNAVAILABLE,
    }
)


def _model_switch_hint(reason: DegradeReason | str | None, model: str) -> str | None:
    """非推荐模型的调用失败 → 提示切换到 `RECOMMENDED_MODEL`（设置 → 助手模型）。"""
    if model == RECOMMENDED_MODEL or reason is None:
        return None
    try:
        parsed = reason if isinstance(reason, DegradeReason) else DegradeReason(str(reason))
    except ValueError:
        return None
    if parsed not in _MODEL_FAILURE_REASONS:
        return None
    return f"当前模型 {model} 调用失败，可在「设置 → 助手模型」切换到 {RECOMMENDED_MODEL} 后重试。"
