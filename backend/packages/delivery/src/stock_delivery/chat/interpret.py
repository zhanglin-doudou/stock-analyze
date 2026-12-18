"""理解 + 规划合并单次调用（`chat.interpret.v2`，2026-12-18 设计 §3）。

一次 LLM 调用同时产出理解段（intents/period/entities/constraints/resolved_query/
confidence/needs_citations/needs_clarification/ambiguities）与规划段（plan：tool_calls |
answer | clarify）。失败按 §3.5 挽救矩阵降级：

- 规划段坏（修复 1 次后仍坏）→ 理解段照用 + `RulePlanner`（auto/rules）/ 降级文案（llm）；
- 理解段低质量或整体不可解析 → 整体规则兜底（`_fallback` 理解 + `RulePlanner`）；
- LLM 调用失败 → 同整体规则兜底（llm 模式改为降级文案，不回落规则）。

`CHAT_PLANNER_MODE=rules` 仍发合并调用（理解质量需要 LLM），但忽略 `plan` 段、
强制 `RulePlanner`。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

import json_repair
from pydantic import ValidationError
from stock_contracts.chat.dto import Understanding
from stock_contracts.chat.enums import DegradeReason

from .prompts import build_interpret_system
from .provider import LlmError
from .tools.planner import PlanIn, RulePlanner, ToolPlan, normalize_plan, render_plan_system
from .tools.registry import ToolCatalog
from .understanding import UnderstandingService

#: 合并调用的 prompt / purpose（`chat_llm_call.purpose` ≤ 24 字符）。
#: v2（2026-12-18）：参数行渲染 description/pattern + period 格式约束 + args 防御归一化。
PROMPT_VERSION = "chat.interpret.v2"
PURPOSE = "understand_plan"

#: llm 模式失败时的降级文案（不回落规则，AC-5）。
LLM_MODE_DEGRADE_TEXT = (
    "规划失败，暂时无法取数；请稍后重试，或补充更具体的时间范围/标的后重新提问。"
)

LlmCallable = Callable[..., Any]
EventSink = Callable[[str, Mapping[str, Any]], None]


@dataclass(frozen=True, slots=True)
class InterpretOutcome:
    """合并调用的最终产物（含兜底来源）。"""

    understanding: Understanding
    plan: ToolPlan
    planner: Literal["llm", "rules"]
    repairs: int = 0
    #: 是否走了兜底（规则链或 llm 模式降级）。
    fallback: bool = False
    fallback_reason: str | None = None
    understanding_fallback: bool = False
    degrade_reason: DegradeReason | None = None
    #: 是否至少一次 LLM 调用成功（`llm_used` 语义）。
    llm_succeeded: bool = False


def build_system(catalog: ToolCatalog) -> str:
    """合并调用系统提示词（chat.interpret.v2）。"""
    return build_interpret_system(render_plan_system(catalog))


def parse_interpret(
    content: str,
    *,
    catalog: ToolCatalog,
    question: str,
    focus: Mapping[str, Any],
    understanding_service: UnderstandingService,
) -> tuple[Understanding | None, ToolPlan | None, str | None]:
    """解析合并输出。返回 (understanding, plan, error)：

    - `understanding is None` → 整体不可解析（error 说明原因）；
    - `plan is None`（understanding 非 None）→ 规划段坏（error 可回喂修复）。
    """
    try:
        raw = json.loads(content)
    except json.JSONDecodeError:
        try:
            raw = json.loads(json_repair.repair_json(content))
        except (json.JSONDecodeError, ValueError):
            return None, None, "输出不是合法 JSON"
    if not isinstance(raw, dict):
        return None, None, "输出不是 JSON object"
    try:
        understanding = understanding_service.parse_dict(
            {key: value for key, value in raw.items() if key != "plan"},
            question=question,
            focus=focus,
        )
    except (ValidationError, ValueError, TypeError) as exc:
        # 理解段坏类型（如 intents 给成字符串）= 整体不可解析：走修复/整体兜底，
        # 不允许异常穿透节点（2026-12-18 测试发现，原 runtime.understand 有同类兜底）。
        msg = (
            exc.errors()[0].get("msg")
            if isinstance(exc, ValidationError) and exc.errors()
            else str(exc)
        )
        return None, None, f"理解段结构不符：{msg}"
    plan_raw = raw.get("plan")
    if not isinstance(plan_raw, Mapping):
        return understanding, None, "缺少 plan 段"
    try:
        plan_in = PlanIn.model_validate(dict(plan_raw))
    except ValidationError as exc:
        msg = exc.errors()[0].get("msg") if exc.errors() else str(exc)
        return understanding, None, f"plan 结构不符：{msg}"
    plan, error = normalize_plan(
        plan_in, catalog, calls_provided="tool_calls" in plan_raw, understanding=understanding
    )
    return understanding, plan, error


class Interpreter:
    """合并调用执行器：调 LLM → 解析 → 修复 1 次 → 挽救矩阵降级。"""

    def __init__(self, llm_call: LlmCallable, *, max_repair_attempts: int = 1) -> None:
        self._llm_call = llm_call
        self._max_repair = max(0, max_repair_attempts)

    async def run(
        self,
        *,
        messages: Sequence[Mapping[str, str]],
        catalog: ToolCatalog,
        question: str,
        focus: Mapping[str, Any],
        understanding_service: UnderstandingService,
        mode: Literal["auto", "rules", "llm"],
        max_tokens: int,
        on_event: EventSink | None = None,
    ) -> InterpretOutcome:
        msgs = [dict(item) for item in messages]
        last_error: str | None = None
        understanding: Understanding | None = None
        llm_succeeded = False
        for attempt in range(self._max_repair + 1):
            try:
                result = await self._llm_call(
                    purpose=PURPOSE,
                    messages=msgs,
                    max_tokens=max_tokens,
                    prompt_version=PROMPT_VERSION,
                )
                llm_succeeded = True
            except LlmError as exc:
                reason = f"llm_error:{getattr(exc, 'reason', 'unknown')}"
                degrade = (
                    exc.reason if isinstance(getattr(exc, "reason", None), DegradeReason) else None
                )
                outcome = self._llm_failure(
                    understanding_service,
                    catalog,
                    question,
                    focus,
                    mode=mode,
                    reason=reason,
                    degrade_reason=degrade,
                    on_event=on_event,
                )
                return replace(outcome, llm_succeeded=llm_succeeded)
            understanding, plan, error = parse_interpret(
                result.content,
                catalog=catalog,
                question=question,
                focus=focus,
                understanding_service=understanding_service,
            )
            if understanding is None:
                # 整体不可解析：修复一次，仍坏 → 整体规则兜底。
                last_error = error or "unknown"
                if attempt < self._max_repair:
                    if on_event:
                        on_event("plan.repair", {"attempt": attempt + 1, "error": last_error})
                    msgs.append({"role": "assistant", "content": result.content})
                    msgs.append(_repair_message(last_error))
                    continue
                return replace(
                    self._llm_failure(
                        understanding_service,
                        catalog,
                        question,
                        focus,
                        mode=mode,
                        reason=f"bad_response:{last_error}",
                        degrade_reason=DegradeReason.LLM_BAD_RESPONSE,
                        on_event=on_event,
                    ),
                    llm_succeeded=llm_succeeded,
                )
            if understanding.raw.get("fallback"):
                # 理解段低质量 → 整体规则兜底；模型 plan 不采用（§3.5 挽救原则）。
                return replace(
                    self._rule_chain(
                        understanding_service,
                        catalog,
                        question,
                        focus,
                        mode=mode,
                        reason="understanding_low_quality",
                        on_event=on_event,
                    ),
                    llm_succeeded=llm_succeeded,
                )
            if mode == "rules":
                # rules 模式：理解用模型、规划强制 RulePlanner，plan 段不校验也不采用（§3.6）。
                return InterpretOutcome(
                    understanding=understanding,
                    plan=RulePlanner().plan(understanding, catalog),
                    planner="rules",
                    repairs=attempt,
                    llm_succeeded=llm_succeeded,
                )
            if error is None and plan is not None:
                return InterpretOutcome(
                    understanding=understanding,
                    plan=plan,
                    planner="llm",
                    repairs=attempt,
                    llm_succeeded=llm_succeeded,
                )
            # 规划段坏：修复一次；仍坏 → 规划降级（理解段照用）。
            last_error = error or "unknown"
            if attempt < self._max_repair:
                if on_event:
                    on_event("plan.repair", {"attempt": attempt + 1, "error": last_error})
                msgs.append({"role": "assistant", "content": result.content})
                msgs.append(_repair_message(last_error))
                continue
            break

        assert understanding is not None
        return replace(
            self._plan_failure(
                understanding,
                catalog,
                mode=mode,
                reason=last_error,
                repairs=self._max_repair,
                on_event=on_event,
            ),
            llm_succeeded=llm_succeeded,
        )

    # ── 挽救矩阵（§3.5）────────────────────────────────────

    def _rule_chain(
        self,
        understanding_service: UnderstandingService,
        catalog: ToolCatalog,
        question: str,
        focus: Mapping[str, Any],
        *,
        mode: Literal["auto", "rules", "llm"],
        reason: str,
        on_event: EventSink | None = None,
    ) -> InterpretOutcome:
        if mode == "llm":
            return self._degrade(
                understanding_service, question, focus, reason=reason, on_event=on_event
            )
        if on_event and mode == "auto":
            on_event("plan.fallback", {"from": "llm", "to": "rules", "reason": reason})
        return rule_chain(understanding_service, catalog, question, focus, reason=reason)

    def _llm_failure(
        self,
        understanding_service: UnderstandingService,
        catalog: ToolCatalog,
        question: str,
        focus: Mapping[str, Any],
        *,
        mode: Literal["auto", "rules", "llm"],
        reason: str,
        degrade_reason: DegradeReason | None = None,
        on_event: EventSink | None = None,
    ) -> InterpretOutcome:
        if mode == "llm":
            return self._degrade(
                understanding_service,
                question,
                focus,
                reason=reason,
                degrade_reason=degrade_reason or DegradeReason.LLM_BAD_RESPONSE,
                on_event=on_event,
            )
        if on_event and mode == "auto":
            on_event("plan.fallback", {"from": "llm", "to": "rules", "reason": reason})
        return rule_chain(
            understanding_service,
            catalog,
            question,
            focus,
            reason=reason,
            degrade_reason=degrade_reason,
        )

    def _plan_failure(
        self,
        understanding: Understanding,
        catalog: ToolCatalog,
        *,
        mode: Literal["auto", "rules", "llm"],
        reason: str | None,
        repairs: int,
        on_event: EventSink | None = None,
    ) -> InterpretOutcome:
        """规划段坏（修复后仍坏）：理解段照用，规划降级（§3.5）。"""
        if mode == "llm":
            return InterpretOutcome(
                understanding=understanding,
                plan=ToolPlan(action="answer", reason=reason, answer=LLM_MODE_DEGRADE_TEXT),
                planner="llm",
                repairs=repairs,
                fallback=True,
                fallback_reason=reason,
                degrade_reason=DegradeReason.LLM_BAD_RESPONSE,
            )
        if on_event:
            on_event("plan.fallback", {"from": "llm", "to": "rules", "reason": reason})
        return InterpretOutcome(
            understanding=understanding,
            plan=RulePlanner().plan(understanding, catalog),
            planner="rules",
            repairs=repairs,
            fallback=True,
            fallback_reason=reason,
        )

    def _degrade(
        self,
        understanding_service: UnderstandingService,
        question: str,
        focus: Mapping[str, Any],
        *,
        reason: str,
        degrade_reason: DegradeReason | None = None,
        on_event: EventSink | None = None,
    ) -> InterpretOutcome:
        """llm 模式失败：降级文案直答（不回落规则，AC-5）。"""
        if on_event:
            on_event("plan.fallback", {"from": "llm", "to": "none", "reason": reason})
        understanding = understanding_service.fallback_understanding(question, focus)
        return InterpretOutcome(
            understanding=understanding,
            plan=ToolPlan(action="answer", reason=reason, answer=LLM_MODE_DEGRADE_TEXT),
            planner="llm",
            fallback=True,
            fallback_reason=reason,
            understanding_fallback=True,
            degrade_reason=degrade_reason or DegradeReason.LLM_BAD_RESPONSE,
        )


def rule_chain(
    understanding_service: UnderstandingService,
    catalog: ToolCatalog,
    question: str,
    focus: Mapping[str, Any],
    *,
    reason: str,
    degrade_reason: DegradeReason | None = None,
) -> InterpretOutcome:
    """LLM 不可用/坏输出的唯一离线链：规则理解 + RulePlanner（D3）。"""
    understanding = understanding_service.fallback_understanding(question, focus)
    return InterpretOutcome(
        understanding=understanding,
        plan=RulePlanner().plan(understanding, catalog),
        planner="rules",
        fallback=True,
        fallback_reason=reason,
        understanding_fallback=True,
        degrade_reason=degrade_reason,
    )


def _repair_message(error: str) -> dict[str, str]:
    return {
        "role": "user",
        "content": (
            f"上次输出校验失败：{error}。请按系统提示的理解字段与 plan 段约束修正，只输出 JSON。"
        ),
    }


__all__ = [
    "PROMPT_VERSION",
    "PURPOSE",
    "InterpretOutcome",
    "Interpreter",
    "build_system",
    "parse_interpret",
    "rule_chain",
]
