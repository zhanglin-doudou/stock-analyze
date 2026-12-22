from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Sequence
from typing import Any

import pytest
from stock_contracts.chat.catalog import TOOL_CONTRACTS
from stock_contracts.chat.dto import LlmResult, Understanding
from stock_contracts.chat.enums import DegradeReason, Intent, ToolSource
from stock_contracts.chat.tools import ProviderHealth, ToolContext
from stock_delivery.chat.provider import LlmError
from stock_delivery.chat.tools import ToolRegistry
from stock_delivery.chat.tools.planner import MAX_PLAN_CALLS, LlmPlanner, _parse_plan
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
    """只提供目录（list_tools/health），不真的 invoke——Planner 单测不执行工具。"""

    source = ToolSource.BUILTIN

    def __init__(self, specs: Sequence[Any]) -> None:
        self._specs = tuple(specs)

    async def list_tools(self, ctx: ToolContext) -> Sequence[Any]:
        return self._specs

    async def invoke(self, call: Any, ctx: ToolContext) -> Any:  # pragma: no cover
        raise NotImplementedError

    async def health(self, ctx: ToolContext) -> ProviderHealth:
        return ProviderHealth(ok=True)


async def _catalog() -> Any:
    registry = ToolRegistry()
    provider = _StubProvider(BUILTIN_SPECS)
    for spec in BUILTIN_SPECS:
        registry.register(spec, provider)
    return await registry.snapshot(_ctx())


def _understanding(intent: Intent = Intent.PORTFOLIO, query: str = "本月赚了多少") -> Understanding:
    return Understanding(
        intents=(intent,),
        confidence=0.9,
        period=None,
        entities=(),
        resolved_query=query,
    )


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


def test_builtin_specs_all_have_contracts() -> None:
    """P1 接线：14 个内置工具全部挂上数据契约，TOOL_CONTRACTS 不缺不漏。"""
    assert {spec.id for spec in BUILTIN_SPECS} == set(TOOL_CONTRACTS)
    assert all(spec.contract is not None for spec in BUILTIN_SPECS)
    assert MAX_PLAN_CALLS == 3


async def test_parse_plan_accepts_help_docs_search() -> None:
    """LLM 规划：docs_search 走同一 schema 校验（未知参数被拒）。"""
    cat = await _catalog()
    plan, err = _parse_plan(
        json.dumps(
            {"tool_calls": [{"tool_id": "builtin.docs_search", "args": {"query": "怎么导入账单"}}]}
        ),
        cat,
    )
    assert err is None
    assert plan is not None and plan.calls[0].tool_id == "builtin.docs_search"
    assert plan.calls[0].args == {"query": "怎么导入账单"}

    _plan, err = _parse_plan(
        json.dumps(
            {"tool_calls": [{"tool_id": "builtin.docs_search", "args": {"query": "q", "nope": 1}}]}
        ),
        cat,
    )
    assert err and "未知参数" in err


async def test_parse_plan_validation_cases() -> None:
    cat = await _catalog()
    # 合法
    plan, err = _parse_plan(
        json.dumps(
            {"tool_calls": [{"tool_id": "builtin.period_summary", "args": {"period": "2026-11"}}]}
        ),
        cat,
    )
    assert err is None
    assert plan is not None and plan.action == "call"
    assert plan.calls[0].tool_id == "builtin.period_summary"
    assert plan.calls[0].args == {"period": "2026-11"}

    # 未知工具
    _plan, err = _parse_plan(
        json.dumps({"tool_calls": [{"tool_id": "builtin.nope", "args": {}}]}), cat
    )
    assert err and "未知工具" in err

    # 缺少必需参数
    _plan, err = _parse_plan(
        json.dumps({"tool_calls": [{"tool_id": "builtin.round_detail", "args": {}}]}), cat
    )
    assert err and "缺少必需参数" in err

    # 枚举越界
    _plan, err = _parse_plan(
        json.dumps({"tool_calls": [{"tool_id": "builtin.trades_query", "args": {"side": "hold"}}]}),
        cat,
    )
    assert err and "不在允许范围" in err

    # 重复调用
    _plan, err = _parse_plan(
        json.dumps(
            {
                "tool_calls": [
                    {"tool_id": "builtin.portfolio_snapshot", "args": {}},
                    {"tool_id": "builtin.portfolio_snapshot", "args": {}},
                ]
            }
        ),
        cat,
    )
    assert err and "重复" in err

    # 超过上限
    four = [
        {"tool_id": "builtin.trades_query", "args": {}},
        {"tool_id": "builtin.rounds_query", "args": {}},
        {"tool_id": "builtin.portfolio_snapshot", "args": {}},
        {"tool_id": "builtin.nav_summary", "args": {}},
    ]
    _plan, err = _parse_plan(json.dumps({"tool_calls": four}), cat)
    assert err and "超过上限" in err

    # 澄清 / 回答 / 空调用
    plan, err = _parse_plan(json.dumps({"action": "clarify", "reason": "哪个回合？"}), cat)
    assert err is None and plan is not None and plan.action == "clarify"
    plan, err = _parse_plan(json.dumps({"action": "answer", "reason": "无需数据"}), cat)
    assert err is None and plan is not None and plan.action == "answer"
    plan, err = _parse_plan(json.dumps({"tool_calls": []}), cat)
    assert err is None and plan is not None and plan.action == "answer"

    # 空对象 / 缺 action 且缺 tool_calls → 修复（不能静默当 answer）
    _plan, err = _parse_plan(json.dumps({}), cat)
    assert err and "缺少 action" in err

    # 非 object JSON → 修复
    _plan, err = _parse_plan(json.dumps([1, 2, 3]), cat)
    assert err and "JSON object" in err


async def test_parse_plan_normalizes_single_day_period() -> None:
    """单日 period 规整为同日区间：既保留“只查当天”语义，也避免执行器 400。"""
    cat = await _catalog()
    plan, err = _parse_plan(
        json.dumps(
            {
                "tool_calls": [
                    {
                        "tool_id": "builtin.trades_query",
                        "args": {"period": "2026-12-22", "category": "new_stock"},
                    }
                ]
            }
        ),
        cat,
    )
    assert err is None and plan is not None
    assert plan.calls[0].args == {
        "period": "2026-12-22..2026-12-22",
        "category": "new_stock",
    }

    # 年 / 月 / 已是区间：原样保留
    for period in ("2026", "2026-12", "2026-12-01..2026-12-31"):
        plan, err = _parse_plan(
            json.dumps(
                {"tool_calls": [{"tool_id": "builtin.trades_query", "args": {"period": period}}]}
            ),
            cat,
        )
        assert err is None and plan is not None
        assert plan.calls[0].args["period"] == period

    # 非法日期文案：planner 直接给修复错误，不再透传给执行器变成 TOOL_ARGUMENT_INVALID
    _plan, err = _parse_plan(
        json.dumps(
            {"tool_calls": [{"tool_id": "builtin.trades_query", "args": {"period": "今天"}}]}
        ),
        cat,
    )
    assert err and "格式不符" in err


async def test_llm_planner_success_first_try() -> None:
    cat = await _catalog()
    events: list[tuple[str, dict[str, Any]]] = []
    fake = _FakeLlm(
        [
            json.dumps(
                {
                    "tool_calls": [
                        {"tool_id": "builtin.period_summary", "args": {"period": "2026-11"}}
                    ]
                }
            )
        ]
    )
    planner = LlmPlanner(fake, max_repair_attempts=2)
    plan = await planner.plan(
        _understanding(), cat, metric_catalog=(), on_event=lambda k, p: events.append((k, dict(p)))
    )
    assert plan.action == "call"
    assert [call.tool_id for call in plan.calls] == ["builtin.period_summary"]
    assert events == []  # 一次成功，无 repair/fallback
    assert len(fake.calls) == 1
    assert fake.calls[0]["prompt_version"] == "chat.plan.v3"
    assert fake.calls[0]["purpose"] == "planning"


async def test_llm_planner_repair_then_success() -> None:
    cat = await _catalog()
    events: list[tuple[str, dict[str, Any]]] = []
    fake = _FakeLlm(
        [
            json.dumps({"tool_calls": [{"tool_id": "builtin.nope", "args": {}}]}),  # 非法
            json.dumps(
                {"tool_calls": [{"tool_id": "builtin.portfolio_snapshot", "args": {}}]}
            ),  # 合法
        ]
    )
    planner = LlmPlanner(fake, max_repair_attempts=2)
    plan = await planner.plan(
        _understanding(), cat, on_event=lambda k, p: events.append((k, dict(p)))
    )
    assert plan.action == "call"
    assert [kind for kind, _ in events] == ["plan.repair"]
    assert events[0][1]["attempt"] == 1
    assert "nope" in events[0][1]["error"]
    assert len(fake.calls) == 2


async def test_llm_planner_fallback_after_repairs_exhausted() -> None:
    cat = await _catalog()
    events: list[tuple[str, dict[str, Any]]] = []
    invalid = json.dumps({"tool_calls": [{"tool_id": "builtin.nope", "args": {}}]})
    fake = _FakeLlm([invalid] * 5)
    planner = LlmPlanner(fake, max_repair_attempts=2)
    plan = await planner.plan(
        _understanding(), cat, on_event=lambda k, p: events.append((k, dict(p)))
    )
    assert len(fake.calls) == 3  # 首轮 + 2 次修复
    kinds = [kind for kind, _ in events]
    assert kinds.count("plan.repair") == 2
    assert kinds[-1] == "plan.fallback"
    assert events[-1][1]["to"] == "rules"
    # 回退 RulePlanner 仍产出 portfolio 的合法调用
    assert plan.action == "call"
    assert any(call.tool_id == "builtin.portfolio_snapshot" for call in plan.calls)


async def test_llm_planner_fallback_on_llm_error() -> None:
    cat = await _catalog()
    events: list[tuple[str, dict[str, Any]]] = []
    fake = _FakeLlm([], raise_after=0)  # 首次调用即抛 LlmError
    planner = LlmPlanner(fake, max_repair_attempts=2)
    plan = await planner.plan(
        _understanding(), cat, on_event=lambda k, p: events.append((k, dict(p)))
    )
    assert len(fake.calls) == 1
    assert [kind for kind, _ in events] == ["plan.fallback"]
    assert plan.action == "call"


async def test_llm_planner_clarify_short_circuits_without_repair() -> None:
    cat = await _catalog()
    events: list[tuple[str, dict[str, Any]]] = []
    fake = _FakeLlm([json.dumps({"action": "clarify", "reason": "请提供 round_id"})])
    planner = LlmPlanner(fake, max_repair_attempts=2)
    plan = await planner.plan(
        _understanding(Intent.ROUND_DETAIL, "这个回合怎么样"),
        cat,
        on_event=lambda k, p: events.append((k, dict(p))),
    )
    assert plan.action == "clarify"
    assert plan.calls == ()
    assert events == []
    assert len(fake.calls) == 1
