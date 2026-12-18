"""Planner：规则兜底（RulePlanner）+ 规划输出的校验/归一化。

设计 2026-12-18「TOOL_PLATFORM_ENABLED 下线 + 理解/规划合并」§3：
- LLM 规划随理解合并为单次调用（`chat.interpret.v2`，见 `chat/interpret.py`），
  本模块只保留规则兜底 `RulePlanner` 与规划段的 schema 校验/归一化；
- LLM 不可用/坏输出时回退 `RulePlanner`，产出统一 `ToolPlan` 交给 `ToolExecutor`。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

import json_repair
from pydantic import BaseModel, Field, ValidationError
from stock_contracts.chat.catalog import get_tool_contract
from stock_contracts.chat.dto import Understanding
from stock_contracts.chat.enums import Intent
from stock_contracts.chat.tools import ToolCall

from .registry import RegisteredTool, ToolCatalog

#: 单轮最多工具调用数，且同一 tool_id 不重复（设计 §5.2）。
MAX_PLAN_CALLS = 3


@dataclass(frozen=True, slots=True)
class ToolPlan:
    action: Literal["call", "answer", "clarify"]
    calls: tuple[ToolCall, ...] = ()
    reason: str | None = None
    #: action=answer 时的直接回答文本（合并调用 `plan.answer`，无需取数）。
    answer: str | None = None
    #: action=clarify 时的澄清问题（缺槽位/指代不清）。
    clarification: str | None = None


@dataclass(frozen=True, slots=True)
class CapabilityRoute:
    capability: str
    args: Mapping[str, Any] = field(default_factory=dict)
    fallback_capability: str | None = None
    fallback_args: Mapping[str, Any] = field(default_factory=dict)


# 路由表是运行内存常量，不落库；生产默认由合并调用（chat.interpret.v2）生成 ToolPlan，
# 本表只在 LLM 不可用/离线/测试时兜底（`_tools_for` legacy 已于 2026-12-18 下线，
# 这里是唯一意图→工具映射）。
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
    # D-b（2026-12-18 设计 §7.1）：路由显式给的期间（如 load_report 的 last_month/prev_year）
    # 是符号期，不被理解期覆盖，避免「上个月月报」被改写成具体 YYYY-MM。
    if "period" in route_args:
        merged["period"] = route_args["period"]
    if tool.spec.id.endswith("metric_explain"):
        merged["metric_id"] = base.get("metric_id") or route_args.get("metric_id") or "win_rate"
    if tool.spec.id.endswith("sector_exposure"):
        merged["taxonomy"] = base.get("taxonomy") or "industry"
    return _filter_args(tool, merged)


def _filter_args(tool: RegisteredTool, args: Mapping[str, Any]) -> dict[str, Any]:
    properties = tool.spec.input_schema.get("properties")
    if not isinstance(properties, Mapping):
        return dict(args)
    allowed = set(properties)
    return {key: value for key, value in args.items() if key in allowed}


# ── 工具目录渲染 + 规划段校验（chat.interpret.v2 复用）──────────────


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
    description = str(getattr(param, "description", "") or "")
    if description:
        bits.append(f"（{description}）")
    # 2026-12-18 实测排障：period 之类带 pattern 的参数必须把格式告诉模型，
    # 否则会写出 "last_month" 这类语义合理但非法的值（trace trn_01MA4RXA…）。
    pattern = schema_prop.get("pattern") if isinstance(schema_prop, Mapping) else None
    if isinstance(pattern, str) and pattern not in description:
        bits.append(f"格式:{pattern}")
    if param.default is not None:
        bits.append(f"默认:{param.default}")
    if param.required:
        bits.append("必填")
    return " ".join(bits)


def render_plan_system(catalog: ToolCatalog) -> str:
    """把工具目录渲染成提示词片段（每个工具：能力/能回答/参数/关键字段 + 硬约束）。

    输出 schema 不在这里（合并调用的 `chat.interpret.v2` 由 `interpret.py` 拼装）。
    """
    lines = [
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
            "工具硬约束：",
            "1. 只能选目录里的工具，tool_id 必须与上面完全一致。",
            "2. 参数必须符合每个工具的参数定义（枚举取值、类型）；非必填参数可省略。",
            "3. 不编造证券代码、回合 ID、指标名；security/round_id 只能用用户给的或上下文焦点里的。",
            "4. 不需要数据时不要调用工具。",
            "5. 问题不明确（如问“这个回合”但没有 round_id/唯一焦点）时输出澄清。",
            "6. 用户问月报/年报/复盘报告，或要求“和上期/上月对比”时，必须优先调用 builtin.load_report"
            "（月报 period=last_month，年报 period=prev_year，也可用具体 YYYY-MM/YYYY），"
            "再调用其他工具；报告结论要带上与上期报告的对比。",
            "7. builtin.trades_query 默认不要传 mode（=summary，汇总/类别计数/旗标汇总已覆盖绝大多数"
            "分析）；只有用户明确要求逐笔明细、单笔核对或逐笔解释时才传 mode=full。",
        ]
    )
    return "\n".join(lines)


class PlanCallIn(BaseModel):
    tool_id: str
    args: dict[str, Any] = Field(default_factory=dict)


class PlanIn(BaseModel):
    tool_calls: list[PlanCallIn] = Field(default_factory=list)
    action: str | None = None
    reason: str | None = None
    answer: str | None = None
    needs_clarification: bool = False
    clarification: str | None = None


def validate_args(schema: Mapping[str, Any], args: Mapping[str, Any]) -> str | None:
    """轻量 input_schema 校验：required / 已知参数 / 类型 / 枚举。

    完整 Draft 2020-12 校验在下游 ToolExecutor；这里给规划修复提供明确错误。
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
            # pattern 必须在规划段就拦下（如 period 只收 YYYY/YYYY-MM），
            # 否则要到执行器完整校验才报 TOOL_ARGUMENT_INVALID（2026-12-18 排障）。
            pattern = prop.get("pattern")
            if isinstance(pattern, str):
                try:
                    if re.search(pattern, value) is None:
                        return f"参数 {key} 格式不符（应匹配 {pattern}）"
                except re.error:
                    pass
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


def enrich_args(
    tool: RegisteredTool, args: Mapping[str, Any], understanding: Understanding
) -> dict[str, Any]:
    """规划段参数防御归一化（2026-12-18 排障，与规则链 `_base_args` 同口径）。

    - `period`：带 pattern 的工具参数（只收 YYYY/YYYY-MM）写了符号值/非法值时，
      用**已归一化**的 `understanding.period.value` 覆盖；`load_report` 等无 pattern
      的符号期参数不在此列（last_month/prev_year 是合法契约值）。
    - 实体补参：模型漏填 `security/round_id/metric_id` 时用已解析实体补齐（不覆盖已有值）。
    """
    out = dict(args)
    properties = tool.spec.input_schema.get("properties")
    props = properties if isinstance(properties, Mapping) else {}
    period_prop = props.get("period")
    if isinstance(period_prop, Mapping) and "period" in out:
        pattern = period_prop.get("pattern")
        value = out.get("period")
        if isinstance(pattern, str) and isinstance(value, str):
            try:
                invalid = re.search(pattern, value) is None
            except re.error:
                invalid = False
            if invalid:
                candidate = understanding.period.value if understanding.period else None
                if isinstance(candidate, str) and re.search(pattern, candidate):
                    out["period"] = candidate
    for key, entity_type in (
        ("security", "security"),
        ("round_id", "round"),
        ("metric_id", "metric"),
    ):
        if out.get(key) or key not in props:
            continue
        filled = next(
            (
                item.resolved_id
                for item in understanding.entities
                if item.type == entity_type and item.resolved_id
            ),
            None,
        )
        if filled:
            out[key] = filled
    return out


def normalize_plan(
    raw: PlanIn,
    catalog: ToolCatalog,
    *,
    calls_provided: bool,
    understanding: Understanding | None = None,
) -> tuple[ToolPlan | None, str | None]:
    """把规划段 JSON 规范化为 ToolPlan；返回 (plan, error)，error 非空表示需修复。

    `understanding` 非空时对 args 做防御归一化（`enrich_args`），再过 schema 校验。
    """
    action = (raw.action or "").lower()
    if action == "answer":
        return (
            ToolPlan(
                action="answer",
                reason=raw.reason or "无需调用工具",
                answer=(raw.answer or raw.reason or "").strip() or "无需调用工具",
            ),
            None,
        )
    if action == "clarify" or raw.needs_clarification:
        clarification = (raw.clarification or raw.reason or "需要澄清").strip()
        return (
            ToolPlan(
                action="clarify",
                reason=clarification,
                clarification=clarification,
            ),
            None,
        )
    calls_in = raw.tool_calls or []
    if not calls_in:
        if calls_provided:
            # prompt 允许显式空数组表示不调用
            return (
                ToolPlan(
                    action="answer",
                    reason=raw.reason or "无需调用工具",
                    answer=(raw.answer or raw.reason or "").strip() or "无需调用工具",
                ),
                None,
            )
        return None, "缺少 action（answer/clarify）或 tool_calls"
    if len(calls_in) > MAX_PLAN_CALLS:
        return None, f"工具调用数 {len(calls_in)} 超过上限 {MAX_PLAN_CALLS}"
    seen: set[str] = set()
    calls: list[ToolCall] = []
    for idx, item in enumerate(calls_in, start=1):
        tool = catalog.resolve(item.tool_id)
        if tool is None:
            return None, f"未知工具 tool_id={item.tool_id!r}（不在目录中）"
        if tool.spec.id in seen:
            return None, f"工具 {tool.spec.id} 重复调用"
        args = (
            enrich_args(tool, item.args, understanding)
            if understanding is not None
            else dict(item.args)
        )
        err = validate_args(tool.spec.input_schema, args)
        if err is not None:
            return None, f"{tool.spec.id}: {err}"
        seen.add(tool.spec.id)
        calls.append(
            ToolCall(
                call_id=f"call_{idx}",
                tool_id=tool.spec.id,
                args=args,
                step=1,
                reason="llm_plan",
            )
        )
    return ToolPlan(action="call", calls=tuple(calls), reason="llm_plan"), None


def parse_plan_json(content: str) -> tuple[PlanIn | None, bool, str | None]:
    """解析规划段 JSON：返回 (PlanIn, calls_provided, error)。

    `json_repair` 容错后仍不是 object / 结构不符时给出可回喂模型的错误。
    """
    try:
        raw_dict = json.loads(content)
    except json.JSONDecodeError:
        try:
            raw_dict = json.loads(json_repair.repair_json(content))
        except (json.JSONDecodeError, ValueError):
            return None, False, "输出不是合法 JSON"
    if not isinstance(raw_dict, dict):
        return None, False, "输出不是 JSON object"
    try:
        raw = PlanIn.model_validate(raw_dict)
    except ValidationError as exc:
        return None, False, f"JSON 结构不符：{exc.errors()[0].get('msg') if exc.errors() else exc}"
    return raw, "tool_calls" in raw_dict, None


__all__ = [
    "INTENT_ROUTES",
    "MAX_PLAN_CALLS",
    "CapabilityRoute",
    "PlanCallIn",
    "PlanIn",
    "RulePlanner",
    "ToolPlan",
    "enrich_args",
    "normalize_plan",
    "parse_plan_json",
    "render_plan_system",
    "validate_args",
]
