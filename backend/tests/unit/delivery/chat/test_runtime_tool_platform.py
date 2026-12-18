from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any

import pytest
from stock_contracts.chat.dto import Citation, ToolResult
from stock_contracts.chat.enums import ChatStatus, DegradeReason, ToolName
from stock_contracts.clock import FrozenClock
from stock_delivery.chat.graph import build_graph
from stock_delivery.chat.interpret import LLM_MODE_DEGRADE_TEXT
from stock_delivery.chat.provider import FakeProvider
from stock_delivery.chat.runtime import ChatRuntime
from stock_delivery.chat.tools import ToolExecutor, ToolRegistry
from stock_review.application.chat.provider import BUILTIN_SPECS, BuiltinToolProvider

pytestmark = pytest.mark.no_db


class _Repo:
    def __init__(self) -> None:
        self.tool_calls: list[dict[str, Any]] = []
        self.llm_calls: list[dict[str, Any]] = []
        self.messages: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.turn_updates: list[dict[str, Any]] = []

    async def list_messages(self, *args: Any, **kwargs: Any) -> list[Any]:
        return []

    async def get_turn(self, user_id: Any, turn_id: str) -> dict[str, Any] | None:
        return None

    async def get_message(self, user_id: Any, message_id: str) -> dict[str, Any] | None:
        return None

    async def update_summary(self, **kwargs: Any) -> None:
        return None

    async def record_tool_call(self, **kwargs: Any) -> None:
        self.tool_calls.append(kwargs)

    async def record_llm_call(self, **kwargs: Any) -> None:
        self.llm_calls.append(kwargs)

    async def append_event(self, **kwargs: Any) -> dict[str, Any]:
        self.events.append(kwargs)
        return {"id": "evt_1", **kwargs}

    async def append_message(self, **kwargs: Any) -> dict[str, Any]:
        self.messages.append(kwargs)
        return {"id": "msg_1"}

    async def update_turn(self, *args: Any, **kwargs: Any) -> None:
        self.turn_updates.append(kwargs)
        return None

    async def increment_turn_count(self, **kwargs: Any) -> None:
        return None

    async def update_focus(self, **kwargs: Any) -> None:
        return None


class _Data:
    async def invoke(self, tool: ToolName, args: Mapping[str, Any]) -> ToolResult:
        return ToolResult(
            tool=tool,
            status=ChatStatus.OK,
            data={
                "asset": {"total_assets": "100,000.00", "total_profit": "1,234.56"},
                "history": {"win_ratio_pct": "55.00%", "max_drawdown": {"mdd_pct": "8.00%"}},
            },
            citations=(
                Citation(
                    citation_id="c1_1",
                    label="本月收益",
                    value_display="1,234.56",
                    source_endpoint="GET /api/v1/dashboard",
                    data_as_of=date(2026, 11, 18),
                ),
            ),
            data_as_of=date(2026, 11, 18),
            row_count=1,
        )


# ── 2026-12-18 合并调用（chat.interpret.v2）装配与 canned 响应 ──────
# `TOOL_PLATFORM_ENABLED` 已删除，工具平台是唯一路径；LLM 一次合并输出
# 「理解字段平铺 + plan 子对象」（purpose=understand_plan），作答调用
# （purpose=answer）仍单独消耗下一条 answer JSON。


def _platform(data: _Data) -> tuple[ToolRegistry, ToolExecutor]:
    builtin = BuiltinToolProvider(data)
    registry = ToolRegistry()
    for spec in BUILTIN_SPECS:
        registry.register(spec, builtin)
    return registry, ToolExecutor(max_calls_per_turn=6)


def _merged_json(
    *,
    intents: list[str],
    resolved_query: str,
    plan: dict[str, Any],
    period: dict[str, Any] | None = None,
    confidence: float = 0.9,
) -> str:
    return json.dumps(
        {
            "intents": intents,
            "confidence": confidence,
            "period": period
            if period is not None
            else {"kind": "month", "value": "2026-11", "label": "本月"},
            "entities": [],
            "constraints": {},
            "resolved_query": resolved_query,
            "needs_citations": True,
            "needs_clarification": False,
            "clarification": None,
            "ambiguities": [],
            "plan": plan,
        }
    )


def _plan_call(*calls: dict[str, Any]) -> dict[str, Any]:
    return {
        "action": "call",
        "tool_calls": list(calls),
        "answer": None,
        "needs_clarification": False,
        "clarification": None,
        "reason": "取数",
    }


_ANSWER_RESPONSE = json.dumps(
    {
        "answer_markdown": "本月收益 1,234.56 元 [[1]]",
        "claims": [
            {
                "claim_id": "k1",
                "text": "本月收益 1,234.56 元",
                "citation_ids": ["c1_1"],
            }
        ],
        "used_citations": ["c1_1"],
        "confidence": "high",
        "followups": [],
    }
)


async def test_runtime_can_execute_via_tool_platform(settings: Any) -> None:
    settings.llm_provider = "auto"
    provider = FakeProvider(
        [
            _merged_json(
                intents=["portfolio"],
                resolved_query="本月赚了多少",
                plan=_plan_call(
                    {"tool_id": "builtin.assets_query", "args": {"period": "2026-11"}},
                    {"tool_id": "builtin.portfolio_snapshot", "args": {}},
                ),
            ),
            _ANSWER_RESPONSE,
        ]
    )
    data = _Data()
    registry, executor = _platform(data)
    repo = _Repo()
    live_events: list[dict[str, Any]] = []
    runtime = ChatRuntime(
        repo=repo,  # type: ignore[arg-type]
        data_port=data,
        llm=provider,
        clock=FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)),
        settings=settings,
        user_id=uuid.uuid4(),
        conversation={
            "id": "cnv_1",
            "summary": "",
            "focus": {},
            "window_turns": 10,
            "summary_version": 0,
        },
        turn_id="trn_1",
        question="本月赚了多少",
        tool_registry=registry,
        tool_executor=executor,
        on_event=live_events.append,
    )
    final = await build_graph(runtime).ainvoke({"question": "本月赚了多少"})
    assert final["status"] == "ok"
    assert "1,234.56" in final["answer"]["answer_markdown"]
    assert len(repo.tool_calls) == 2
    assert {item["tool_name"] for item in repo.tool_calls} == {
        "assets_query",
        "portfolio_snapshot",
    }
    kinds = [event["kind"] for event in runtime.events()]
    assert kinds[0] == "turn.started"
    assert "understanding.started" in kinds
    assert "plan.created" in kinds
    assert "tool.call.started" in kinds
    assert "tool.call.succeeded" in kinds
    assert "answer.started" in kinds
    assert kinds[-1] == "turn.completed"
    # 2026-12-18 合并调用：plan.started/created 由 understand 节点发出，
    # understanding.completed 之后紧跟 plan.created。
    assert kinds.index("understanding.completed") < kinds.index("plan.created")
    assert len(repo.events) == len(runtime.events())
    assert [event["kind"] for event in live_events] == [event["kind"] for event in runtime.events()]


async def test_runtime_llm_planner_executes_plan_and_persists(settings: Any) -> None:
    """CHAT_PLANNER_MODE=llm：合并调用的 plan 段命中 → 执行规划工具 → plan/planner 落库。

    2026-12-18 合并调用：理解与规划在同一次 `understand_plan` 输出里（不再有独立
    planning 调用），本用例验证模型 tool_calls 原样执行、不回落规则工具集。
    """
    original_mode = settings.chat_planner_mode
    settings.llm_provider = "auto"
    settings.chat_planner_mode = "llm"
    try:
        provider = FakeProvider(
            [
                _merged_json(
                    intents=["portfolio"],
                    resolved_query="本月赚了多少",
                    plan=_plan_call(
                        {"tool_id": "builtin.period_summary", "args": {"period": "2026-11"}}
                    ),
                ),
                _ANSWER_RESPONSE,
            ]
        )
        data = _Data()
        registry, executor = _platform(data)
        repo = _Repo()
        live_events: list[dict[str, Any]] = []
        runtime = ChatRuntime(
            repo=repo,  # type: ignore[arg-type]
            data_port=data,
            llm=provider,
            clock=FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)),
            settings=settings,
            user_id=uuid.uuid4(),
            conversation={
                "id": "cnv_1",
                "summary": "",
                "focus": {},
                "window_turns": 10,
                "summary_version": 0,
            },
            turn_id="trn_1",
            question="本月赚了多少",
            tool_registry=registry,
            tool_executor=executor,
            on_event=live_events.append,
        )
        final = await build_graph(runtime).ainvoke({"question": "本月赚了多少"})
    finally:
        settings.chat_planner_mode = original_mode

    assert final["status"] == "ok"

    plan_created = next(event for event in live_events if event["kind"] == "plan.created")
    assert plan_created["payload"]["planner"] == "llm"
    assert plan_created["payload"].get("fallback") is False
    assert plan_created["payload"]["action"] == "call"
    assert plan_created["payload"]["repairs"] == 0

    # 只执行 LLM 规划的工具，不回落到规则工具集
    assert {item["tool_name"] for item in repo.tool_calls} == {"period_summary"}

    # plan / planner 落库到 chat_turn
    assert repo.turn_updates, "update_turn 未被调用"
    persisted = repo.turn_updates[-1]
    assert persisted["planner"] == "llm"
    assert persisted["plan"] is not None
    assert persisted["plan"]["action"] == "call"
    assert persisted["plan"]["calls"][0]["tool_id"] == "builtin.period_summary"


async def test_runtime_llm_mode_failure_degrades_without_rules(settings: Any) -> None:
    """设计 §5.6/AC-5：CHAT_PLANNER_MODE=llm 规划失败 → 降级直答，不回落 RulePlanner。

    2026-12-18 合并调用：失败形态由旧口径的 `action=clarify` 改为
    `plan.action="answer"` + `answer=LLM_MODE_DEGRADE_TEXT`（compose 直答，
    跳过 answer/validate）；planner 仍记 `llm`，工具零调用。
    """
    original_mode = settings.chat_planner_mode
    settings.llm_provider = "auto"
    settings.chat_planner_mode = "llm"
    bad_plan = _plan_call({"tool_id": "builtin.nonexistent", "args": {}})
    try:
        provider = FakeProvider(
            [
                _merged_json(
                    intents=["portfolio"],
                    resolved_query="本月赚了多少",
                    plan=bad_plan,
                    period={"kind": "none"},
                ),
                _merged_json(
                    intents=["portfolio"],
                    resolved_query="本月赚了多少",
                    plan=bad_plan,
                    period={"kind": "none"},
                ),
            ]
        )
        data = _Data()
        registry, executor = _platform(data)
        repo = _Repo()
        live_events: list[dict[str, Any]] = []
        runtime = ChatRuntime(
            repo=repo,  # type: ignore[arg-type]
            data_port=data,
            llm=provider,
            clock=FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)),
            settings=settings,
            user_id=uuid.uuid4(),
            conversation={
                "id": "cnv_1",
                "summary": "",
                "focus": {},
                "window_turns": 10,
                "summary_version": 0,
            },
            turn_id="trn_1",
            question="本月赚了多少",
            tool_registry=registry,
            tool_executor=executor,
            on_event=live_events.append,
        )
        final = await build_graph(runtime).ainvoke({"question": "本月赚了多少"})
    finally:
        settings.chat_planner_mode = original_mode

    # 降级文案直答：不走 answer LLM、不取数、不回落规则工具集；
    # 2026-12-18 收口：LLM 故障的降级文案记 degraded + degrade_reason（不是 ok）。
    assert final["status"] == "degraded"
    assert final["degrade_reason"] == DegradeReason.LLM_BAD_RESPONSE.value
    assert final["answer"]["answer_markdown"] == LLM_MODE_DEGRADE_TEXT
    assert [call["purpose"] for call in provider.calls] == ["understand_plan", "understand_plan"]
    assert repo.tool_calls == []

    plan_created = next(event for event in live_events if event["kind"] == "plan.created")
    assert plan_created["payload"]["planner"] == "llm"
    assert plan_created["payload"]["fallback"] is True
    assert plan_created["payload"]["action"] == "answer"

    # plan / planner 落库到 chat_turn
    assert repo.turn_updates, "update_turn 未被调用"
    persisted = repo.turn_updates[-1]
    assert persisted["planner"] == "llm"
    assert persisted["plan"] is not None
    assert persisted["plan"]["action"] == "answer"
    assert persisted["plan"]["answer"] == LLM_MODE_DEGRADE_TEXT


async def test_planner_clarify_answers_directly_without_answer_llm(settings: Any) -> None:
    """超出交易复盘范围（天气）：planner 的澄清文案直接产出回答，跳过 answer LLM。

    2026-12-18 合并调用：澄清文案来自合并输出 `plan.action=clarify`（取
    `plan.clarification`），整轮只有一次 `understand_plan` 调用；且规划级澄清按
    澄清语义产 `needs_clarification` 草稿（不再是 ok 直答），走 validate → persist
    （跳过 answer，AGENTS.md chat §1/§3a）。
    """
    original_mode = settings.chat_planner_mode
    settings.llm_provider = "auto"
    settings.chat_planner_mode = "llm"
    clarify_reason = "这个问题超出交易复盘范围；请改问资产概览、期间收益或绩效指标。"
    try:
        provider = FakeProvider(
            [
                _merged_json(
                    intents=["unknown"],
                    resolved_query="明天天气怎么样",
                    plan={
                        "action": "clarify",
                        "tool_calls": [],
                        "answer": None,
                        "needs_clarification": True,
                        "clarification": clarify_reason,
                        "reason": clarify_reason,
                    },
                    period={"kind": "none"},
                    confidence=0.95,
                ),
            ]
        )
        data = _Data()
        registry, executor = _platform(data)
        repo = _Repo()
        runtime = ChatRuntime(
            repo=repo,  # type: ignore[arg-type]
            data_port=data,
            llm=provider,
            clock=FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)),
            settings=settings,
            user_id=uuid.uuid4(),
            conversation={
                "id": "cnv_1",
                "summary": "",
                "focus": {},
                "window_turns": 10,
                "summary_version": 0,
            },
            turn_id="trn_1",
            question="明天天气怎么样",
            tool_registry=registry,
            tool_executor=executor,
        )
        final = await build_graph(runtime).ainvoke({"question": "明天天气怎么样"})
    finally:
        settings.chat_planner_mode = original_mode

    # 澄清草稿（needs_clarification），文案取 plan.clarification；不走 answer LLM
    assert final["status"] == "needs_clarification"
    assert final["answer"]["status"] == "needs_clarification"
    assert final["answer"]["answer_markdown"] == clarify_reason
    assert final["answer"]["fallback"] is False
    assert [call["purpose"] for call in provider.calls] == ["understand_plan"]
    assert repo.tool_calls == []
    kinds = [event["kind"] for event in runtime.events()]
    # 2026-12-18 合并调用：clarify 草稿走 validate → persist（跳过 answer）
    assert "validation.started" in kinds
    assert "validation.passed" in kinds
    assert "answer.started" not in kinds


async def test_planner_answer_without_tools_returns_plan_text(settings: Any) -> None:
    """planner 判定无需取数（action=answer）：直接返回规划输出，不调工具也不再调 answer LLM。

    2026-12-18 合并调用：直接回答来自合并输出 `plan.answer`，整轮只有一次
    `understand_plan` 调用。
    """
    original_mode = settings.chat_planner_mode
    settings.llm_provider = "auto"
    settings.chat_planner_mode = "llm"
    plan_text = (
        "我是个人交易复盘助手，只根据你自己的账单与资产数据回答；不需要查询数据库就能说明这一点。"
    )
    try:
        provider = FakeProvider(
            [
                _merged_json(
                    intents=["unknown"],
                    resolved_query="你是谁",
                    plan={
                        "action": "answer",
                        "tool_calls": [],
                        "answer": plan_text,
                        "needs_clarification": False,
                        "clarification": None,
                        "reason": "无需取数即可回答",
                    },
                    period={"kind": "none"},
                ),
            ]
        )
        data = _Data()
        registry, executor = _platform(data)
        repo = _Repo()
        runtime = ChatRuntime(
            repo=repo,  # type: ignore[arg-type]
            data_port=data,
            llm=provider,
            clock=FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)),
            settings=settings,
            user_id=uuid.uuid4(),
            conversation={
                "id": "cnv_1",
                "summary": "",
                "focus": {},
                "window_turns": 10,
                "summary_version": 0,
            },
            turn_id="trn_1",
            question="你是谁",
            tool_registry=registry,
            tool_executor=executor,
        )
        final = await build_graph(runtime).ainvoke({"question": "你是谁"})
    finally:
        settings.chat_planner_mode = original_mode

    assert final["status"] == "ok"
    assert final["answer"]["answer_markdown"] == plan_text
    assert [call["purpose"] for call in provider.calls] == ["understand_plan"]
    assert repo.tool_calls == []


async def test_rules_planner_clarify_uses_readable_text(settings: Any) -> None:
    """规则 planner 的「无匹配能力」是内部码，不能直接透给用户。

    attribution 能力已下线且无规则路由，正好命中规则 planner 的 clarify 分支。
    2026-12-18 合并调用：rules 模式仍发合并调用（理解质量需要 LLM），但忽略
    `plan` 段、强制 RulePlanner。
    """
    original_mode = settings.chat_planner_mode
    settings.llm_provider = "auto"
    settings.chat_planner_mode = "rules"
    try:
        provider = FakeProvider(
            [
                _merged_json(
                    intents=["attribution"],
                    resolved_query="为什么亏",
                    plan={
                        "action": "answer",
                        "tool_calls": [],
                        "answer": "模型自答会被 rules 模式忽略",
                        "needs_clarification": False,
                        "clarification": None,
                        "reason": "rules 模式忽略 plan 段",
                    },
                    period={"kind": "none"},
                ),
            ]
        )
        data = _Data()
        registry, executor = _platform(data)
        repo = _Repo()
        runtime = ChatRuntime(
            repo=repo,  # type: ignore[arg-type]
            data_port=data,
            llm=provider,
            clock=FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)),
            settings=settings,
            user_id=uuid.uuid4(),
            conversation={
                "id": "cnv_1",
                "summary": "",
                "focus": {},
                "window_turns": 10,
                "summary_version": 0,
            },
            turn_id="trn_1",
            question="为什么亏",
            tool_registry=registry,
            tool_executor=executor,
        )
        final = await build_graph(runtime).ainvoke({"question": "为什么亏"})
    finally:
        settings.chat_planner_mode = original_mode

    assert final["status"] == "ok"
    answer = final["answer"]["answer_markdown"]
    assert "没有可用的查询能力" in answer
    assert "工具目录" not in answer
    assert repo.tool_calls == []
