"""合并调用（chat.interpret.v2）解析/修复/挽救矩阵测试（2026-12-18 设计 §7.2 B1–B20）。"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import pytest
from stock_contracts.chat.dto import LlmResult
from stock_contracts.chat.enums import DegradeReason, Intent, ToolSource
from stock_contracts.chat.tools import ProviderHealth, ToolCall, ToolContext, ToolResult
from stock_contracts.clock import FrozenClock
from stock_delivery.chat.interpret import (
    LLM_MODE_DEGRADE_TEXT,
    Interpreter,
    build_system,
    parse_interpret,
    rule_chain,
)
from stock_delivery.chat.provider import FakeProvider, LlmError
from stock_delivery.chat.tools import ToolRegistry
from stock_delivery.chat.tools.planner import normalize_plan, parse_plan_json
from stock_delivery.chat.understanding import UnderstandingService
from stock_review.application.chat.provider import BUILTIN_SPECS

pytestmark = pytest.mark.no_db


def _ctx() -> ToolContext:
    return ToolContext(
        user_id=uuid.uuid4(),
        request_id="req_1",
        turn_id="trn_1",
        scopes=frozenset({"read"}),
        deadline=asyncio.get_event_loop().time() + 5,
    )


class _StubProvider:
    source = ToolSource.BUILTIN

    def __init__(self, specs: Sequence[Any]) -> None:
        self._specs = tuple(specs)

    async def list_tools(self, ctx: ToolContext) -> Sequence[Any]:
        return self._specs

    async def invoke(self, call: ToolCall, ctx: ToolContext) -> ToolResult:  # pragma: no cover
        raise NotImplementedError

    async def health(self, ctx: ToolContext) -> ProviderHealth:
        return ProviderHealth(ok=True)


async def _catalog() -> Any:
    registry = ToolRegistry()
    provider = _StubProvider(BUILTIN_SPECS)
    for spec in BUILTIN_SPECS:
        registry.register(spec, provider)
    return await registry.snapshot(_ctx())


def _service() -> UnderstandingService:
    return UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))


class _FakeLlm:
    """按预设顺序返回 LlmResult；可在第 N 次调用后抛 LlmError 模拟出站失败。"""

    def __init__(self, contents: Sequence[str], *, raise_after: int | None = None) -> None:
        self._contents = list(contents)
        self._raise_after = raise_after
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> LlmResult:
        self.calls.append(kwargs)
        if self._raise_after is not None and len(self.calls) > self._raise_after:
            raise LlmError(DegradeReason.LLM_TIMEOUT, "模拟出站失败")
        content = self._contents.pop(0) if self._contents else "{}"
        return LlmResult(
            content=content,
            provider="fake",
            model="fake",
            prompt_tokens=1,
            completion_tokens=1,
            total_tokens=2,
            latency_ms=0,
            raw_request={},
            raw_response={"content": content},
        )


def _merged(
    *,
    intents: Sequence[str] = ("trades",),
    confidence: float = 0.92,
    resolved_query: str = "2026-11 买入侧抄底统计",
    plan: Mapping[str, Any] | None = None,
    needs_clarification: bool = False,
    **extra: Any,
) -> str:
    body: dict[str, Any] = {
        "intents": list(intents),
        "confidence": confidence,
        "period": {"kind": "month", "value": "2026-11", "label": "上个月"},
        "entities": [],
        "constraints": {},
        "resolved_query": resolved_query,
        "needs_citations": True,
        "needs_clarification": needs_clarification,
        "clarification": None,
        "ambiguities": [],
    }
    body.update(extra)
    body["plan"] = (
        plan
        if plan is not None
        else {
            "action": "call",
            "tool_calls": [
                {
                    "tool_id": "builtin.trades_query",
                    "args": {"period": "2026-11"},
                    "reason": "统计流水",
                }
            ],
            "answer": None,
            "needs_clarification": False,
            "clarification": None,
            "reason": "需要流水汇总",
        }
    )
    return json.dumps(body, ensure_ascii=False)


async def _run(
    contents: Sequence[str],
    *,
    mode: str = "auto",
    max_repair: int = 1,
    raise_after: int | None = None,
    question: str = "2026-11 买入侧抄底统计",
) -> tuple[Any, list[tuple[str, dict[str, Any]]], _FakeLlm]:
    catalog = await _catalog()
    events: list[tuple[str, dict[str, Any]]] = []
    fake = _FakeLlm(contents, raise_after=raise_after)
    interpreter = Interpreter(fake, max_repair_attempts=max_repair)
    outcome = await interpreter.run(
        messages=[{"role": "user", "content": question}],
        catalog=catalog,
        question=question,
        focus={},
        understanding_service=_service(),
        mode=mode,  # type: ignore[arg-type]
        max_tokens=3072,
        on_event=lambda kind, payload: events.append((kind, dict(payload))),
    )
    return outcome, events, fake


async def test_b1_merged_output_parses_understanding_and_plan() -> None:
    """B1：合并 JSON → Understanding + ToolPlan 逐字段等于金标。"""
    outcome, events, fake = await _run([_merged()])
    assert outcome.planner == "llm"
    assert outcome.fallback is False
    assert outcome.llm_succeeded is True
    understanding = outcome.understanding
    assert understanding.intents == (Intent.TRADES,)
    assert understanding.period is not None and understanding.period.value == "2026-11"
    assert understanding.resolved_query == "2026-11 买入侧抄底统计"
    assert understanding.needs_citations is True
    plan = outcome.plan
    assert plan.action == "call"
    assert [(call.tool_id, dict(call.args)) for call in plan.calls] == [
        ("builtin.trades_query", {"period": "2026-11"})
    ]
    assert events == []
    assert fake.calls[0]["purpose"] == "understand_plan"
    assert fake.calls[0]["prompt_version"] == "chat.interpret.v2"


async def test_b2_plan_answer_without_tools() -> None:
    """B2：plan.action=answer → 无工具调用，answer 文本直达。"""
    outcome, _, _ = await _run(
        [_merged(plan={"action": "answer", "answer": "这个我可以直接回答。", "reason": "闲聊"})]
    )
    assert outcome.plan.action == "answer"
    assert outcome.plan.calls == ()
    assert outcome.plan.answer == "这个我可以直接回答。"


async def test_b3_plan_clarify_carries_clarification() -> None:
    """B3：plan.action=clarify（缺 round_id）→ 澄清文案进入 plan.clarification。"""
    outcome, _, _ = await _run(
        [
            _merged(
                intents=("round_detail",),
                plan={
                    "action": "clarify",
                    "clarification": "请补充哪个回合（round_id）",
                    "reason": "缺 round_id",
                },
            )
        ]
    )
    assert outcome.plan.action == "clarify"
    assert outcome.plan.clarification == "请补充哪个回合（round_id）"


async def test_b4_top_level_clarify_preserved_with_tool_calls() -> None:
    """B4：顶部 needs_clarification=true 时理解段照常保留（澄清路由由 runtime 判定）。"""
    outcome, _, _ = await _run([_merged(needs_clarification=True)])
    assert outcome.understanding.needs_clarification is True


async def test_b5_bad_plan_repairs_then_rule_fallback() -> None:
    """B5：规划段坏（超上限/重复）→ 修复 1 次 → RulePlanner 兜底（理解段照用）。"""
    bad = _merged(
        plan={
            "action": "call",
            "tool_calls": [
                {"tool_id": "builtin.trades_query", "args": {}},
                {"tool_id": "builtin.trades_query", "args": {}},
            ],
        }
    )
    outcome, events, fake = await _run([bad, bad])
    assert len(fake.calls) == 2  # 首轮 + 1 次修复
    assert outcome.planner == "rules"
    assert outcome.fallback is True
    assert outcome.understanding_fallback is False  # 理解段照用
    assert outcome.understanding.intents == (Intent.TRADES,)
    assert outcome.plan.action == "call"
    kinds = [kind for kind, _ in events]
    assert kinds.count("plan.repair") == 1
    assert kinds[-1] == "plan.fallback"
    assert events[-1][1]["to"] == "rules"


async def test_b6_short_tool_name_resolves() -> None:
    """B6：短名 load_report 解析到 builtin.load_report（修 C6）。"""
    outcome, _, _ = await _run(
        [
            _merged(
                intents=("report",),
                plan={
                    "action": "call",
                    "tool_calls": [
                        {
                            "tool_id": "load_report",
                            "args": {"type": "monthly", "period": "last_month"},
                        }
                    ],
                },
            )
        ]
    )
    assert [call.tool_id for call in outcome.plan.calls] == ["builtin.load_report"]


async def test_b7_disabled_tool_rejected_then_fallback() -> None:
    """B7：下线工具不在目录 → 视为未知工具 → 修复 → 兜底。"""
    bad = _merged(plan={"action": "call", "tool_calls": [{"tool_id": "builtin.sector_exposure"}]})
    outcome, events, _ = await _run([bad, bad])
    assert outcome.planner == "rules"
    assert any(kind == "plan.fallback" for kind, _ in events)


async def test_b8_bad_args_error_message_fed_back() -> None:
    """B8：参数枚举越界 → 修复提示含具体错误。"""
    bad = _merged(
        plan={
            "action": "call",
            "tool_calls": [{"tool_id": "builtin.trades_query", "args": {"side": "hold"}}],
        }
    )
    _, events, _ = await _run([bad, bad])
    repair = next(payload for kind, payload in events if kind == "plan.repair")
    assert "不在允许范围" in str(repair["error"])


async def test_b9_low_quality_understanding_discards_plan() -> None:
    """B9：理解段低质量 → 整体规则兜底，模型 plan 不采用。"""
    outcome, _events, _ = await _run([_merged(confidence=0.0, resolved_query="")])
    assert outcome.planner == "rules"
    assert outcome.understanding_fallback is True
    assert outcome.understanding.raw.get("fallback") is True
    # 兜底后的 plan 是 RulePlanner 产出（trades 意图规则链）
    assert outcome.plan.reason == "rule_fallback"


async def test_b10_bad_json_repairs_then_rule_chain() -> None:
    """B10：整体非法 JSON → 修复 1 次 → 整体规则兜底。"""
    outcome, events, fake = await _run(["not json at all", "still not json"])
    assert len(fake.calls) == 2
    assert outcome.planner == "rules"
    assert outcome.understanding_fallback is True
    assert any(kind == "plan.fallback" for kind, _ in events)


async def test_b11_llm_error_rule_chain_with_degrade_reason() -> None:
    """B11：LLM 出站失败 → 规则链（auto），degrade_reason 透出。"""
    outcome, events, fake = await _run([], raise_after=0)
    assert len(fake.calls) == 1
    assert outcome.planner == "rules"
    assert outcome.llm_succeeded is False
    assert outcome.degrade_reason is DegradeReason.LLM_TIMEOUT
    assert any(kind == "plan.fallback" for kind, _ in events)


async def test_b13_rules_mode_forces_rule_planner() -> None:
    """B13：mode=rules → 理解用模型、规划强制 RulePlanner。"""
    outcome, _, _ = await _run([_merged()], mode="rules")
    assert outcome.planner == "rules"
    assert outcome.understanding_fallback is False
    assert outcome.plan.reason == "rule_fallback"


async def test_b14_llm_mode_plan_failure_degrades_without_rules() -> None:
    """B14（AC-5）：mode=llm + 修复后仍坏 → 降级文案直答，不回落 RulePlanner。"""
    bad = _merged(plan={"action": "call", "tool_calls": [{"tool_id": "builtin.nope"}]})
    outcome, _, _ = await _run([bad, bad], mode="llm")
    assert outcome.planner == "llm"
    assert outcome.fallback is True
    assert outcome.plan.action == "answer"
    assert outcome.plan.answer == LLM_MODE_DEGRADE_TEXT
    assert outcome.degrade_reason is DegradeReason.LLM_BAD_RESPONSE


async def test_llm_mode_llm_error_degrades() -> None:
    """AC-5：mode=llm + LLM 出站失败 → 降级文案，不回落规则。"""
    outcome, _, _ = await _run([], mode="llm", raise_after=0)
    assert outcome.planner == "llm"
    assert outcome.plan.answer == LLM_MODE_DEGRADE_TEXT
    assert outcome.degrade_reason is DegradeReason.LLM_TIMEOUT


async def test_llm_succeeded_flag_tracks_calls() -> None:
    """修复后成功也算 llm_succeeded=True（至少一次调用成功）。"""
    bad = _merged(plan={"action": "call", "tool_calls": [{"tool_id": "builtin.nope"}]})
    outcome, _, fake = await _run([bad, _merged()], max_repair=1)
    assert len(fake.calls) == 2
    assert outcome.llm_succeeded is True
    assert outcome.planner == "llm"


# ── 规划段校验/归一化（原 test_llm_planner 的 _parse_plan 用例迁移）──────


async def test_plan_normalization_validation_cases() -> None:
    cat = await _catalog()
    plan_in, calls_provided, err = parse_plan_json(
        json.dumps(
            {"tool_calls": [{"tool_id": "builtin.period_summary", "args": {"period": "2026-11"}}]}
        )
    )
    assert err is None and plan_in is not None
    plan, err = normalize_plan(plan_in, cat, calls_provided=calls_provided)
    assert err is None and plan is not None
    assert plan.action == "call"
    assert plan.calls[0].tool_id == "builtin.period_summary"

    plan_in, calls_provided, _ = parse_plan_json(
        json.dumps({"tool_calls": [{"tool_id": "builtin.round_detail", "args": {}}]})
    )
    assert plan_in is not None
    _plan, err = normalize_plan(plan_in, cat, calls_provided=calls_provided)
    assert err and "缺少必需参数" in err

    plan_in, calls_provided, _ = parse_plan_json(json.dumps({"tool_calls": []}))
    assert plan_in is not None
    plan, err = normalize_plan(plan_in, cat, calls_provided=calls_provided)
    assert err is None and plan is not None and plan.action == "answer"

    plan_in, calls_provided, err = parse_plan_json(
        json.dumps({"action": "clarify", "reason": "哪个回合？"})
    )
    assert err is None and plan_in is not None
    plan, err = normalize_plan(plan_in, cat, calls_provided=calls_provided)
    assert err is None and plan is not None
    assert plan.action == "clarify" and plan.clarification == "哪个回合？"

    _plan_in, _calls, err = parse_plan_json(json.dumps({}))
    # 空对象缺 action 且缺 tool_calls：parse 成功但 normalize 报错（不静默当 answer）
    assert err is None
    plan_in, calls_provided, _ = parse_plan_json(json.dumps({}))
    assert plan_in is not None
    _plan, err = normalize_plan(plan_in, cat, calls_provided=calls_provided)
    assert err and "缺少 action" in err

    _plan_in, _calls, err = parse_plan_json(json.dumps([1, 2, 3]))
    assert err and "JSON object" in err


async def test_parse_interpret_separates_plan_error() -> None:
    """规划段坏但理解段可用（挽救矩阵的关键路径）。"""
    cat = await _catalog()
    understanding, plan, err = parse_interpret(
        _merged(plan={"action": "call", "tool_calls": [{"tool_id": "builtin.nope"}]}),
        catalog=cat,
        question="q",
        focus={},
        understanding_service=_service(),
    )
    assert understanding is not None
    assert understanding.intents == (Intent.TRADES,)
    assert plan is None
    assert err and "未知工具" in err

    understanding, plan, err = parse_interpret(
        _merged(),
        catalog=cat,
        question="q",
        focus={},
        understanding_service=_service(),
    )
    assert understanding is not None and plan is not None and err is None

    understanding, plan, err = parse_interpret(
        '{"intents": [], "confidence": 0.9, "resolved_query": "x"}',
        catalog=cat,
        question="q",
        focus={},
        understanding_service=_service(),
    )
    assert understanding is not None and plan is None and err == "缺少 plan 段"

    understanding, _plan, err = parse_interpret(
        "totally broken",
        catalog=cat,
        question="q",
        focus={},
        understanding_service=_service(),
    )
    assert understanding is None and err


async def test_rule_chain_marks_fallback() -> None:
    cat = await _catalog()
    outcome = rule_chain(_service(), cat, "本月赚了多少", {}, reason="llm_disabled")
    assert outcome.planner == "rules"
    assert outcome.understanding_fallback is True
    assert outcome.fallback_reason == "llm_disabled"
    assert outcome.plan.action in {"call", "clarify"}


async def test_build_system_contains_catalog_rules_and_schema() -> None:
    """提示词金标：枚举/报告优先/输出 schema 在；下线工具不在。"""
    text = build_system(await _catalog())
    assert "addon_dip" in text and "flag_hit_counts" in text
    assert "builtin.load_report" in text and "last_month" in text
    assert "plan.action=call" in text
    # 2026-12-18 排障：参数行必须带格式说明（description + pattern），否则模型会写
    # "last_month" 这类非法 period（trace trn_01MA4RXA…）。
    assert "期间 YYYY 或 YYYY-MM" in text
    assert "格式:^[0-9]{4}(-[0-9]{2})?$" in text
    assert "value 只能是 YYYY 或 YYYY-MM" in text
    assert "builtin.sector_exposure" not in text
    assert "builtin.attribution_summary" not in text


# ── 2026-12-18 排障：period 格式与规划段参数防御归一化（trace trn_01MA4RXA…）──


async def test_b21_symbolic_period_in_args_is_canonicalized() -> None:
    """模型把「上个月」写成 args.period=last_month → 用归一化理解期覆盖为 YYYY-MM。"""
    outcome, _, _ = await _run(
        [
            _merged(
                plan={
                    "action": "call",
                    "tool_calls": [
                        {
                            "tool_id": "builtin.period_summary",
                            "args": {"period": "last_month"},
                            "reason": "取上个月资产摘要",
                        }
                    ],
                }
            )
        ]
    )
    assert [(call.tool_id, dict(call.args)) for call in outcome.plan.calls] == [
        ("builtin.period_summary", {"period": "2026-11"})
    ]


async def test_b22_report_symbolic_period_preserved() -> None:
    """load_report 的 period 无 pattern（契约允许 last_month/prev_year）→ 不改写。"""
    outcome, _, _ = await _run(
        [
            _merged(
                intents=("report",),
                plan={
                    "action": "call",
                    "tool_calls": [
                        {
                            "tool_id": "builtin.load_report",
                            "args": {"type": "monthly", "period": "last_month"},
                        }
                    ],
                },
            )
        ]
    )
    assert dict(outcome.plan.calls[0].args) == {"type": "monthly", "period": "last_month"}


async def test_b23_unfixable_period_is_plan_error_then_rule_fallback() -> None:
    """args.period 非法且理解段无可用期 → 规划段坏（修复→兜底），不漏到执行器。"""
    bad = _merged(
        resolved_query="盈利状况如何",
        period={"kind": "none", "value": None, "label": None},
        plan={
            "action": "call",
            "tool_calls": [{"tool_id": "builtin.period_summary", "args": {"period": "last_month"}}],
        },
    )
    outcome, events, fake = await _run([bad, bad], question="盈利状况如何")
    assert len(fake.calls) == 2  # 首轮 + 1 次修复
    assert outcome.planner == "rules"
    assert any(kind == "plan.fallback" for kind, _ in events)
    repair = next(payload for kind, payload in events if kind == "plan.repair")
    assert "格式不符" in str(repair["error"])


async def test_b24_missing_round_id_filled_from_entity() -> None:
    """模型漏填 round_id 时用已解析实体补齐（不覆盖已有值）。"""
    outcome, _, _ = await _run(
        [
            _merged(
                intents=("round_detail",),
                entities=[
                    {"mention": "它", "type": "round", "resolved_id": "rnd_1", "source": "focus"}
                ],
                plan={
                    "action": "call",
                    "tool_calls": [{"tool_id": "builtin.round_detail", "args": {}}],
                },
            )
        ]
    )
    assert dict(outcome.plan.calls[0].args) == {"round_id": "rnd_1"}
