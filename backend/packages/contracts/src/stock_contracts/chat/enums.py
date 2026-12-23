"""智能分析助手的稳定枚举（契约层，零依赖）。"""

from __future__ import annotations

from enum import StrEnum


class ChatStatus(StrEnum):
    OK = "ok"
    DEGRADED = "degraded"
    BLOCKED = "blocked"
    NEEDS_CLARIFICATION = "needs_clarification"
    ERROR = "error"
    ABORT = "abort"
    # 暂停/恢复（2026-12-07）：paused=用户停止（可恢复）；awaiting_input=澄清挂起
    PAUSED = "paused"
    AWAITING_INPUT = "awaiting_input"


class DegradeReason(StrEnum):
    LLM_NOT_CONFIGURED = "LLM_NOT_CONFIGURED"
    LLM_TIMEOUT = "LLM_TIMEOUT"
    LLM_RATE_LIMITED = "LLM_RATE_LIMITED"
    LLM_AUTH_FAILED = "LLM_AUTH_FAILED"
    LLM_BAD_RESPONSE = "LLM_BAD_RESPONSE"
    # 2026-12-17：把「模型输出未通过数字/引用校验」与解析失败分开，避免误提示换模型。
    ANSWER_VALIDATION_FAILED = "ANSWER_VALIDATION_FAILED"
    # 2026-12-17：单轮 LLM 调用次数/时长预算护栏触发（非模型故障）。
    LLM_CALL_BUDGET_EXCEEDED = "LLM_CALL_BUDGET_EXCEEDED"
    LLM_CONTENT_FILTER = "LLM_CONTENT_FILTER"
    LLM_UNAVAILABLE = "LLM_UNAVAILABLE"
    CONTEXT_OVERFLOW = "CONTEXT_OVERFLOW"
    TOOL_PARTIAL = "TOOL_PARTIAL"
    TOOL_UNAVAILABLE = "TOOL_UNAVAILABLE"


class ToolSource(StrEnum):
    BUILTIN = "builtin"
    MCP = "mcp"


class ToolTrust(StrEnum):
    LOCAL = "local"
    EXTERNAL = "external"


class ToolName(StrEnum):
    ASSETS_QUERY = "assets_query"
    TRADES_QUERY = "trades_query"
    ROUNDS_QUERY = "rounds_query"
    ROUND_DETAIL = "round_detail"
    PORTFOLIO_SNAPSHOT = "portfolio_snapshot"
    PERIOD_SUMMARY = "period_summary"
    PERFORMANCE_METRICS = "performance_metrics"
    ATTRIBUTION_SUMMARY = "attribution_summary"
    NAV_SUMMARY = "nav_summary"
    BENCHMARK_SUMMARY = "benchmark_summary"
    SECTOR_EXPOSURE = "sector_exposure"
    DATA_QUALITY = "data_quality"
    METRIC_EXPLAIN = "metric_explain"
    LOAD_REPORT = "load_report"
    DOCS_SEARCH = "docs_search"


class Intent(StrEnum):
    PORTFOLIO = "portfolio"
    PERFORMANCE = "performance"
    ATTRIBUTION = "attribution"
    ROUNDS = "rounds"
    ROUND_DETAIL = "round_detail"
    TRADES = "trades"
    ASSETS = "assets"
    NAV = "nav"
    SECTORS = "sectors"
    DATA_QUALITY = "data_quality"
    METRIC_EXPLAIN = "metric_explain"
    REPORT = "report"
    ADVICE = "advice"
    HELP_DOCS = "help_docs"
    UNKNOWN = "unknown"
