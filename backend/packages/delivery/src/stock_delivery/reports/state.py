"""报告生成 LangGraph 状态（只放 JSON 可序列化快照）。"""

from __future__ import annotations

from typing import Any, TypedDict


class ReportState(TypedDict, total=False):
    #: LLM 规划结果 `{"steps": [...], "insufficient": bool, "reason": str}`。
    plan: dict[str, Any]
    #: 规划轮次（首次=1，最多再 replan 一次=2）。
    plan_round: int
    #: 工具结果快照（`ToolResult` 序列化后，跨轮追加）。
    results: list[dict[str, Any]]
    #: 引用快照（从工具结果归并）。
    citations: list[dict[str, Any]]
    #: 是否需要 replan（工具报错或 LLM 自报取数不足）。
    needs_replan: bool
    #: 生成的 Markdown 正文。
    content: str
    #: 校验错误（回灌给 compose 修正）。
    validation_errors: list[str]
    #: 校验失败次数（首次失败=1，重试后仍失败=2）。
    retry_count: int
    #: 本次正文是否因模型输出长度被截断（finish_reason=length）。
    truncated: bool
    #: succeeded / failed。
    status: str
    error: str
