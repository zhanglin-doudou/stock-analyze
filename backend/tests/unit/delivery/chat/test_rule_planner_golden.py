"""RulePlanner 金标（2026-12-18 设计 §7.1 A1–A14 / §8.1）。

金标期望值由业务定义 + legacy `_tools_for()` 行为（2026-12-18 快照）人工推导，
**不由生产输出回填**；legacy 对拍（`_tools_for` == RulePlanner == 金标）已在
删除 legacy 前跑绿（34 passed，验收记录留证），此后本文件是 RulePlanner 的唯一
对拍基准。

已知差异（设计 §7.1 D-a/D-b）：
- D-a `data_quality` 期间：legacy 恒 `{}`，RulePlanner 带 `period`（裁定以 RulePlanner 为准）；
  golden 期望按 RulePlanner 口径。
- D-b `load_report` 期间：已在 `_merge_args` 修复（路由显式 `period` 不被理解期覆盖），
  golden 期望 `period=last_month`（与 legacy 一致）。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import pytest
from stock_contracts.chat.dto import PeriodSpec, ResolvedEntity, Understanding
from stock_contracts.chat.enums import Intent, ToolSource
from stock_contracts.chat.tools import ProviderHealth, ToolCall, ToolContext, ToolResult, ToolSpec
from stock_delivery.chat.tools import RulePlanner, ToolRegistry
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


class _Provider:
    source = ToolSource.BUILTIN

    def __init__(self, specs: Sequence[ToolSpec]) -> None:
        self._specs = tuple(specs)

    async def list_tools(self, ctx: ToolContext) -> Sequence[ToolSpec]:
        return self._specs

    async def invoke(self, call: ToolCall, ctx: ToolContext) -> ToolResult:  # pragma: no cover
        raise NotImplementedError

    async def health(self, ctx: ToolContext) -> ProviderHealth:
        return ProviderHealth(ok=True)


async def _catalog() -> Any:
    registry = ToolRegistry()
    provider = _Provider(BUILTIN_SPECS)
    for spec in BUILTIN_SPECS:
        registry.register(spec, provider)
    return await registry.snapshot(_ctx())


def _u(
    intents: tuple[Intent, ...],
    *,
    query: str = "",
    period: str | None = None,
    entities: tuple[ResolvedEntity, ...] = (),
    constraints: Mapping[str, Any] | None = None,
) -> Understanding:
    return Understanding(
        intents=intents,
        confidence=0.9,
        period=PeriodSpec(kind="month", value=period) if period else None,
        entities=entities,
        resolved_query=query,
        constraints=dict(constraints or {}),
    )


@dataclass(frozen=True)
class _Case:
    id: str
    understanding: Understanding
    #: 金标：(tool_id, args) 有序列表；空表示不产工具调用。
    expected: tuple[tuple[str, Mapping[str, Any]], ...]
    note: str = ""


_A1 = _Case(
    id="A1",
    understanding=_u((Intent.ASSETS, Intent.PORTFOLIO), period="2026-11"),
    expected=(
        ("builtin.assets_query", {"period": "2026-11"}),
        ("builtin.portfolio_snapshot", {}),
    ),
)
_A2 = _Case(
    id="A2",
    understanding=_u((Intent.PERFORMANCE,), query="胜率怎么样"),
    expected=(("builtin.performance_metrics", {}),),
)
_A3 = _Case(
    id="A3",
    understanding=_u((Intent.ROUNDS,), query="最亏的回合"),
    expected=(("builtin.rounds_query", {"sort": "pnl", "sort_dir": "asc"}),),
)
_A4 = _Case(
    id="A4",
    understanding=_u((Intent.ROUNDS,), query="最赚的回合"),
    expected=(("builtin.rounds_query", {"sort": "pnl", "sort_dir": "desc"}),),
)
_A5 = _Case(
    id="A5",
    understanding=_u(
        (Intent.ROUND_DETAIL,),
        query="这个回合详情",
        entities=(ResolvedEntity("它", "round", "rnd_1"),),
    ),
    expected=(("builtin.round_detail", {"round_id": "rnd_1"}),),
)
_A6 = _Case(
    id="A6",
    understanding=_u((Intent.ROUND_DETAIL,), query="回合详情"),
    expected=(("builtin.rounds_query", {}),),
)
_A7 = _Case(
    id="A7",
    understanding=_u((Intent.TRADES,), query="本月分红", constraints={"category": "dividend"}),
    expected=(("builtin.trades_query", {"category": "dividend"}),),
)
_A8 = _Case(
    id="A8",
    understanding=_u(
        (Intent.TRADES,),
        query="今年抄底次数",
        constraints={"category": "buy", "flags": ["addon_dip", "instant_bottom"]},
    ),
    expected=(
        (
            "builtin.trades_query",
            {"category": "buy", "flags": ["addon_dip", "instant_bottom"]},
        ),
    ),
)
_A9 = _Case(
    id="A9",
    understanding=_u((Intent.NAV,), query="今年净值", period="2026"),
    expected=(("builtin.nav_summary", {"period": "2026"}),),
)
_A10 = _Case(
    id="A10",
    understanding=_u(
        (Intent.METRIC_EXPLAIN,),
        query="最大回撤怎么算",
        entities=(ResolvedEntity("最大回撤", "metric", "max_drawdown"),),
    ),
    expected=(("builtin.metric_explain", {"metric_id": "max_drawdown"}),),
)
_A11 = _Case(
    id="A11",
    understanding=_u((Intent.METRIC_EXPLAIN,), query="胜率怎么算"),
    expected=(("builtin.metric_explain", {"metric_id": "win_rate"}),),
)
_A12_WITH_PERIOD = _Case(
    id="A12a",
    understanding=_u((Intent.DATA_QUALITY,), query="上个月数据可信吗", period="2026-11"),
    expected=(("builtin.data_quality", {"period": "2026-11"}),),
    note="D-a：以 RulePlanner 为准，data_quality 支持按期过滤",
)
_A12_NO_PERIOD = _Case(
    id="A12b",
    understanding=_u((Intent.DATA_QUALITY,), query="数据可信吗"),
    expected=(("builtin.data_quality", {}),),
)
_A13 = _Case(
    id="A13",
    understanding=_u((Intent.REPORT,), query="上个月月报和上月对比", period="2026-11"),
    expected=(("builtin.load_report", {"type": "monthly", "period": "last_month"}),),
    note="D-b：路由显式符号期不被理解期覆盖",
)
_A14_ATTRIBUTION = _Case(
    id="A14a",
    understanding=_u((Intent.ATTRIBUTION,), query="为什么亏"),
    expected=(),
)
_A14_SECTORS = _Case(
    id="A14b",
    understanding=_u((Intent.SECTORS,), query="持仓集中在哪些行业"),
    expected=(),
)
_A14_UNKNOWN = _Case(
    id="A14c",
    understanding=_u((Intent.UNKNOWN,), query="随便看看"),
    expected=(
        ("builtin.data_quality", {}),
        ("builtin.portfolio_snapshot", {}),
    ),
)

GOLDEN: tuple[_Case, ...] = (
    _A1,
    _A2,
    _A3,
    _A4,
    _A5,
    _A6,
    _A7,
    _A8,
    _A9,
    _A10,
    _A11,
    _A12_WITH_PERIOD,
    _A12_NO_PERIOD,
    _A13,
    _A14_ATTRIBUTION,
    _A14_SECTORS,
    _A14_UNKNOWN,
)


def _planned(case: _Case, catalog: Any) -> tuple[tuple[str, Mapping[str, Any]], ...]:
    plan = RulePlanner().plan(case.understanding, catalog)
    return tuple((call.tool_id, call.args) for call in plan.calls)


@pytest.mark.parametrize("case", GOLDEN, ids=lambda case: case.id)
async def test_rule_planner_matches_golden(case: _Case) -> None:
    """金标：RulePlanner 的 tool_id 顺序 + schema 内 args 逐条等于手写期望。"""
    catalog = await _catalog()
    assert _planned(case, catalog) == case.expected, case.note


async def test_rule_planner_zero_calls_is_clarify() -> None:
    """能力外（归因/板块下线）不产调用；规则链统一映射为 clarify 语义。"""
    catalog = await _catalog()
    plan = RulePlanner().plan(_A14_ATTRIBUTION.understanding, catalog)
    assert plan.action == "clarify"
    assert plan.calls == ()
