from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any

import pytest
from stock_contracts.chat.dto import Citation, PeriodSpec, ToolResult, Understanding
from stock_contracts.chat.enums import ChatStatus
from stock_contracts.clock import FrozenClock
from stock_delivery.chat.graph import build_graph
from stock_delivery.chat.provider import FakeProvider
from stock_delivery.chat.runtime import ChatRuntime, _compact_results_for_llm, _next_focus
from stock_delivery.chat.tools import ToolExecutor, ToolRegistry
from stock_review.application.chat.provider import BUILTIN_SPECS, BuiltinToolProvider

pytestmark = pytest.mark.no_db


class _Repo:
    def __init__(self) -> None:
        self.tool_calls = []
        self.llm_calls = []
        self.messages = []

    async def list_messages(self, *args, **kwargs):
        return []

    async def get_turn(self, user_id, turn_id):
        return None

    async def update_summary(self, **kwargs):
        return None

    async def record_tool_call(self, **kwargs):
        self.tool_calls.append(kwargs)

    async def record_llm_call(self, **kwargs):
        self.llm_calls.append(kwargs)

    async def append_message(self, **kwargs):
        self.messages.append(kwargs)
        return {"id": "msg_1"}

    async def update_turn(self, *args, **kwargs):
        return None

    async def increment_turn_count(self, **kwargs):
        return None

    async def update_focus(self, **kwargs):
        return None


class _Data:
    async def invoke(self, tool, args):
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
                    value_display="-1234.56",
                    source_endpoint="GET /api/v1/dashboard",
                    data_as_of=date(2026, 11, 18),
                ),
            ),
            data_as_of=date(2026, 11, 18),
            row_count=1,
        )


# ── 2026-12-18 合并调用（chat.interpret.v2）装配与 canned 响应 ──────
# `tool_registry`/`tool_executor` 现在是 ChatRuntime 必填参数；LLM 一次合并
# 输出「理解字段平铺 + plan 子对象」，随后的作答调用（purpose=answer）仍单独
# 消耗一条 answer JSON。


def _platform(data: Any) -> tuple[ToolRegistry, ToolExecutor]:
    builtin = BuiltinToolProvider(data)
    registry = ToolRegistry()
    for spec in BUILTIN_SPECS:
        registry.register(spec, builtin)
    return registry, ToolExecutor(max_calls_per_turn=6)


def _merged_json(
    *,
    intents: Sequence[str],
    resolved_query: str,
    calls: Sequence[Mapping[str, Any]] | None = None,
    plan_answer: str | None = None,
    plan_clarification: str | None = None,
    period: Mapping[str, Any] | None = None,
    confidence: float = 0.9,
    needs_citations: bool = True,
) -> str:
    """合并输出：理解字段平铺 + `plan`（tool_calls | answer | clarify 三选一）。"""
    if calls is not None:
        plan: dict[str, Any] = {
            "action": "call",
            "tool_calls": [dict(item) for item in calls],
            "answer": None,
            "needs_clarification": False,
            "clarification": None,
            "reason": "按问题取数",
        }
    elif plan_clarification is not None:
        plan = {
            "action": "clarify",
            "tool_calls": [],
            "answer": None,
            "needs_clarification": True,
            "clarification": plan_clarification,
            "reason": plan_clarification,
        }
    else:
        plan = {
            "action": "answer",
            "tool_calls": [],
            "answer": plan_answer,
            "needs_clarification": False,
            "clarification": None,
            "reason": plan_answer,
        }
    return json.dumps(
        {
            "intents": list(intents),
            "confidence": confidence,
            "period": period
            if period is not None
            else {"kind": "month", "value": "2026-11", "label": "本月"},
            "entities": [],
            "constraints": {},
            "resolved_query": resolved_query,
            "needs_citations": needs_citations,
            "needs_clarification": False,
            "clarification": None,
            "ambiguities": [],
            "plan": plan,
        }
    )


_PORTFOLIO_CALLS: tuple[dict[str, Any], ...] = (
    {"tool_id": "builtin.assets_query", "args": {"period": "2026-11"}},
    {"tool_id": "builtin.portfolio_snapshot", "args": {}},
)

_MERGED_PORTFOLIO = _merged_json(
    intents=["portfolio"], resolved_query="本月赚了多少", calls=_PORTFOLIO_CALLS
)


def _answer_response(text: str) -> str:
    return json.dumps(
        {
            "answer_markdown": text,
            "claims": [],
            "used_citations": ["c1_1"],
            "confidence": "medium",
            "followups": [],
        }
    )


async def test_runtime_template_and_llm_path(settings) -> None:
    settings.llm_provider = "auto"
    provider = FakeProvider(
        [
            _MERGED_PORTFOLIO,
            json.dumps(
                {
                    "answer_markdown": "本月收益 -1,234.56 元 [[1]]",
                    "claims": [
                        {
                            "claim_id": "k1",
                            "text": "本月收益 -1,234.56 元",
                            "citation_ids": ["c1_1"],
                        }
                    ],
                    "used_citations": ["c1_1"],
                    "confidence": "high",
                    "followups": [],
                }
            ),
        ]
    )
    repo = _Repo()
    data = _Data()
    registry, executor = _platform(data)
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
    )
    final = await build_graph(runtime).ainvoke({"question": "本月赚了多少"})
    assert final["status"] == "ok"
    assert "1,234.56" in final["answer"]["answer_markdown"]
    assert len(repo.tool_calls) >= 1
    assert len(repo.llm_calls) >= 2
    assert runtime.assistant_message_id == "msg_1"


async def test_restore_from_state_rebuilds_runtime(settings) -> None:
    """checkpoint 恢复只给 state：新 runtime 必须能重建 dataclass 与事件游标。"""
    settings.llm_provider = "auto"
    provider = FakeProvider([_MERGED_PORTFOLIO, _answer_response("本月收益 -1,234.56 元 [[1]]")])
    data = _Data()
    registry, executor = _platform(data)
    kwargs = {
        "repo": _Repo(),
        "data_port": data,
        "clock": FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)),
        "settings": settings,
        "user_id": uuid.uuid4(),
        "conversation": {
            "id": "cnv_1",
            "summary": "",
            "focus": {},
            "window_turns": 10,
            "summary_version": 0,
        },
        "turn_id": "trn_1",
        "question": "本月赚了多少",
        "tool_registry": registry,
        "tool_executor": executor,
    }
    first = ChatRuntime(llm=provider, **kwargs)  # type: ignore[arg-type]
    final = await build_graph(first).ainvoke({"question": "本月赚了多少"})
    assert final["events"], "节点出口必须把事件快照写回 state"

    restored = ChatRuntime(llm=FakeProvider([]), **kwargs)  # type: ignore[arg-type]
    restored.restore_from_state(final)  # type: ignore[arg-type]

    assert restored._understanding is not None
    assert restored._understanding.resolved_query == "本月赚了多少"
    assert restored._template is not None
    assert "1,234.56" in restored._template.answer_markdown
    assert restored._citations and restored._citations[0].citation_id == "c1_1"
    assert restored._bundle is not None
    assert restored._bundle.usage.window_turns >= 0
    assert restored._tool_logs and restored._tool_seq >= 1
    assert restored.event_seq >= 1
    assert restored.question == "本月赚了多少"


async def test_llm_answer_without_numbers_keeps_template_numbers(settings) -> None:
    settings.llm_provider = "auto"
    provider = FakeProvider(
        [
            _MERGED_PORTFOLIO,
            json.dumps(
                {
                    "answer_markdown": "整体表现平稳，建议继续关注。",
                    "claims": [],
                    "used_citations": [],
                    "confidence": "medium",
                    "followups": [],
                }
            ),
        ]
    )
    repo = _Repo()
    data = _Data()
    registry, executor = _platform(data)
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
    )
    final = await build_graph(runtime).ainvoke({"question": "本月赚了多少"})
    assert final["status"] == "ok"
    assert "100,000.00" in final["answer"]["answer_markdown"]
    assert "整体表现平稳" in final["answer"]["answer_markdown"]


#: 理解段坏类型（intents 给成字符串而非数组）的合并输出：必须回退、不能 500。
_MERGED_BAD_UNDERSTANDING = json.dumps(
    {
        "intents": "trades",
        "confidence": 0.9,
        "plan": {
            "action": "call",
            "tool_calls": [{"tool_id": "builtin.trades_query", "args": {"period": "2026-11"}}],
        },
    }
)


async def test_invalid_understanding_json_falls_back_without_500(settings) -> None:
    """坏类型理解段（intents 为字符串）必须回退规则理解，不能 500。

    2026-12-18 合并调用：坏输出出现在合并 JSON 的理解段，先按契约修复 1 次
    （`plan.repair`，多消耗 1 条 canned 合并输出），仍坏 → 整体规则兜底；
    计数由旧口径的 2 条变 3 条 chat_llm_call（合并调用×2 + 作答×1）。
    语义断言不变：规则理解 intents=portfolio、degrade_reason=LLM_BAD_RESPONSE、
    persist 补「切换到 glm-4-flash」提示。
    """
    settings.llm_provider = "auto"
    provider = FakeProvider(
        [
            _MERGED_BAD_UNDERSTANDING,
            _MERGED_BAD_UNDERSTANDING,
            json.dumps(
                {
                    "answer_markdown": "本月收益 -1,234.56 元 [[1]]",
                    "claims": [],
                    "used_citations": ["c1_1"],
                    "confidence": "medium",
                    "followups": [],
                }
            ),
        ]
    )
    repo = _Repo()
    data = _Data()
    registry, executor = _platform(data)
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
    )
    final = await build_graph(runtime).ainvoke({"question": "本月赚了多少"})
    assert final["understanding"]["intents"][0] == "portfolio"
    assert final["degrade_reason"] == "LLM_BAD_RESPONSE"
    assert len(repo.llm_calls) == 3
    assert [call["purpose"] for call in provider.calls] == [
        "understand_plan",
        "understand_plan",
        "answer",
    ]
    # 理解失败但答案成功：persist 补「切换到 glm-4-flash」提示（fake-chat 非推荐模型）。
    assert "切换到 glm-4-flash" in (final["answer"].get("what_to_do") or "")


class _FlakyProvider:
    provider = "fake"
    model = "fake-chat"

    def __init__(self, items):
        self.items = list(items)
        self.calls = 0

    async def complete_messages(self, **_kwargs):
        from stock_contracts.chat.dto import LlmResult

        self.calls += 1
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return LlmResult(content=item, provider="fake", model="fake-chat")


async def test_timeout_retries_both_understanding_and_answer(settings) -> None:
    from stock_contracts.chat.enums import DegradeReason
    from stock_delivery.chat.provider import LlmError

    settings.llm_provider = "auto"
    settings.llm_retry_on_429 = 1
    settings.llm_retry_backoff_seconds = 0
    provider = _FlakyProvider(
        [
            LlmError(DegradeReason.LLM_TIMEOUT, "Request timed out"),
            _merged_json(
                intents=["portfolio"],
                resolved_query="本月赚了多少",
                calls=_PORTFOLIO_CALLS,
                period={"kind": "month", "value": "2026-11"},
            ),
            LlmError(DegradeReason.LLM_TIMEOUT, "Request timed out"),
            _answer_response("本月收益 -1,234.56 元 [[1]]"),
        ]
    )
    repo = _Repo()
    data = _Data()
    registry, executor = _platform(data)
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
    )
    final = await build_graph(runtime).ainvoke({"question": "本月赚了多少"})
    assert final["status"] == "ok"
    assert provider.calls == 4
    assert len(repo.llm_calls) == 4


def test_next_focus_drops_empty_and_period_security_fields() -> None:
    understanding = Understanding(
        intents=(),
        confidence=0.9,
        period=PeriodSpec(kind="month", value="2026-11"),
        entities=(),
        resolved_query="本月有哪些操作",
    )
    focus = _next_focus(
        {"period": "2026-10", "security_code": "", "security_name": "本月"},
        understanding,
    )
    assert focus == {"period": "2026-11"}


# ── 降级提示：切换到推荐模型（2026-11-22）───────────────────
def test_model_switch_hint_matrix() -> None:
    from stock_contracts.chat.enums import DegradeReason
    from stock_delivery.chat.runtime import RECOMMENDED_MODEL, _model_switch_hint

    assert RECOMMENDED_MODEL == "glm-4-flash"
    hint = _model_switch_hint(DegradeReason.LLM_RATE_LIMITED, "mimo-v2.6-pro")
    assert hint is not None
    assert "mimo-v2.6-pro" in hint
    assert "glm-4-flash" in hint
    assert "设置" in hint
    # 字符串原因（turn 级 degrade_reason）同样识别
    assert _model_switch_hint("LLM_TIMEOUT", "mimo-v2.6-flash") is not None
    # 推荐模型自身失败不提示切换到自己
    assert _model_switch_hint(DegradeReason.LLM_RATE_LIMITED, "glm-4-flash") is None
    # 非模型调用失败 / 未知原因 / 无原因不提示
    assert _model_switch_hint(DegradeReason.CONTEXT_OVERFLOW, "mimo-v2.6-pro") is None
    assert _model_switch_hint(DegradeReason.TOOL_UNAVAILABLE, "mimo-v2.6-pro") is None
    assert _model_switch_hint("NOPE", "mimo-v2.6-pro") is None
    assert _model_switch_hint(None, "mimo-v2.6-pro") is None


async def test_model_failure_answer_fallback_hints_switch(settings) -> None:
    """非推荐模型答案调用失败：降级草稿提示切换到 glm-4-flash。"""
    from stock_contracts.chat.enums import DegradeReason
    from stock_delivery.chat.provider import LlmError

    settings.llm_provider = "auto"
    merged = _merged_json(
        intents=["portfolio"],
        resolved_query="本月赚了多少",
        calls=_PORTFOLIO_CALLS,
    )
    error = LlmError(DegradeReason.LLM_RATE_LIMITED, "rate limited", retryable=True)
    provider = _FlakyProvider([merged, error, error, error])
    provider.model = "mimo-v2.6-pro"
    repo = _Repo()
    data = _Data()
    registry, executor = _platform(data)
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
    )
    final = await build_graph(runtime).ainvoke({"question": "本月赚了多少"})
    answer = final["answer"]
    assert answer["fallback"] is True
    assert answer["degrade_reason"] == "LLM_RATE_LIMITED"
    assert "切换到 glm-4-flash" in answer["what_to_do"]
    assert "mimo-v2.6-pro" in answer["what_to_do"]


class _TwoCitationData:
    """同一来源的两条引用：证据包应聚合 source，且 results 内不再重复 citations。"""

    async def invoke(self, tool, args):
        params = {"period": "2026-11"}
        return ToolResult(
            tool=tool,
            status=ChatStatus.OK,
            data={"history": {"win_ratio_pct": "55.00%"}},
            citations=(
                Citation(
                    citation_id="c1_1",
                    label="胜率",
                    value_display="55.00%",
                    source_endpoint="GET /api/v1/dashboard",
                    source_params=params,
                    data_as_of=date(2026, 11, 18),
                ),
                Citation(
                    citation_id="c1_2",
                    label="最大回撤",
                    value_display="8.00%",
                    source_endpoint="GET /api/v1/dashboard",
                    source_params=params,
                    data_as_of=date(2026, 11, 18),
                ),
            ),
            data_as_of=date(2026, 11, 18),
            row_count=1,
        )


class _CountData:
    async def invoke(self, tool, args):
        return ToolResult(
            tool=tool,
            status=ChatStatus.OK,
            data={"summary": {"count": 3}, "items": []},
            row_count=0,
        )


class _NullFieldData:
    async def invoke(self, tool, args):
        return ToolResult(
            tool=tool,
            status=ChatStatus.OK,
            data={
                "items": [
                    {
                        "trade_date": "2026-11-03",
                        "security_code": "600000",
                        "security_name": "浦发银行",
                        "side": "buy",
                        "category_label": "买入",
                        "quantity": "100",
                        "price": "10.00",
                        "amount": "1,000.00",
                        "flags": ["first_entry"],
                        "bucket": None,
                        "quality": "",
                    }
                ],
                "period": "2026-11",
                "summary": {"count": 1},
                "next_cursor": None,
                "has_more": False,
            },
            data_as_of=None,
            row_count=1,
        )


def _runtime(settings, provider, data: Any, question: str) -> ChatRuntime:
    registry, executor = _platform(data)
    return ChatRuntime(
        repo=_Repo(),  # type: ignore[arg-type]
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
        question=question,
        tool_registry=registry,
        tool_executor=executor,
    )


async def test_answer_evidence_minimal_citation_index(settings) -> None:
    """2026-12-18 citations 口径：模型只见 [[n]] 标注索引（number/label/value），
    citation_id/来源/版本只用于回答后校验；used_citations 按正文 [[n]] 回填。"""
    settings.llm_provider = "auto"
    provider = FakeProvider(
        [
            _merged_json(
                intents=["performance"],
                resolved_query="本月胜率多少",
                calls=[{"tool_id": "builtin.performance_metrics", "args": {"period": "2026-11"}}],
            ),
            json.dumps(
                {
                    "answer_markdown": "本月胜率 55.00% [[1]]",
                    "claims": [],
                    "confidence": "high",
                    "followups": [],
                }
            ),
        ]
    )
    runtime = _runtime(settings, provider, _TwoCitationData(), "本月胜率多少")
    final = await build_graph(runtime).ainvoke({"question": "本月胜率多少"})
    assert final["status"] == "ok"
    answer_call = next(call for call in provider.calls if call["purpose"] == "answer")
    evidence = json.loads(answer_call["messages"][1]["content"])
    # results 内不重复 citations；顶层只有最小引用索引。
    assert all("citations" not in result for result in evidence["results"])
    assert "citation_sources" not in evidence
    assert evidence["citations"] == [
        {"number": 1, "label": "胜率", "value_display": "55.00%"},
        {"number": 2, "label": "最大回撤", "value_display": "8.00%"},
    ]
    for key in (
        "citation_id",
        "source_endpoint",
        "source_params",
        "definition_version",
        "data_as_of",
    ):
        assert key not in evidence["citations"][0]
    # 提示词不再讲引用内部结构（citations 只用于回答后校验）。
    system_text = answer_call["messages"][0]["content"]
    assert "citation_id" not in system_text and "citation_sources" not in system_text
    assert "「引用索引」只用于 [[n]] 标注和回答后的系统校验" in system_text
    # 模型不再维护引用 id：used_citations 按正文 [[n]] 标注回填。
    assert final["answer"]["used_citations"] == ["c1_1"]


async def test_answer_evidence_prunes_null_and_empty_fields_only_for_llm(settings) -> None:
    """LLM 上下文递归剔除 null/空串；落库 result 保持原结构（trace/前端不变）。"""
    settings.llm_provider = "auto"
    provider = FakeProvider(
        [
            _merged_json(
                intents=["trades"],
                resolved_query="本月有哪些操作",
                calls=[{"tool_id": "builtin.trades_query", "args": {"period": "2026-11"}}],
                needs_citations=False,
            ),
            json.dumps(
                {
                    "answer_markdown": "本月有几笔操作。",
                    "claims": [],
                    "used_citations": [],
                    "confidence": "high",
                    "followups": [],
                }
            ),
        ]
    )
    repo = _Repo()
    data = _NullFieldData()
    registry, executor = _platform(data)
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
        question="本月有哪些操作",
        tool_registry=registry,
        tool_executor=executor,
    )
    await build_graph(runtime).ainvoke({"question": "本月有哪些操作"})

    answer_call = next(call for call in provider.calls if call["purpose"] == "answer")
    evidence = json.loads(answer_call["messages"][1]["content"])
    result = evidence["results"][0]
    assert "data_as_of" not in result  # 顶层 None 字段被剔除
    assert "next_cursor" not in result["data"]
    item = result["data"]["items"][0]
    assert "bucket" not in item and "quality" not in item
    assert item["flags"] == ["first_entry"]  # 非空数组保留

    # 落库 result 仍保留原始 null（trace API 与前端展示不受影响）
    stored = repo.tool_calls[-1]["result"]
    assert stored["data_as_of"] is None
    assert stored["data"]["next_cursor"] is None
    assert stored["data"]["items"][0]["bucket"] is None


async def test_answer_evidence_omits_citations_for_count_only_question(settings) -> None:
    settings.llm_provider = "auto"
    provider = FakeProvider(
        [
            _merged_json(
                intents=["trades"],
                resolved_query="本月有多少笔操作",
                calls=[{"tool_id": "builtin.trades_query", "args": {"period": "2026-11"}}],
                needs_citations=False,
            ),
            json.dumps(
                {
                    "answer_markdown": "本月共有 3 笔流水。",
                    "claims": [],
                    "used_citations": [],
                    "confidence": "high",
                    "followups": [],
                }
            ),
        ]
    )
    runtime = _runtime(settings, provider, _CountData(), "本月有多少笔操作")
    final = await build_graph(runtime).ainvoke({"question": "本月有多少笔操作"})
    assert final["status"] == "ok"
    answer_call = next(call for call in provider.calls if call["purpose"] == "answer")
    evidence = json.loads(answer_call["messages"][1]["content"])
    assert "citations" not in evidence
    assert "citation_sources" not in evidence
    assert "不输出 [[n]] 引用标记" in answer_call["messages"][0]["content"]


async def test_understanding_structured_failure_emits_fallback_event(settings) -> None:
    """理解模型返回空 JSON（结构化失败）时，时间线必须留痕，不能静默兜底。

    2026-12-18 合并调用：兜底事件 reason 由旧口径 `structured_failure` 改为
    合并流程的 `understanding_low_quality`（空对象 → 理解段低质量 → 整体规则兜底）。
    """
    settings.llm_provider = "auto"
    provider = FakeProvider(
        [
            "{}",
            json.dumps(
                {
                    "answer_markdown": "本月收益 -1,234.56 元 [[1]]",
                    "claims": [],
                    "used_citations": ["c1_1"],
                    "confidence": "high",
                    "followups": [],
                }
            ),
        ]
    )
    repo = _Repo()
    data = _Data()
    registry, executor = _platform(data)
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
    )
    await build_graph(runtime).ainvoke({"question": "本月赚了多少"})
    events = runtime.events()
    kinds = [event["kind"] for event in events]
    assert "understanding.fallback" in kinds
    fallback = next(event for event in events if event["kind"] == "understanding.fallback")
    assert fallback["payload"]["reason"] == "understanding_low_quality"
    completed = next(event for event in events if event["kind"] == "understanding.completed")
    assert completed["payload"]["fallback"] is True


async def test_state_keeps_promoted_fields_for_resume(settings) -> None:
    """状态提升：bundle/template/citations/plan/留痕 必须写回最终 state，且可 JSON 往返。"""
    settings.llm_provider = "auto"
    provider = FakeProvider([_MERGED_PORTFOLIO, _answer_response("本月收益 -1,234.56 元 [[1]]")])
    runtime = _runtime(settings, provider, _Data(), "本月赚了多少")
    final = await build_graph(runtime).ainvoke({"question": "本月赚了多少"})

    assert final["status"] == "ok"
    # 跨节点产物已进入 state（供 persist / 恢复消费）
    assert "window_turns" in final["bundle"]["usage"]
    assert final["template"]["answer_markdown"]
    assert final["citations"] and final["citations"][0]["citation_id"] == "c1_1"
    assert final["tool_logs"] and final["tool_logs"][0]["tool_name"]
    assert len(final["llm_logs"]) >= 2
    assert final["llm_used"] is True
    assert "last_planner" in final
    # state 全量 JSON 可序列化（checkpoint 前提）
    json.loads(json.dumps(final))


def _compact_item_result(tool: str, n: int) -> dict[str, Any]:
    return {
        "tool": tool,
        "status": "ok",
        "data": {"items": [{"i": i} for i in range(n)], "row_count": n},
    }


def test_compact_results_for_llm_keeps_head_and_tail_when_over_20() -> None:
    """所有工具统一：items 超过 20 条取前 10 + 后 10，≤20 条原样保留。"""
    out = _compact_results_for_llm(
        [
            _compact_item_result("rounds_query", 150),
            _compact_item_result("trades_query", 20),
            _compact_item_result("rounds_query", 21),
        ]
    )

    large = out[0]["data"]
    assert len(large["items"]) == 20
    # 前 10（0..9）+ 后 10（140..149），兼顾排序两端。
    assert [item["i"] for item in large["items"]] == list(range(10)) + list(range(140, 150))
    assert large["items_truncated_for_llm"] is True

    exactly_twenty = out[1]["data"]
    assert len(exactly_twenty["items"]) == 20
    assert "items_truncated_for_llm" not in exactly_twenty

    just_over = out[2]["data"]
    assert len(just_over["items"]) == 20
    assert [item["i"] for item in just_over["items"]] == list(range(10)) + list(range(11, 21))
    assert just_over["items_truncated_for_llm"] is True


def test_compact_results_for_llm_attaches_tool_args() -> None:
    """每条证据附带该工具本次入参，让模型知道结果是按条件查询的子集。"""
    out = _compact_results_for_llm(
        [
            _compact_item_result("rounds_query", 3),
            _compact_item_result("data_quality", 0),
            _compact_item_result("trades_query", 1),
            _compact_item_result("trades_query", 1),
        ],
        [
            {
                "tool_name": "rounds_query",
                "args": {"period": "2026", "sort": "pnl", "sort_dir": "desc"},
            },
            {"tool_name": "data_quality", "args": {}},
            {"tool_name": "trades_query", "args": {"period": "2026-01"}},
            {"tool_name": "trades_query", "args": {"period": "2026-02"}},
        ],
    )

    assert out[0]["args"] == {"period": "2026", "sort": "pnl", "sort_dir": "desc"}
    # 空入参不附加，避免每条证据都带空对象。
    assert "args" not in out[1]
    # 同工具多次调用按出现顺序一一配对。
    assert out[2]["args"] == {"period": "2026-01"}
    assert out[3]["args"] == {"period": "2026-02"}


# ── 校验重试上限（2026-12-17：残留 validation_errors 曾导致图内死循环）──────
_UNDERSTANDING = _MERGED_PORTFOLIO


def _runtime_for_retry(settings: Any, provider: FakeProvider) -> ChatRuntime:
    return _runtime(settings, provider, _Data(), "本月赚了多少")


async def test_validation_retry_then_success_uses_exactly_two_answer_calls(settings) -> None:
    """首答被校验拒绝、二次通过后必须立刻 persist，不能因残留错误继续重试。

    2026-12-18 合并调用：首条 canned 为合并输出（purpose=understand_plan）。
    """
    settings.llm_provider = "auto"
    provider = FakeProvider(
        [
            _UNDERSTANDING,
            _answer_response("本月收益 999.99 元。"),
            _answer_response("本月收益 -1,234.56 元 [[1]]"),
            _answer_response("这条不应该被调用"),
        ]
    )
    runtime = _runtime_for_retry(settings, provider)
    final = await build_graph(runtime).ainvoke({"question": "本月赚了多少"})

    assert final["status"] == "ok"
    assert "-1,234.56" in final["answer"]["answer_markdown"]
    assert [call["purpose"] for call in provider.calls] == ["understand_plan", "answer", "answer"]
    kinds = [event["kind"] for event in runtime.events()]
    assert kinds.count("validation.passed") == 1
    completed = runtime.events()[-1]
    assert completed["kind"] == "turn.completed"
    assert completed["payload"]["answer_attempts"] == 2


async def test_validation_failure_stops_after_two_answer_calls(settings) -> None:
    """两次作答都不过校验 → 直接降级，不再发起第三次 answer 调用。

    2026-12-18 合并调用：首条 canned 为合并输出（purpose=understand_plan）。
    """
    settings.llm_provider = "auto"
    provider = FakeProvider(
        [
            _UNDERSTANDING,
            _answer_response("本月收益 999.99 元。"),
            _answer_response("本月收益 888.88 元。"),
            _answer_response("这条不应该被调用"),
        ]
    )
    runtime = _runtime_for_retry(settings, provider)
    final = await build_graph(runtime).ainvoke({"question": "本月赚了多少"})

    assert final["status"] == "degraded"
    assert final["degrade_reason"] == "ANSWER_VALIDATION_FAILED"
    assert final["answer"]["retryable"] is False
    assert "切换到" not in (final["answer"].get("what_to_do") or "")
    assert [call["purpose"] for call in provider.calls] == ["understand_plan", "answer", "answer"]


async def test_llm_call_budget_degrades_without_extra_calls(settings: Any) -> None:
    """单轮 LLM 调用次数超预算：直接降级，不再发起后续调用。

    2026-12-18 合并调用：理解+规划是同一次 `understand_plan` 调用。
    """
    settings.llm_provider = "auto"
    settings.chat_max_llm_calls_per_turn = 1
    provider = FakeProvider(
        [
            _UNDERSTANDING,
            _answer_response("本月收益 -1,234.56 元 [[1]]"),
        ]
    )
    runtime = _runtime_for_retry(settings, provider)
    final = await build_graph(runtime).ainvoke({"question": "本月赚了多少"})

    assert final["status"] == "degraded"
    assert final["degrade_reason"] == "LLM_CALL_BUDGET_EXCEEDED"
    assert final["answer"]["retryable"] is False
    assert [call["purpose"] for call in provider.calls] == ["understand_plan"]
    kinds = [event["kind"] for event in runtime.events()]
    assert "llm.budget.exceeded" in kinds


async def test_turn_deadline_budget_blocks_llm_calls(settings: Any) -> None:
    """整轮墙钟超预算：理解/作答都不再出站，直接降级。"""
    settings.llm_provider = "auto"
    settings.chat_llm_budget_seconds = 0.000001
    provider = FakeProvider([_UNDERSTANDING, _answer_response("本月收益 -1,234.56 元 [[1]]")])
    runtime = _runtime_for_retry(settings, provider)
    final = await build_graph(runtime).ainvoke({"question": "本月赚了多少"})

    assert final["status"] == "degraded"
    assert final["degrade_reason"] == "LLM_CALL_BUDGET_EXCEEDED"
    assert provider.calls == []


async def test_persist_stores_citations_in_content_json(settings) -> None:
    """引用项随消息落 content_json.citations（问答历史页默认折叠展示用；聊天界面不展示）。"""
    settings.llm_provider = "auto"
    provider = FakeProvider(
        [
            _merged_json(
                intents=["performance"],
                resolved_query="本月胜率多少",
                calls=[{"tool_id": "builtin.performance_metrics", "args": {"period": "2026-11"}}],
            ),
            json.dumps(
                {
                    "answer_markdown": "本月胜率 55.00% [[1]]",
                    "claims": [],
                    "confidence": "high",
                    "followups": [],
                }
            ),
        ]
    )
    runtime = _runtime(settings, provider, _TwoCitationData(), "本月胜率多少")
    await build_graph(runtime).ainvoke({"question": "本月胜率多少"})
    stored = runtime.repo.messages[-1]["content_json"]
    citations = stored["citations"]
    assert [item["label"] for item in citations] == ["胜率", "最大回撤"]
    assert citations[0]["value"] == "55.00%"
    assert citations[0]["citation_id"] == "c1_1"
    assert citations[0]["number"] == 1


async def test_missing_citation_markers_retried_then_accepted(settings) -> None:
    """chat.answer.v5：模型正文里的引用数字必须紧跟 [[n]]；缺失按校验错误重试一次。

    模板合并进来的数字不在此列（test_llm_answer_without_numbers_keeps_template_numbers）。
    """
    settings.llm_provider = "auto"
    provider = FakeProvider(
        [
            _MERGED_PORTFOLIO,
            json.dumps(
                {
                    "answer_markdown": "本月总收益 1,234.56 元。",
                    "claims": [],
                    "confidence": "medium",
                    "followups": [],
                }
            ),
            json.dumps(
                {
                    "answer_markdown": "本月总收益 1,234.56 元[[1]]。",
                    "claims": [],
                    "confidence": "medium",
                    "followups": [],
                }
            ),
        ]
    )
    runtime = _runtime(settings, provider, _Data(), "本月赚了多少")
    final = await build_graph(runtime).ainvoke({"question": "本月赚了多少"})
    assert final["status"] == "ok"
    assert final["answer"]["answer_markdown"] == "本月总收益 1,234.56 元[[1]]。"
    # [[n]] 回填 used_citations（历史页按原位展示用）。
    assert final["answer"]["used_citations"] == ["c1_1"]
    assert [call["purpose"] for call in provider.calls] == [
        "understand_plan",
        "answer",
        "answer",
    ]
    assert final["validation_errors"] == []
