"""LangGraph 单轮状态（只放 JSON 可序列化/纯 DTO；DB/model 在 Runtime）。"""

from __future__ import annotations

from typing import Any, TypedDict


class ChatState(TypedDict, total=False):
    question: str
    conversation: dict[str, Any]
    context: dict[str, Any]
    understanding: dict[str, Any]
    results: list[dict[str, Any]]
    answer: dict[str, Any]
    status: str
    degrade_reason: str | None
    validation_errors: list[str]
    #: 校验警告（符号/四舍五入/非财务数字/缺引用等）；重试时与错误一起回传模型。
    validation_warnings: list[str]
    retry_count: int
    #: answer 节点（LLM 作答）实际调用次数，用于硬性限制重试（防校验脏状态导致死循环）。
    answer_attempts: int
    # ── 状态提升：跨节点共享的运行时产物（JSON 快照；state 是唯一真相来源）──
    bundle: dict[str, Any]
    citations: list[dict[str, Any]]
    template: dict[str, Any]
    last_plan: dict[str, Any]
    last_planner: str | None
    llm_used: bool
    tool_logs: list[dict[str, Any]]
    llm_logs: list[dict[str, Any]]
    # ── 暂停/恢复（2026-12-07）：事件快照随 checkpoint 落盘，恢复后不丢时间线 ──
    events: list[dict[str, Any]]
    event_seq: int
    graph_version: int
    # ── 澄清等待（Phase 3）：追问轮数与挂起提示 ──
    clarify_count: int
    pending_prompt: dict[str, Any] | None
