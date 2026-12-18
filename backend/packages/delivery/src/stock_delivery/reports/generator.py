"""LLM 报告生成编排（plan-execute，delivery 层，无 checkpoint）。

节点：plan → execute →（至多一轮 replan）→ compose → validate（失败重试 1 次）
→ persist / failed。所有取数与留痕通过注入的 `ToolRegistry` / `ToolExecutor` /
`ReportChatStore` 完成，delivery 不 import review/api/worker。
"""

from __future__ import annotations

import asyncio
import calendar
import json
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from stock_contracts.chat.dto import Citation, LlmResult, ToolResult
from stock_contracts.chat.enums import ChatStatus
from stock_contracts.chat.tools import ToolCall, ToolContext
from stock_contracts.clock import Clock
from stock_platform.config import Settings
from stock_platform.obs import get_logger

from ..chat.provider import LlmError, LlmProvider
from ..chat.runtime import to_jsonable
from ..chat.tools import ToolCatalog, ToolExecutor, ToolRegistry, ToolTraceSink, prune_empty_fields
from ..chat.validator import normalize_number, sanitize, validate
from .ports import ReportChatStore, ReportProgressSink, ReportStore
from .prompts import COMPOSE_SYSTEM, PLAN_SYSTEM, compose_user_prompt, plan_user_prompt
from .state import ReportState

log = get_logger("stock_delivery.reports.generator")

_NUMBER_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?%?")
_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\s*|\s*```$")
_SCRIPT_RE = re.compile(r"<\s*script", re.IGNORECASE)


class ReportGenerationError(Exception):
    """报告生成的可读失败（规划非法/超时/正文空等），由 generate 统一落 failed。"""


@dataclass(frozen=True, slots=True)
class ReportRequest:
    user_id: UUID
    report_id: str
    report_type: str
    period: str
    trigger: str
    skill_content: str
    skill_hash: str | None = None
    #: 最近已收盘且盘后就绪的交易日；当前期间未结束时用它封顶 data_as_of。
    data_cutoff: date | None = None


@dataclass(frozen=True, slots=True)
class ReportGenerationResult:
    report_id: str
    status: str
    turn_id: str | None
    content: str = ""
    data_as_of: date | None = None
    error: str | None = None


def _strip_fences(text: str) -> str:
    return _FENCE_RE.sub("", text.strip()).strip()


def _period_end(period: str) -> date | None:
    try:
        if len(period) == 7:
            year, month = (int(item) for item in period.split("-"))
            return date(year, month, calendar.monthrange(year, month)[1])
        if len(period) == 4:
            return date(int(period), 12, 31)
    except ValueError:
        return None
    return None


def _previous_period(report_type: str, period: str) -> str | None:
    """报告期的上一期（月报 `YYYY-MM`→上月、年报 `YYYY`→上一年）；非法返回 None。"""
    try:
        if report_type == "monthly" and len(period) == 7:
            year, month = (int(item) for item in period.split("-"))
            if not 1 <= month <= 12:
                return None
            return f"{year - 1:04d}-12" if month == 1 else f"{year:04d}-{month - 1:02d}"
        if report_type == "annual" and len(period) == 4:
            return f"{int(period) - 1:04d}"
    except ValueError:
        return None
    return None


_RELATIVE_PERIODS = frozenset({"latest", "last_month", "prev_year"})
#: 报告证据包只取结论所需字段的工具；工具侧据此关闭序列明细/跨期历史/全量词表。
_REPORT_VIEW_TOOLS = frozenset(
    {"nav_summary", "portfolio_snapshot", "rounds_query", "trades_query"}
)


def _event_message(kind: str, payload: Mapping[str, Any]) -> str:
    """事件的可展示文案（前端直接渲染，不必自行拼词）。"""
    if kind == "report.started":
        return f"开始生成 {payload.get('period') or ''} 报告"
    if kind == "report.plan.created":
        steps = payload.get("steps") or []
        count = len(steps) if isinstance(steps, (list, tuple)) else 0
        return f"计划完成（第 {payload.get('round') or 1} 轮，{count} 个取数步骤）"
    if kind == "report.plan.tool_skipped":
        return f"跳过不可用工具：{payload.get('tool') or '未知'}"
    if kind == "tool.call.started":
        return f"正在取数：{payload.get('title') or payload.get('tool') or payload.get('tool_id')}"
    if kind == "tool.call.succeeded":
        return f"取数完成：{payload.get('title') or payload.get('tool') or payload.get('tool_id')}"
    if kind == "tool.call.failed":
        return f"取数失败：{payload.get('title') or payload.get('tool') or payload.get('tool_id')}"
    if kind == "model.thinking.started":
        purpose = payload.get("purpose")
        label = "规划" if purpose == "report.plan" else "撰写"
        return f"模型{label}中…"
    if kind == "model.thinking.completed":
        if str(payload.get("status") or "ok") == "ok":
            return "模型响应完成"
        return f"模型调用失败：{payload.get('error_code') or '未知错误'}"
    if kind == "report.compose.started":
        return "正在撰写报告正文"
    if kind == "report.validation.failed":
        retry = payload.get("retry")
        return f"正文校验未通过，重试第 {retry} 次" if retry else "正文校验未通过"
    if kind == "report.completed":
        return "报告生成完成"
    if kind == "report.failed":
        return f"报告生成失败：{payload.get('error') or '未知原因'}"
    return kind


def _as_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def _as_citations(items: Sequence[Mapping[str, Any]]) -> list[Citation]:
    """state 里的引用快照 → `Citation`（只保留校验需要的字段）。"""
    out: list[Citation] = []
    for item in items:
        value = item.get("value_display")
        if value is None:
            continue
        params = item.get("source_params")
        number = item.get("number")
        out.append(
            Citation(
                citation_id=str(item.get("citation_id") or ""),
                label=str(item.get("label") or ""),
                value_display=str(value),
                source_endpoint=str(item.get("source_endpoint") or ""),
                source_params=dict(params) if isinstance(params, Mapping) else {},
                definition_version=(
                    str(item["definition_version"])
                    if item.get("definition_version") is not None
                    else None
                ),
                data_as_of=_as_date(item.get("data_as_of")),
                number=number if isinstance(number, int) else None,
            )
        )
    return out


def _collect_tokens(value: Any, sink: set[str]) -> None:
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, str):
        for match in _NUMBER_RE.finditer(value):
            sink.add(normalize_number(match.group(0)))
        return
    if isinstance(value, (int, float)):
        sink.add(normalize_number(str(value)))
        return
    if isinstance(value, Mapping):
        for item in value.values():
            _collect_tokens(item, sink)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _collect_tokens(item, sink)


def _allowed_tokens(
    request: ReportRequest,
    results: Sequence[Mapping[str, Any]],
    citations: Sequence[Citation],
) -> set[str]:
    """数字白名单：工具结果（含 citations/data_as_of）+ 报告期间 token。"""
    tokens: set[str] = set()
    for item in results:
        _collect_tokens(item.get("data"), tokens)
        _collect_tokens(item.get("data_as_of"), tokens)
        _collect_tokens(item.get("citations"), tokens)
    for citation in citations:
        _collect_tokens(citation.value_display, tokens)
        if citation.data_as_of is not None:
            _collect_tokens(citation.data_as_of.isoformat(), tokens)
    _collect_tokens(request.period, tokens)
    return tokens


def _is_truncated(result: LlmResult) -> bool:
    """模型因长度截断（finish_reason=length / max_tokens）视为可重试失败。"""
    raw = result.raw_response
    metadata = raw.get("metadata")
    for source in (metadata, raw):
        if not isinstance(source, Mapping):
            continue
        for key in ("finish_reason", "stop_reason"):
            if str(source.get(key) or "").lower() in {"length", "max_tokens"}:
                return True
    return False


def _capped_as_of(value: Any, cutoff: date | None) -> Any:
    """把工具结果的 data_as_of 封顶到最近已收盘交易日（保留原类型）。"""
    if cutoff is None:
        return value
    parsed = _as_date(value)
    if parsed is None or parsed <= cutoff:
        return value
    return cutoff.isoformat() if isinstance(value, str) else cutoff


def _compute_data_as_of(
    period: str,
    results: Sequence[Mapping[str, Any]],
    cutoff: date | None = None,
) -> date | None:
    """`min(期末, 已收盘交易日, 工具结果最新 data_as_of)`；无可用日期返回 None。"""
    values: list[date] = []
    for item in results:
        parsed = _as_date(item.get("data_as_of"))
        if parsed is not None:
            values.append(parsed)
    if not values:
        return None
    latest = max(values)
    end = _period_end(period)
    if cutoff is not None:
        end = cutoff if end is None else min(end, cutoff)
    return min(end, latest) if end is not None else latest


def _parse_plan(raw: str) -> dict[str, Any]:
    text = _strip_fences(raw)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ReportGenerationError(f"规划输出不是合法 JSON: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise ReportGenerationError("规划输出必须是 JSON 对象")
    steps: list[dict[str, Any]] = []
    raw_steps = data.get("steps")
    if isinstance(raw_steps, list):
        for item in raw_steps:
            if not isinstance(item, Mapping):
                continue
            tool = str(item.get("tool") or "").strip()
            if not tool:
                continue
            params = item.get("params")
            steps.append(
                {
                    "tool": tool,
                    "params": dict(params) if isinstance(params, Mapping) else {},
                    "rationale": str(item.get("rationale") or ""),
                }
            )
    return {
        "steps": steps,
        "insufficient": bool(data.get("insufficient")),
        "reason": str(data.get("reason") or ""),
    }


def _tool_lines(catalog: ToolCatalog) -> str:
    lines: list[str] = []
    for registered in catalog.all():
        spec = registered.spec
        properties = spec.input_schema.get("properties") or {}
        names = ", ".join(str(item) for item in properties) or "无"
        lines.append(f"- {spec.id}｜{spec.title}：{spec.description} 参数：{names}")
    return "\n".join(lines)


#: 单个工具结果进入 compose 上下文的 JSON 字符预算；超出按列表长度收缩。
#: 与旧实现（6000 字截断）一致，保证 `load_report` 的上期正文不被额外砍短。
_COMPACT_DATA_MAX_CHARS = 6000
#: 列表类证据字段的**单边**保留条数：列表长度超过 `2 × 该值` 时，取前 N 条 + 后 N 条。
#: 正文只叙述结论，不需要全量明细；保留两端可同时覆盖榜首与榜尾，避免只看头部失真。
_COMPACT_LIST_LIMITS: dict[str, int] = {
    "items": 10,
    "points": 8,
    "series": 8,
    "holdings": 8,
    "fills": 6,
    "top_rounds": 3,
    "bottom_rounds": 3,
    "top_holding_rounds": 3,
    "flag_glossary": 12,
    "missing": 8,
}
#: 按工具的列表**单边**保留条数覆盖（指标是报告正文的主证据，不能缺口径）。
_COMPACT_TOOL_LIST_LIMITS: dict[str, dict[str, int]] = {
    "performance_metrics": {"items": 24},
    "assets_query": {"items": 8},
}
#: 零结果（row_count=0）时不进上下文的明细/词表/阈值字段。
_COMPACT_DETAIL_KEYS = frozenset(
    {
        "items",
        "points",
        "series",
        "holdings",
        "fills",
        "flag_glossary",
        "flag_config",
        "trade_flag_glossary",
        "top_rounds",
        "bottom_rounds",
        "top_holding_rounds",
        "max_profit_round",
    }
)


def _shrink_detail(
    value: Any, *, drop_detail: bool, limits: Mapping[str, int] = _COMPACT_LIST_LIMITS
) -> Any:
    """递归收缩证据明细：零结果剔除明细/词表；超长列表取前后各 N 条并标记 `*_truncated`。

    `limits[name]` 是**单边**条数：列表长度超过 `2 × N` 时保留 `头部 N + 尾部 N`，
    长度不超过 `2 × N` 则原样保留（避免头尾重叠重复条目）。
    """
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if drop_detail and name in _COMPACT_DETAIL_KEYS:
                continue
            if isinstance(item, (list, tuple)):
                sequence = list(item)
                limit = limits.get(name)
                if limit is not None and len(sequence) > limit * 2:
                    out[name] = [
                        _shrink_detail(entry, drop_detail=drop_detail, limits=limits)
                        for entry in sequence[:limit] + sequence[-limit:]
                    ]
                    out[f"{name}_truncated"] = True
                    continue
                out[name] = [
                    _shrink_detail(entry, drop_detail=drop_detail, limits=limits)
                    for entry in sequence
                ]
                continue
            out[name] = _shrink_detail(item, drop_detail=drop_detail, limits=limits)
        return out
    return value


def _json_chars(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str))


def _fit_budget(data: dict[str, Any], *, budget: int = _COMPACT_DATA_MAX_CHARS) -> dict[str, Any]:
    """单个工具结果的字符预算兜底：优先对最长列表对半收缩，仍超限才退化为文本预览。"""
    shrinkable = {
        key: value for key, value in data.items() if isinstance(value, list) and len(value) > 1
    }
    while shrinkable and _json_chars(data) > budget:
        key = max(shrinkable, key=lambda name: len(shrinkable[name]))
        data[key] = data[key][: max(1, len(data[key]) // 2)]
        data[f"{key}_truncated"] = True
        if len(data[key]) <= 1:
            shrinkable.pop(key, None)
    if _json_chars(data) > budget:
        # 极端情况（超长单条文本）才退化为字符串预览；正常证据包不会走到这里。
        preview = json.dumps(data, ensure_ascii=False, default=str)
        return {"_truncated": True, "_preview": preview[:budget]}
    return data


def _missing_summary(items: Any) -> list[dict[str, str]]:
    """`missing[]` 只保留 code/message，降级信息不丢但也不重复 what_to_do。"""
    out: list[dict[str, str]] = []
    for item in items or []:
        if isinstance(item, Mapping):
            code = str(item.get("code") or item.get("field") or "").strip()
            message = str(
                item.get("message") or item.get("reason") or item.get("what_to_do") or ""
            ).strip()
            out.append({"code": code, "message": message})
        else:
            out.append({"code": str(item), "message": ""})
    return out[:8]


def _compact_results(
    results: Sequence[Mapping[str, Any]], *, data_cutoff: date | None = None
) -> list[dict[str, Any]]:
    """compose 证据包：结构化 data + 显式降级信息，零结果只回摘要。

    - `data` 保持 JSON 对象（不再先 `json.dumps` 成字符串），避免整包二次转义；
    - `missing[]`/`truncated`/`error_code`/`row_count` 原样透出，降级不被吞掉；
    - `row_count=0` 时剔除 items/points/词表等明细，只留 summary/status 等摘要字段。
    """
    compact: list[dict[str, Any]] = []
    for item in results:
        row_count = int(item.get("row_count") or 0)
        raw_data = item.get("data")
        data = dict(raw_data) if isinstance(raw_data, Mapping) else {}
        limits = {
            **_COMPACT_LIST_LIMITS,
            **_COMPACT_TOOL_LIST_LIMITS.get(str(item.get("tool") or ""), {}),
        }
        shrunk = _shrink_detail(data, drop_detail=row_count <= 0, limits=limits)
        entry: dict[str, Any] = {
            "tool": item.get("tool"),
            "status": item.get("status"),
            "data_as_of": _capped_as_of(item.get("data_as_of"), data_cutoff),
            "data": _fit_budget(dict(shrunk)),
        }
        # 只在真的有内容时出现，避免每条证据都带 `missing: []` / `truncated: false`。
        if row_count:
            entry["row_count"] = row_count
        if item.get("truncated"):
            entry["truncated"] = True
        if item.get("error_code"):
            entry["error_code"] = item.get("error_code")
        missing = _missing_summary(item.get("missing"))
        if missing:
            entry["missing"] = missing
        compact.append(prune_empty_fields(entry))
    return compact


class _ReportToolTrace(ToolTraceSink):
    """执行器留痕接回生成器内存日志；persist/failed 时统一落库。"""

    def __init__(self, generator: ReportGenerator) -> None:
        self.generator = generator

    async def record_tool_call(self, call: ToolCall, result: ToolResult, ctx: ToolContext) -> None:
        self.generator._tool_seq += 1
        self.generator._record_tool(result.tool, call.args, result, result.latency_ms or 0)

    async def emit(self, event: Mapping[str, Any]) -> None:
        kind = str(event.get("kind") or "tool.call")
        payload = {key: value for key, value in event.items() if key != "kind"}
        await self.generator._emit(kind, "execute", payload)


class ReportGenerator:
    """单次报告生成器；一个实例只服务一个 `ReportRequest`（worker 每 job 新建）。"""

    def __init__(
        self,
        *,
        chat: ReportChatStore,
        report_store: ReportStore,
        llm: LlmProvider,
        clock: Clock,
        settings: Settings,
        tool_registry: ToolRegistry,
        tool_executor: ToolExecutor,
        max_tool_calls: int | None = None,
        timeout_seconds: float | None = None,
        event_sink: ReportProgressSink | None = None,
    ) -> None:
        self.chat = chat
        self.report_store = report_store
        self.llm = llm
        self.clock = clock
        self.settings = settings
        self.tool_registry = tool_registry
        self.tool_executor = tool_executor
        self.event_sink = event_sink
        self.max_tool_calls = (
            settings.report_generate_max_tool_calls if max_tool_calls is None else max_tool_calls
        )
        self.timeout_seconds = (
            settings.report_generate_timeout_seconds if timeout_seconds is None else timeout_seconds
        )
        self._request: ReportRequest | None = None
        self._conversation_id: str | None = None
        self._turn_id: str | None = None
        self._catalog: ToolCatalog | None = None
        self._deadline = 0.0
        self._started = 0.0
        self._tool_calls_used = 0
        self._tool_seq = 0
        self._llm_seq = 0
        self._event_seq = 0
        self._tool_logs: list[dict[str, Any]] = []
        self._llm_logs: list[dict[str, Any]] = []
        self._events: list[dict[str, Any]] = []
        self._trace_flushed = False
        self._success_recorded = False
        self._failure_recorded = False
        self._error: str | None = None
        self._data_as_of: date | None = None
        #: 资产表口径截止日（最近已收盘且盘后就绪交易日），封顶 compose 证据与 data_as_of。
        self._data_cutoff: date | None = None
        #: 部分覆盖时的账单/回合数据截止日（账单止日），只用于口径标注，不收窄资产口径。
        self._bill_cutoff: date | None = None
        self._partial_coverage = False
        #: 本期没有任何账单数据：不失败，按「本期内没有任何操作」生成，并在正文顶部加引用提示。
        self._no_period_data = False
        self._graph = self._build_graph()

    # ── 对外入口 ────────────────────────────────────────────
    async def generate(self, request: ReportRequest) -> ReportGenerationResult:
        self._reset(request)
        conversation, _ = await self.chat.get_or_create_conversation(request.user_id, kind="report")
        self._conversation_id = str(conversation["id"])
        instruction = self._instruction()
        turn = await self.chat.create_turn(
            user_id=request.user_id,
            conversation_id=self._conversation_id,
            question=instruction,
        )
        self._turn_id = str(turn["id"])
        await self.report_store.bind_turn(request.user_id, request.report_id, self._turn_id)
        message = await self.chat.append_message(
            user_id=request.user_id,
            conversation_id=self._conversation_id,
            turn_id=self._turn_id,
            role="user",
            content=instruction,
            status="ok",
        )
        await self.chat.update_turn(
            request.user_id, self._turn_id, user_message_id=str(message["id"])
        )
        await self.report_store.mark_running(
            request.user_id, request.report_id, started_at=self.clock.now()
        )
        self._started = time.monotonic()
        self._deadline = self._started + self.timeout_seconds
        await self._emit(
            "report.started",
            "start",
            {
                "report_id": request.report_id,
                "type": request.report_type,
                "period": request.period,
                "trigger": request.trigger,
            },
        )
        final: dict[str, Any] = {}
        try:
            async with asyncio.timeout(self.timeout_seconds):
                await self._ensure_period_covered()
                final = dict(await self._graph.ainvoke({}))
        except TimeoutError:
            await self._fail("报告生成超时")
        except (LlmError, ReportGenerationError) as exc:
            await self._fail(str(exc) or exc.__class__.__name__)
        except Exception as exc:
            log.error("report.generate.crashed", report_id=request.report_id, error=str(exc)[:300])
            await self._fail(f"报告生成异常: {str(exc)[:300]}")
        if self._failure_recorded or final.get("status") != "succeeded":
            return ReportGenerationResult(
                report_id=request.report_id,
                status="failed",
                turn_id=self._turn_id,
                error=self._error or "报告生成失败",
            )
        return ReportGenerationResult(
            report_id=request.report_id,
            status="succeeded",
            turn_id=self._turn_id,
            content=str(final.get("content") or ""),
            data_as_of=self._data_as_of,
        )

    def _reset(self, request: ReportRequest) -> None:
        self._request = request
        self._conversation_id = None
        self._turn_id = None
        self._catalog = None
        self._deadline = 0.0
        self._started = 0.0
        self._tool_calls_used = 0
        self._tool_seq = 0
        self._llm_seq = 0
        self._event_seq = 0
        self._tool_logs = []
        self._llm_logs = []
        self._events = []
        self._trace_flushed = False
        self._success_recorded = False
        self._failure_recorded = False
        self._error = None
        self._data_as_of = None
        self._data_cutoff = request.data_cutoff
        self._bill_cutoff = None
        self._partial_coverage = False
        self._no_period_data = False

    def _instruction(self) -> str:
        assert self._request is not None
        label = "月报" if self._request.report_type == "monthly" else "年报"
        return f"生成 {self._request.period} {label}"

    async def _ensure_period_covered(self) -> None:
        """plan 前校验本期账单覆盖：无本期账单按「本期内没有任何操作」生成，部分覆盖按账单止日降级生成。

        只依赖注入的工具（`builtin.data_quality`）；目录里没有该工具时跳过（测试/降级
        部署不阻断），有工具但执行失败也跳过，交由后续校验与工具缺失项兜底。
        """
        assert self._request is not None and self._turn_id
        if self._catalog is None:
            self._catalog = await self.tool_registry.snapshot(
                self._tool_context(), include_external=False
            )
        registered = self._catalog.resolve("builtin.data_quality")
        if registered is None:
            log.warning("report.coverage.tool_missing", report_id=self._request.report_id)
            return
        call = ToolCall(
            call_id="coverage_check",
            tool_id=registered.spec.id,
            args={"period": self._request.period},
            step=0,
            reason="period coverage precheck",
        )
        results = await self.tool_executor.execute(
            (call,), self._catalog, self._tool_context(), trace=_ReportToolTrace(self)
        )
        if not results or results[0].status is ChatStatus.ERROR:
            log.warning(
                "report.coverage.check_failed",
                report_id=self._request.report_id,
                error_code=results[0].error_code if results else None,
            )
            return
        data = results[0].data or {}
        coverage = data.get("coverage") if isinstance(data, Mapping) else None
        if not isinstance(coverage, Mapping) or coverage.get("period_covered") is not False:
            return
        bill_end = _as_date(coverage.get("bill_end"))
        period_start = _as_date(coverage.get("period_start"))
        has_period_data = coverage.get("has_period_data")
        if has_period_data is None:
            # 兼容旧工具负载：账单止日不早于本期开始即视为本期有数据。
            has_period_data = bill_end is not None and (
                period_start is None or bill_end >= period_start
            )
        cutoff = _as_date(coverage.get("data_cutoff")) or bill_end
        if has_period_data is False or cutoff is None:
            # 提前校验到「本期没有账单数据」：不失败，按「本期内没有任何操作」生成，
            # 并在正文顶部加 Markdown 引用提示（见 persist）。
            self._no_period_data = True
            log.info(
                "report.coverage.empty",
                report_id=self._request.report_id,
                reason=str(coverage.get("reason") or "本期没有任何账单数据。"),
            )
            return
        # 部分覆盖：账单/回合数据天然止于账单止日（之后没有交易），有多少用多少；
        # 资产表/收益仍用资产表 data_as_of（最近收盘日），不被账单止日收窄。
        self._bill_cutoff = cutoff
        self._partial_coverage = True
        log.info(
            "report.coverage.partial",
            report_id=self._request.report_id,
            bill_cutoff=cutoff.isoformat(),
            asset_cutoff=self._data_cutoff.isoformat() if self._data_cutoff else None,
        )

    # ── 图 ──────────────────────────────────────────────────
    def _build_graph(self) -> Any:
        graph = StateGraph(ReportState)
        graph.add_node("plan", self.plan)
        graph.add_node("execute", self.execute)
        graph.add_node("compose", self.compose)
        graph.add_node("validate", self.validate)
        graph.add_node("persist", self.persist)
        graph.add_node("failed", self.failed)
        graph.add_edge(START, "plan")
        graph.add_edge("plan", "execute")
        graph.add_conditional_edges(
            "execute", self.route_after_execute, {"plan": "plan", "compose": "compose"}
        )
        graph.add_edge("compose", "validate")
        graph.add_conditional_edges(
            "validate",
            self.route_after_validate,
            {"persist": "persist", "retry": "compose", "failed": "failed"},
        )
        graph.add_edge("persist", END)
        graph.add_edge("failed", END)
        return graph.compile(checkpointer=None)

    def route_after_execute(self, state: ReportState) -> str:
        if state.get("needs_replan") and int(state.get("plan_round") or 1) < 2:
            return "plan"
        return "compose"

    def route_after_validate(self, state: ReportState) -> str:
        if state.get("status") == "succeeded":
            return "persist"
        # 校验重试对齐为 1 次（首次 compose + 1 次重试 = 最多 2 次生成）。
        if int(state.get("retry_count") or 0) >= 2:
            return "failed"
        if not self._retry_budget_available():
            return "failed"
        return "retry"

    def _retry_budget_available(self) -> bool:
        """剩余预算不足一次完整 LLM 调用时不再重试，避免重试必撞总超时。"""
        remaining = self._deadline - time.monotonic()
        return remaining >= float(self.settings.llm_timeout_seconds)

    # ── 节点 ────────────────────────────────────────────────
    async def plan(self, state: ReportState) -> dict[str, Any]:
        assert self._request is not None
        ctx = self._tool_context()
        if self._catalog is None or int(state.get("plan_round") or 0) == 0:
            self._catalog = await self.tool_registry.snapshot(ctx, include_external=False)
        repair = str(state.get("replan_reason") or "") or None
        user = plan_user_prompt(
            report_type=self._request.report_type,
            period=self._request.period,
            skill=self._request.skill_content,
            tool_lines=_tool_lines(self._catalog),
            repair=repair,
        )
        result = await self._complete(
            purpose="report.plan",
            messages=[
                {"role": "system", "content": PLAN_SYSTEM},
                {"role": "user", "content": user},
            ],
            max_tokens=self.settings.llm_understanding_max_tokens,
            prompt_version="report.plan.v1",
            json_mode=True,
        )
        plan = _parse_plan(result.content)
        plan_round = int(state.get("plan_round") or 0) + 1
        await self._emit(
            "report.plan.created",
            "plan",
            {
                "round": plan_round,
                "steps": [step["tool"] for step in plan["steps"]],
                "insufficient": plan["insufficient"],
            },
        )
        return {"plan": plan, "plan_round": plan_round, "needs_replan": False}

    async def execute(self, state: ReportState) -> dict[str, Any]:
        assert self._request is not None
        if self._catalog is None:
            self._catalog = await self.tool_registry.snapshot(
                self._tool_context(), include_external=False
            )
        if time.monotonic() > self._deadline:
            raise ReportGenerationError("报告生成超时")
        plan = state.get("plan") or {}
        steps = [item for item in plan.get("steps") or [] if isinstance(item, Mapping)]
        remaining = max(0, self.max_tool_calls - self._tool_calls_used)
        calls: list[ToolCall] = []
        for step in steps:
            tool_id = str(step.get("tool") or "")
            registered = self._catalog.resolve(tool_id)
            if registered is None:
                await self._emit(
                    "report.plan.tool_skipped",
                    "plan",
                    {"tool": tool_id, "reason": "not_in_catalog"},
                )
                continue
            if len(calls) >= remaining:
                # 预算只统计「可解析」的调用；被目录裁掉的步骤不占额度，这里如实记录截断。
                await self._emit(
                    "report.plan.tool_skipped",
                    "plan",
                    {"tool": tool_id, "reason": "budget_exhausted"},
                )
                continue
            spec = registered.spec
            raw_params = step.get("params")
            args = dict(raw_params) if isinstance(raw_params, Mapping) else {}
            calls.append(
                ToolCall(
                    call_id=f"call_{self._tool_calls_used + len(calls) + 1}",
                    tool_id=spec.id,
                    args=self._rewrite_report_args(spec.name, args),
                    step=len(calls) + 1,
                    reason=str(step.get("rationale") or "") or None,
                )
            )
        new_results: list[ToolResult] = []
        if calls:
            new_results = await self.tool_executor.execute(
                calls, self._catalog, self._tool_context(), trace=_ReportToolTrace(self)
            )
            self._tool_calls_used += len(calls)
        merged = list(state.get("results") or []) + [to_jsonable(item) for item in new_results]
        citations = [citation for item in merged for citation in item.get("citations") or []]
        errors = [item for item in new_results if item.status.value == "error"]
        needs_replan = bool(plan.get("insufficient")) or bool(errors)
        reason = str(plan.get("reason") or "")
        if errors:
            reason = "工具取数失败：" + ", ".join(item.error_code or item.tool for item in errors)
        return {
            "results": merged,
            "citations": citations,
            "needs_replan": needs_replan,
            "replan_reason": reason,
        }

    def _rewrite_report_args(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        """把规划里的相对期间锚定到本次报告期（当前只对 `load_report` 生效）。

        生成 2026-11 月报时若把 `last_month` 交给工具，handler 会按「今天」解析成
        2026-11——正是待生成的这一期，于是查不到上期报告（`found=false`）。
        这里统一改写成报告期的上一期；显式期间（如 `2026-09`）保持原样。
        """
        assert self._request is not None
        if tool_name in _REPORT_VIEW_TOOLS:
            # 报告 compose 只要结论字段：nav 关闭 points、portfolio 关闭跨期 history、
            # rounds/trades 词表只留命中 code（工具侧按 view 裁剪）。
            args["view"] = "report"
        if tool_name != "load_report":
            return args
        args.setdefault("type", self._request.report_type)
        args_type = str(args.get("type") or "").strip()
        token = str(args.get("period") or "").strip()
        if args_type == self._request.report_type and token in _RELATIVE_PERIODS:
            previous = _previous_period(self._request.report_type, self._request.period)
            if previous:
                args["period"] = previous
        return args

    async def compose(self, state: ReportState) -> dict[str, Any]:
        assert self._request is not None
        await self._emit(
            "report.compose.started", "answer", {"results": len(state.get("results") or [])}
        )
        repair = list(state.get("validation_errors") or []) or None
        previous_draft = str(state.get("content") or "") if repair else None
        user = compose_user_prompt(
            report_type=self._request.report_type,
            period=self._request.period,
            skill=self._request.skill_content,
            results=json.dumps(
                _compact_results(state.get("results") or [], data_cutoff=self._data_cutoff),
                ensure_ascii=False,
                default=str,
            ),
            repair=repair,
            previous_draft=previous_draft,
            data_cutoff=self._bill_cutoff,
            partial_data=self._partial_coverage,
            empty_period=self._no_period_data,
        )
        result = await self._complete(
            purpose="report.compose",
            messages=[
                {"role": "system", "content": COMPOSE_SYSTEM},
                {"role": "user", "content": user},
            ],
            max_tokens=self.settings.llm_max_output_tokens,
            prompt_version="report.compose.v4",
            json_mode=False,
        )
        content = _strip_fences(str(result.content or ""))
        return {
            "content": content,
            "validation_errors": [],
            "truncated": _is_truncated(result),
        }

    async def validate(self, state: ReportState) -> dict[str, Any]:
        content = str(state.get("content") or "")
        errors = ["truncated_output"] if state.get("truncated") else []
        errors.extend(
            self._validate_content(
                content,
                state.get("results") or [],
                state.get("citations") or [],
            )
        )
        if not errors:
            return {"status": "succeeded", "validation_errors": []}
        retry = int(state.get("retry_count") or 0) + 1
        await self._emit("report.validation.failed", "validate", {"errors": errors, "retry": retry})
        return {"status": "failed", "validation_errors": errors, "retry_count": retry}

    async def persist(self, state: ReportState) -> dict[str, Any]:
        assert self._request is not None and self._conversation_id and self._turn_id
        if self._success_recorded:
            return {"status": "succeeded"}
        content = sanitize(str(state.get("content") or "")).strip()
        if not content:
            await self._fail("报告正文为空")
            return {"status": "failed", "error": self._error}
        self._data_as_of = _compute_data_as_of(
            self._request.period,
            state.get("results") or [],
            self._data_cutoff,
        )
        if self._no_period_data:
            # 本期没有任何账单数据：正文顶部固定加引用提示，明确「按本期内没有任何操作生成」。
            note = "> 本期没有账单数据，以下内容按「本期内没有任何操作」生成。"
            if "本期没有账单数据" not in content:
                content = f"{note}\n\n{content}"
        if self._partial_coverage and self._bill_cutoff is not None:
            # 部分覆盖必须在正文标注账单/回合数据截止日；资产表/收益仍按 data_as_of。
            note = (
                f"\n\n> 数据说明：本期账单与回合数据截至 {self._bill_cutoff.isoformat()}，"
                "之后无交易记录；资产表与收益指标以资产表 data_as_of（最近收盘日）为准。"
            )
            if "本期账单与回合数据截至" not in content:
                content += note
        await self._emit(
            "report.completed",
            "done",
            {
                "report_id": self._request.report_id,
                "period": self._request.period,
                "data_as_of": self._data_as_of.isoformat() if self._data_as_of else None,
            },
        )
        await self._flush_trace()
        message = await self.chat.append_message(
            user_id=self._request.user_id,
            conversation_id=self._conversation_id,
            turn_id=self._turn_id,
            role="assistant",
            content=content,
            content_json={
                "answer_markdown": content,
                "status": "ok",
                "report_id": self._request.report_id,
                "type": self._request.report_type,
                "period": self._request.period,
            },
            status="ok",
        )
        await self.chat.update_turn(
            self._request.user_id,
            self._turn_id,
            assistant_message_id=str(message["id"]),
            status="ok",
            plan=state.get("plan"),
            planner="report",
            llm_used=True,
            latency_ms=self._latency_ms(),
        )
        await self.report_store.mark_succeeded(
            self._request.user_id,
            self._request.report_id,
            data_as_of=self._data_as_of,
            finished_at=self.clock.now(),
        )
        self._success_recorded = True
        # 回写补齐提示后的正文，保证 state / 返回值 / 落库消息三处一致。
        return {"status": "succeeded", "content": content}

    async def failed(self, state: ReportState) -> dict[str, Any]:
        errors = state.get("validation_errors") or []
        error = str(state.get("error") or "；".join(errors) or "报告内容未通过校验")
        await self._fail(error)
        return {"status": "failed", "error": self._error or error}

    # ── 失败落库 ────────────────────────────────────────────
    async def _fail(self, error: str) -> None:
        if self._success_recorded or self._failure_recorded:
            return
        assert self._request is not None and self._turn_id
        self._error = error[:1000]
        await self._emit("report.failed", "done", {"error": self._error})
        await self._flush_trace()
        await self.chat.update_turn(
            self._request.user_id,
            self._turn_id,
            status="failed",
            latency_ms=self._latency_ms(),
        )
        await self.report_store.mark_failed(
            self._request.user_id,
            self._request.report_id,
            error=self._error,
            finished_at=self.clock.now(),
        )
        self._failure_recorded = True

    async def _flush_trace(self) -> None:
        if self._trace_flushed or self._request is None or self._turn_id is None:
            return
        for item in self._tool_logs:
            await self.chat.record_tool_call(
                user_id=self._request.user_id, turn_id=self._turn_id, **item
            )
        for item in self._llm_logs:
            await self.chat.record_llm_call(
                user_id=self._request.user_id, turn_id=self._turn_id, **item
            )
        for event in self._events:
            await self.chat.append_event(
                user_id=self._request.user_id,
                turn_id=self._turn_id,
                seq=event["seq"],
                kind=event["kind"],
                phase=event["phase"],
                payload=event["payload"],
            )
        self._trace_flushed = True

    # ── 校验 / 留痕 / LLM ───────────────────────────────────
    def _validate_content(
        self,
        content: str,
        results: Sequence[Mapping[str, Any]],
        citations: Sequence[Mapping[str, Any]],
    ) -> list[str]:
        if _SCRIPT_RE.search(content):
            return ["script_not_allowed"]
        # 白名单只来自工具结果/引用/报告期间；正文自身不再自证，编造数字会被拦截。
        assert self._request is not None
        citation_objs = _as_citations(citations)
        allow = _allowed_tokens(self._request, results, citation_objs)
        result = validate(
            answer=content,
            claims=(),
            citations=citation_objs,
            allow_tokens=allow,
        )
        return list(result.errors)

    def _tool_context(self) -> ToolContext:
        assert self._request is not None and self._turn_id
        return ToolContext(
            user_id=self._request.user_id,
            request_id=self._request.report_id,
            turn_id=self._turn_id,
            scopes=frozenset({"read"}),
            deadline=self._deadline,
        )

    async def _complete(
        self,
        *,
        purpose: str,
        messages: Sequence[Mapping[str, str]],
        max_tokens: int,
        prompt_version: str,
        json_mode: bool,
    ) -> LlmResult:
        """调用 LLM 并逐次留痕；可重试失败按 `LLM_RETRY_ON_429` 退避重试。

        每次真实调用写一条 `chat_llm_call`（原始 request/response/usage/错误码），
        重试次数与 token 估算由 trace 读取层基于事件与原始 JSON 聚合。
        """
        max_retries = max(0, int(self.settings.llm_retry_on_429))
        for attempt in range(max_retries + 1):
            self._llm_seq += 1
            seq = self._llm_seq
            await self._emit(
                "model.thinking.started",
                "think",
                {"purpose": purpose, "model": self.llm.model, "retry": attempt > 0},
            )
            started = time.monotonic()
            try:
                result = await self.llm.complete_messages(
                    purpose=purpose,
                    messages=messages,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                )
            except LlmError as exc:
                latency = int((time.monotonic() - started) * 1000)
                self._llm_logs.append(
                    {
                        "seq": seq,
                        "purpose": purpose,
                        "provider": self.llm.provider,
                        "model": self.llm.model,
                        "prompt_version": prompt_version,
                        "request": to_jsonable(exc.raw_request),
                        "response": to_jsonable(exc.raw_response),
                        "prompt_tokens": None,
                        "completion_tokens": None,
                        "total_tokens": None,
                        "latency_ms": latency,
                        "status": "error",
                        "error_code": exc.reason.value,
                    }
                )
                await self._emit(
                    "model.thinking.completed",
                    "think",
                    {
                        "purpose": purpose,
                        "status": "error",
                        "error_code": exc.reason.value,
                        "latency_ms": latency,
                    },
                )
                if not exc.retryable or attempt >= max_retries:
                    raise
                await asyncio.sleep(self.settings.llm_retry_backoff_seconds * (2**attempt))
                continue
            self._llm_logs.append(
                {
                    "seq": seq,
                    "purpose": purpose,
                    "provider": result.provider,
                    "model": result.model,
                    "prompt_version": prompt_version,
                    "request": to_jsonable(result.raw_request),
                    "response": to_jsonable(result.raw_response),
                    "prompt_tokens": result.prompt_tokens,
                    "completion_tokens": result.completion_tokens,
                    "total_tokens": result.total_tokens,
                    "latency_ms": result.latency_ms or 0,
                    "status": "ok",
                    "error_code": None,
                }
            )
            await self._emit(
                "model.thinking.completed",
                "think",
                {
                    "purpose": purpose,
                    "status": "ok",
                    "latency_ms": int((time.monotonic() - started) * 1000),
                    "tokens": result.total_tokens,
                },
            )
            return result
        raise AssertionError("unreachable")

    def _record_tool(
        self,
        tool: str,
        args: Mapping[str, Any],
        result: ToolResult,
        latency: int,
    ) -> None:
        payload = to_jsonable(result)
        self._tool_logs.append(
            {
                "seq": self._tool_seq,
                "tool_name": tool,
                "args": to_jsonable(args),
                "result": payload,
                "status": result.status.value,
                "error_code": result.error_code,
                "row_count": result.row_count,
                "result_bytes": len(json.dumps(payload, ensure_ascii=False).encode("utf-8")),
                "latency_ms": latency,
            }
        )

    async def _emit(self, kind: str, phase: str, payload: Mapping[str, Any]) -> None:
        """产生一个进度事件：有 timeline 时落内存留痕，有 sink 时立刻外推。

        `seq` 始终递增（即使关闭 timeline），保证 SSE 的 `id` 单调、可重放。
        sink 是 best-effort：推送失败不影响报告生成主流程。
        """
        self._event_seq += 1
        seq = self._event_seq
        body = to_jsonable(dict(payload))
        message = _event_message(kind, body)
        if self.settings.chat_timeline_enabled:
            self._events.append({"seq": seq, "kind": kind, "phase": phase, "payload": body})
        if self.event_sink is None:
            return
        event = {
            "seq": seq,
            "kind": kind,
            "phase": phase,
            "payload": body,
            "message": message,
        }
        if self._request is not None:
            event["report_id"] = self._request.report_id
            event["period"] = self._request.period
        try:
            await self.event_sink.emit_event(event)
        except Exception as exc:
            log.warning(
                "report.progress.emit_failed",
                report_id=str(event.get("report_id")),
                error=str(exc)[:200],
            )

    def _latency_ms(self) -> int:
        return int((time.monotonic() - self._started) * 1000) if self._started else 0


__all__ = [
    "ReportGenerationError",
    "ReportGenerationResult",
    "ReportGenerator",
    "ReportRequest",
]
