"""Planner：规则兜底（RulePlanner）+ LLM 规划（LlmPlanner）。

设计 2026-11-25 LLM Planner §5/§6：默认由 LLM Planner 选工具；LLM 不可用/失败时回退
RulePlanner。两者产出统一的 ToolPlan，交给 ToolExecutor 执行。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

import json_repair
from pydantic import BaseModel, Field, ValidationError
from stock_contracts.chat.catalog import (
    MetricCatalogEntry,
    get_tool_contract,
    render_metric_catalog,
)
from stock_contracts.chat.dto import LlmResult, Understanding
from stock_contracts.chat.enums import Intent
from stock_contracts.chat.tools import ToolCall

from ..prompts import question_mentions_metric
from ..provider import LlmError
from .registry import RegisteredTool, ToolCatalog

#: 单轮最多工具调用数，且同一 tool_id 不重复（设计 §5.2）。
MAX_PLAN_CALLS = 3


@dataclass(frozen=True, slots=True)
class ToolPlan:
    action: Literal["call", "answer", "clarify"]
    calls: tuple[ToolCall, ...] = ()
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class CapabilityRoute:
    capability: str
    args: Mapping[str, Any] = field(default_factory=dict)
    fallback_capability: str | None = None
    fallback_args: Mapping[str, Any] = field(default_factory=dict)


# 路由表是运行内存常量，不落库；生产默认由 LLM Planner 生成 ToolPlan，
# 本表只在 LLM 不可用/离线/测试时兜底。
INTENT_ROUTES: dict[Intent, tuple[CapabilityRoute, ...]] = {
    Intent.PORTFOLIO: (
        CapabilityRoute("assets.read"),
        CapabilityRoute("portfolio.read"),
    ),
    Intent.PERFORMANCE: (CapabilityRoute("metrics.read"),),
    # 2026-12-15：attribution.read / sectors.read 工具临时下线，不再有规则路由。
    Intent.ROUNDS: (CapabilityRoute("rounds.read"),),
    Intent.ROUND_DETAIL: (
        CapabilityRoute(
            "rounds.detail",
            fallback_capability="rounds.read",
        ),
    ),
    Intent.TRADES: (CapabilityRoute("trades.read"),),
    Intent.ASSETS: (
        CapabilityRoute("assets.read"),
        CapabilityRoute("portfolio.read"),
    ),
    Intent.NAV: (CapabilityRoute("nav.read"),),
    Intent.DATA_QUALITY: (CapabilityRoute("data.quality.read"),),
    Intent.METRIC_EXPLAIN: (CapabilityRoute("metrics.explain", {"metric_id": "win_rate"}),),
    Intent.REPORT: (CapabilityRoute("reports.read", {"type": "monthly", "period": "last_month"}),),
    # 2026-12-22：帮助中心文档检索（只读、公共数据）。
    Intent.HELP_DOCS: (CapabilityRoute("docs.read"),),
    Intent.UNKNOWN: (
        CapabilityRoute("data.quality.read"),
        CapabilityRoute("portfolio.read"),
    ),
}


class RulePlanner:
    """确定性兜底：意图 → 能力 → catalog；不调用 LLM。"""

    def plan(self, understanding: Understanding, catalog: ToolCatalog) -> ToolPlan:
        base = _base_args(understanding)
        calls: list[ToolCall] = []
        seen: set[str] = set()
        for intent in understanding.intents[:2]:
            for route in INTENT_ROUTES.get(intent, ()):
                tool = _pick(catalog, route.capability)
                route_args = route.args
                if tool is None and route.fallback_capability:
                    tool = _pick(catalog, route.fallback_capability)
                    route_args = route.fallback_args
                if tool is None:
                    continue
                if tool.spec.id in seen:
                    continue
                args = _merge_args(tool, route_args, base, understanding)
                required = tool.spec.input_schema.get("required") or []
                if (
                    isinstance(required, list)
                    and any(key not in args for key in required)
                    and route.fallback_capability
                ):
                    fallback = _pick(catalog, route.fallback_capability)
                    if fallback is not None and fallback.spec.id not in seen:
                        tool = fallback
                        route_args = route.fallback_args
                        args = _merge_args(tool, route_args, base, understanding)
                calls.append(
                    ToolCall(
                        call_id=f"call_{len(calls) + 1}",
                        tool_id=tool.spec.id,
                        args=args,
                        step=1,
                        reason=f"intent={intent.value} capability={route.capability}",
                    )
                )
                seen.add(tool.spec.id)
                if len(calls) >= 3:
                    break
            if len(calls) >= 3:
                break
        if not calls:
            return ToolPlan(
                action="clarify",
                reason="当前工具目录没有匹配的能力",
            )
        return ToolPlan(action="call", calls=tuple(calls), reason="rule_fallback")


def _pick(catalog: ToolCatalog, capability: str) -> RegisteredTool | None:
    matches = catalog.find_by_capability(capability)
    if not matches:
        return None
    # 内置优先；同源按注册顺序。
    return sorted(matches, key=lambda item: 0 if item.spec.source.value == "builtin" else 1)[0]


def _base_args(understanding: Understanding) -> dict[str, Any]:
    args: dict[str, Any] = {}
    if understanding.period and understanding.period.value:
        args["period"] = understanding.period.value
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
    if round_id:
        args["round_id"] = round_id
    if metric:
        args["metric_id"] = metric
    for key in (
        "sort",
        "sort_dir",
        "taxonomy",
        "metric_id",
        "flag",
        "flags",
        "side",
        "category",
    ):
        value = understanding.constraints.get(key)
        if value not in (None, ""):
            args[key] = value
    # 旧行为兼容：最赚/最亏从 resolved_query 提取；新路径优先 constraints。
    if "sort" not in args:
        if any(word in understanding.resolved_query for word in ("亏损最多", "亏得最多", "最亏")):
            args.update({"sort": "pnl", "sort_dir": "asc"})
        elif any(word in understanding.resolved_query for word in ("盈利最多", "赚得最多", "最赚")):
            args.update({"sort": "pnl", "sort_dir": "desc"})
    return args


def _merge_args(
    tool: RegisteredTool,
    route_args: Mapping[str, Any],
    base: Mapping[str, Any],
    understanding: Understanding,
) -> dict[str, Any]:
    merged = {**route_args}
    if tool.spec.capabilities and "rounds.detail" in tool.spec.capabilities:
        round_id = next(
            (item.resolved_id for item in understanding.entities if item.type == "round"), None
        )
        if round_id:
            merged["round_id"] = round_id
    merged.update(base)
    if tool.spec.id.endswith("metric_explain"):
        merged["metric_id"] = base.get("metric_id") or route_args.get("metric_id") or "win_rate"
    if tool.spec.id.endswith("sector_exposure"):
        merged["taxonomy"] = base.get("taxonomy") or "industry"
    if tool.spec.id.endswith("docs_search"):
        # 设计 §5.3：query 取指代消解后的原问题；退化时给可检索的兜底词。
        query = str(understanding.resolved_query or "").strip()
        merged["query"] = (query or "帮助文档")[:200]
    return _coerce_args(tool, _filter_args(tool, merged))


def _filter_args(tool: RegisteredTool, args: Mapping[str, Any]) -> dict[str, Any]:
    properties = tool.spec.input_schema.get("properties")
    if not isinstance(properties, Mapping):
        return dict(args)
    allowed = set(properties)
    return {key: value for key, value in args.items() if key in allowed}


#: 工具层期间 token 的自定义区间分隔符（`parse_period_token` 同源）。
_PERIOD_RANGE_SEP = ".."
_DAY_PERIOD_RE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")


def _normalize_period(value: str) -> str:
    """把单日期间规整成同日区间：`2026-12-22` → `2026-12-22..2026-12-22`。

    工具层 `parse_period_token` 只认 `YYYY` / `YYYY-H1/H2` / `YYYY-MM` /
    `YYYY-MM-DD..YYYY-MM-DD`；LLM 规划常按用户原话（今天/某天）产出单日
    `YYYY-MM-DD`，直接透传会被 input_schema 的 pattern 拒绝（TOOL_ARGUMENT_INVALID）。
    这里保留“只查这一天”的语义，不退化成整月（放大范围会多查数据、污染结论）。
    其它形态（年/半年/月/区间/非日期文案）原样返回，交给 schema 校验与修复轮。
    """
    text = value.strip()
    if _PERIOD_RANGE_SEP in text:
        return text
    match = _DAY_PERIOD_RE.match(text)
    if match is None:
        return text
    year, month, day = (int(part) for part in match.groups())
    try:
        day_text = f"{year:04d}-{month:02d}-{day:02d}"
        date.fromisoformat(day_text)  # 仅在合法日期时才改写
    except ValueError:
        return text
    return f"{day_text}{_PERIOD_RANGE_SEP}{day_text}"


def _coerce_args(tool: RegisteredTool, args: Mapping[str, Any]) -> dict[str, Any]:
    """落库前做确定性参数修正（只处理可无损归一化的已知参数）。"""
    coerced = dict(args)
    properties = tool.spec.input_schema.get("properties")
    props = properties if isinstance(properties, Mapping) else {}
    period = coerced.get("period")
    if "period" in props and isinstance(period, str):
        coerced["period"] = _normalize_period(period)
    return coerced


# ── LLM Planner（chat.plan.v4）────────────────────────────────────


class _CallIn(BaseModel):
    tool_id: str
    args: dict[str, Any] = Field(default_factory=dict)


class _PlanIn(BaseModel):
    tool_calls: list[_CallIn] = Field(default_factory=list)
    action: str | None = None
    reason: str | None = None
    needs_clarification: bool = False
    clarification: str | None = None


def _schema_enum(prop: Mapping[str, Any] | None) -> tuple[str, ...]:
    """从 input_schema 属性提取枚举（直接 enum 或 array.items.enum）。"""
    if not isinstance(prop, Mapping):
        return ()
    raw = prop.get("enum")
    if isinstance(raw, list):
        return tuple(str(item) for item in raw)
    items = prop.get("items")
    if isinstance(items, Mapping) and isinstance(items.get("enum"), list):
        return tuple(str(item) for item in items["enum"])
    return ()


def _render_param_line(param: Any, schema_prop: Mapping[str, Any] | None = None) -> str:
    bits = [f"{param.name}({param.type})"]
    enum = tuple(param.enum) or _schema_enum(schema_prop)
    if enum:
        bits.append("枚举:" + "/".join(enum))
        labels = getattr(param, "enum_labels", None) or {}
        if labels:
            bits.append("含义:" + "，".join(f"{key}={value}" for key, value in labels.items()))
    if param.default is not None:
        bits.append(f"默认:{param.default}")
    if param.required:
        bits.append("必填")
    return " ".join(bits)


def render_plan_system(catalog: ToolCatalog) -> str:
    """把工具目录渲染成规划系统提示词（每个工具：能力/能回答/参数/关键字段）。"""
    lines = [
        "你是个人交易复盘助手的“工具规划器”。根据用户问题和下面的工具目录，决定调用哪些只读工具，只输出 JSON。",
        "工具目录（全部只读；最多选 3 个，同一工具不重复）：",
    ]
    for tool in catalog.tools:
        spec = tool.spec
        contract = spec.contract or get_tool_contract(spec.id)
        cap = ",".join(spec.capabilities) if spec.capabilities else "-"
        lines.append(f"- {spec.id}【{spec.title}】能力={cap}")
        if contract is not None:
            lines.append(f"  能回答：{contract.answers}")
            if contract.excludes:
                lines.append(f"  不回答：{contract.excludes}")
            if contract.params:
                properties = spec.input_schema.get("properties")
                props = properties if isinstance(properties, Mapping) else {}
                lines.append(
                    "  参数："
                    + "；".join(_render_param_line(p, props.get(p.name)) for p in contract.params)
                )
            if contract.key_fields:
                lines.append("  关键字段：" + ",".join(contract.key_fields))
        elif spec.when_to_use:
            lines.append(f"  用途：{spec.when_to_use}")
    lines.extend(
        [
            "",
            "硬约束：",
            "1. 只能选目录里的工具，tool_id 必须与上面完全一致。",
            "2. 参数必须符合每个工具的参数定义（枚举取值、类型）；非必填参数可省略。",
            "3. 不编造证券代码、回合 ID、指标名；security/round_id 只能用用户给的或上下文焦点里的。",
            "4. 不需要数据时不要调用工具。",
            "5. 问题不明确（如问“这个回合”但没有 round_id/唯一焦点）时输出澄清。",
            "6. 用户问月报/年报/复盘报告，或要求“和上期/上月对比”时，必须优先调用 builtin.load_report"
            "（月报 period=last_month，年报 period=prev_year，也可用具体 YYYY-MM/YYYY），"
            "再调用其他工具；报告结论要带上与上期报告的对比。",
            "输出必须是单个 JSON 对象，严格遵守以下 JSON Schema（additionalProperties=false，二选一）：",
            "{",
            '  "oneOf": [',
            '    {"type": "object", "additionalProperties": false, "required": ["tool_calls"],',
            '     "properties": {',
            '       "tool_calls": {"type": "array", "maxItems": 3, "items": {',
            '         "type": "object", "additionalProperties": false,',
            '         "required": ["tool_id", "args"],',
            '         "properties": {',
            '           "tool_id": {"type": "string", "description": "必须与工具目录完全一致"},',
            '           "args": {"type": "object", "description": "按该工具参数定义填写"}',
            "         }}},",
            '       "needs_clarification": {"type": "boolean"},',
            '       "clarification": {"type": ["string", "null"]}',
            "     }},",
            '    {"type": "object", "additionalProperties": false, "required": ["action", "reason"],',
            '     "properties": {',
            '       "action": {"type": "string", "enum": ["answer", "clarify"]},',
            '       "reason": {"type": "string", "description": "不调用工具或需要澄清的原因"}',
            "     }}",
            "  ]",
            "}",
            '输出示例（调用工具）：{"tool_calls":[{"tool_id":"builtin.performance_metrics",'
            '"args":{"period":"2026-12"}}],"needs_clarification":false,"clarification":null}',
            '输出示例（不调用）：{"action":"answer","reason":"这是口径解释题，不需要取数"}',
        ]
    )
    return "\n".join(lines)


def render_plan_user(
    understanding: Understanding, metric_catalog: Sequence[MetricCatalogEntry]
) -> str:
    parts = [f"用户问题：{understanding.resolved_query or understanding.raw}"]
    intents = ",".join(intent.value for intent in understanding.intents)
    parts.append(f"意图：{intents}")
    if understanding.capability_hints:
        parts.append(
            "能力提示：" + ",".join(understanding.capability_hints) + "（优先从这些能力选工具）"
        )
    if understanding.period and understanding.period.value:
        parts.append(f"期间：{understanding.period.value}（{understanding.period.label or ''}）")
    if understanding.constraints:
        parts.append(
            "约束：" + json.dumps(understanding.constraints, ensure_ascii=False, sort_keys=True)
        )
    if understanding.entities:
        ent = ";".join(
            f"{e.mention}={e.type}:{e.resolved_id}" for e in understanding.entities if e.resolved_id
        )
        if ent:
            parts.append(f"已解析实体：{ent}")
    if metric_catalog and question_mentions_metric(understanding.resolved_query or ""):
        block = render_metric_catalog(metric_catalog)
        if block:
            parts.append(block)
    return "\n".join(parts)


def _validate_args(schema: Mapping[str, Any], args: Mapping[str, Any]) -> str | None:
    """轻量 input_schema 校验：required / 已知参数 / 类型 / 枚举。

    完整 Draft 2020-12 校验在下游 ToolExecutor；这里给 Planner 修复提供明确错误。
    """
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return None
    required = schema.get("required") or []
    if isinstance(required, list):
        for key in required:
            if key not in args:
                return f"缺少必需参数 {key}"
    for key, value in args.items():
        prop = properties.get(key)
        if not isinstance(prop, Mapping):
            return f"未知参数 {key}"
        ptype = prop.get("type")
        if ptype == "integer" and not isinstance(value, int):
            return f"参数 {key} 应为 integer"
        if ptype == "integer" and isinstance(value, int):
            minimum = prop.get("minimum")
            maximum = prop.get("maximum")
            if isinstance(minimum, int) and value < minimum:
                return f"参数 {key} 不能小于 {minimum}"
            if isinstance(maximum, int) and value > maximum:
                return f"参数 {key} 不能大于 {maximum}"
        if ptype == "string" and not isinstance(value, str):
            return f"参数 {key} 应为 string"
        if ptype == "string" and isinstance(value, str):
            pattern = prop.get("pattern")
            if isinstance(pattern, str):
                try:
                    matched = re.search(pattern, value) is not None
                except re.error:
                    matched = True
                if not matched:
                    return f"参数 {key} 格式不符 {pattern}"
        if ptype == "number" and not isinstance(value, (int, float)):
            return f"参数 {key} 应为 number"
        if ptype == "array":
            if not isinstance(value, list):
                return f"参数 {key} 应为 array"
            items = prop.get("items")
            item_enum = _schema_enum(items if isinstance(items, Mapping) else None)
            if item_enum:
                bad = [item for item in value if item not in item_enum]
                if bad:
                    return f"参数 {key} 取值 {bad!r} 不在允许范围 {list(item_enum)}"
            continue
        enum = prop.get("enum")
        if isinstance(enum, list) and value not in enum:
            return f"参数 {key} 取值 {value!r} 不在允许范围 {enum}"
    return None


def _normalize_plan(
    raw: _PlanIn, catalog: ToolCatalog, *, calls_provided: bool
) -> tuple[ToolPlan | None, str | None]:
    """把 LLM 输出规范化为 ToolPlan；返回 (plan, error)，error 非空表示需修复。"""
    action = (raw.action or "").lower()
    if action == "answer":
        return ToolPlan(action="answer", reason=raw.reason or "无需调用工具"), None
    if action == "clarify" or raw.needs_clarification:
        return ToolPlan(
            action="clarify",
            reason=raw.clarification or raw.reason or "需要澄清",
        ), None
    calls_in = raw.tool_calls or []
    if not calls_in:
        if calls_provided:
            # prompt 允许显式空数组表示不调用
            return ToolPlan(action="answer", reason=raw.reason or "无需调用工具"), None
        return None, "缺少 action（answer/clarify）或 tool_calls"
    if len(calls_in) > MAX_PLAN_CALLS:
        return None, f"工具调用数 {len(calls_in)} 超过上限 {MAX_PLAN_CALLS}"
    seen: set[str] = set()
    calls: list[ToolCall] = []
    for idx, item in enumerate(calls_in, start=1):
        tool = catalog.get(item.tool_id)
        if tool is None:
            return None, f"未知工具 tool_id={item.tool_id!r}（不在目录中）"
        if item.tool_id in seen:
            return None, f"工具 {item.tool_id} 重复调用"
        args = _coerce_args(tool, item.args)
        err = _validate_args(tool.spec.input_schema, args)
        if err is not None:
            return None, f"{item.tool_id}: {err}"
        seen.add(item.tool_id)
        calls.append(
            ToolCall(
                call_id=f"call_{idx}",
                tool_id=item.tool_id,
                args=args,
                step=1,
                reason="llm_plan",
            )
        )
    return ToolPlan(action="call", calls=tuple(calls), reason="llm_plan"), None


def _parse_plan(content: str, catalog: ToolCatalog) -> tuple[ToolPlan | None, str | None]:
    try:
        raw_dict = json.loads(content)
    except json.JSONDecodeError:
        try:
            raw_dict = json.loads(json_repair.repair_json(content))
        except (json.JSONDecodeError, ValueError):
            return None, "输出不是合法 JSON"
    if not isinstance(raw_dict, dict):
        return None, "输出不是 JSON object"
    try:
        raw = _PlanIn.model_validate(raw_dict)
    except ValidationError as exc:
        return None, f"JSON 结构不符：{exc.errors()[0].get('msg') if exc.errors() else exc}"
    return _normalize_plan(raw, catalog, calls_provided="tool_calls" in raw_dict)


#: 规划阶段 LLM 调用的可注入签名（运行时传 _complete_with_retry，自带重试+落库）。
LlmCallable = Callable[..., Any]


class LlmPlanner:
    """LLM 工具规划器：渲染目录 → 调 LLM → 校验 → 修复重试 → 失败回退 RulePlanner。"""

    def __init__(
        self,
        llm_call: LlmCallable,
        *,
        max_tokens: int = 1024,
        max_repair_attempts: int = 1,
        fallback: RulePlanner | None = None,
    ) -> None:
        self._llm_call = llm_call
        self._max_tokens = max_tokens
        self._max_repair = max(0, max_repair_attempts)
        self._fallback = fallback or RulePlanner()

    async def plan(
        self,
        understanding: Understanding,
        catalog: ToolCatalog,
        *,
        metric_catalog: Sequence[MetricCatalogEntry] = (),
        on_event: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> ToolPlan:
        messages: list[dict[str, str]] = [
            {"role": "system", "content": render_plan_system(catalog)},
            {"role": "user", "content": render_plan_user(understanding, metric_catalog)},
        ]
        last_error: str | None = None
        for attempt in range(self._max_repair + 1):
            try:
                result: LlmResult = await self._llm_call(
                    purpose="planning",
                    messages=messages,
                    max_tokens=self._max_tokens,
                    prompt_version="chat.plan.v4",
                )
            except LlmError as exc:
                last_error = f"llm_error:{getattr(exc, 'reason', 'unknown')}"
                break
            plan, error = _parse_plan(result.content, catalog)
            if error is None and plan is not None:
                # 最终 plan.created 由 runtime 统一发出（带 calls 明细）；这里只回传 plan。
                return plan
            last_error = error or "unknown"
            # 只在还会重试时发 repair（最后一次失败直接走 fallback，不发误导性 repair）。
            if attempt < self._max_repair:
                if on_event:
                    on_event("plan.repair", {"attempt": attempt + 1, "error": last_error})
                messages.append({"role": "assistant", "content": result.content})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "上次输出校验失败："
                            f"{last_error}。请按系统提示的工具目录与参数约束修正，只输出 JSON。"
                        ),
                    }
                )
        if on_event:
            on_event("plan.fallback", {"from": "llm", "to": "rules", "reason": last_error})
        return self._fallback.plan(understanding, catalog)


__all__ = [
    "INTENT_ROUTES",
    "MAX_PLAN_CALLS",
    "CapabilityRoute",
    "LlmPlanner",
    "RulePlanner",
    "ToolPlan",
    "render_plan_system",
    "render_plan_user",
]
