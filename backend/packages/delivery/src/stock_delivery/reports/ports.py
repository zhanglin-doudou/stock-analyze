"""报告生成所需的注入端口（结构协议；实现由顶层装配）。

- `ReportChatStore`：复用 `stock_platform.repositories.chat.ChatRepository` 的结构，
  只声明报告生成真正用到的方法（会话/回合/消息/留痕）。delivery 不 import review。
- `ReportStore`：薄元数据端口，定义在 `stock_contracts.reports`，此处仅重导出，
  避免调用方重复 import。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol
from uuid import UUID

from stock_contracts.reports import ReportStore

__all__ = ["ReportChatStore", "ReportStore"]


class ReportChatStore(Protocol):
    """报告要写入的 chat 表（会话/回合/消息/trace）；生产实现是 ChatRepository。"""

    async def get_or_create_conversation(
        self, user_id: UUID, *, kind: str = "chat", window_turns: int = 10
    ) -> tuple[Mapping[str, Any], bool]: ...

    async def create_turn(
        self,
        *,
        user_id: UUID,
        conversation_id: str,
        question: str,
        user_message_id: str | None = None,
        context_manifest: dict[str, Any] | None = None,
        turn_id: str | None = None,
    ) -> Mapping[str, Any]: ...

    async def append_message(
        self,
        *,
        user_id: UUID,
        conversation_id: str,
        turn_id: str,
        role: str,
        content: str,
        content_json: dict[str, Any] | None = None,
        token_count: int = 0,
        status: str = "ok",
    ) -> Mapping[str, Any]: ...

    async def update_turn(self, user_id: UUID, turn_id: str, **fields: Any) -> None: ...

    async def record_tool_call(
        self,
        *,
        user_id: UUID,
        turn_id: str,
        seq: int,
        tool_name: str,
        args: dict[str, Any],
        result: dict[str, Any],
        status: str,
        error_code: str | None = None,
        error_message: str | None = None,
        retry_count: int = 0,
        row_count: int = 0,
        result_bytes: int = 0,
        result_tokens: int = 0,
        latency_ms: int = 0,
    ) -> str: ...

    async def record_llm_call(
        self,
        *,
        user_id: UUID,
        turn_id: str,
        seq: int,
        purpose: str,
        provider: str,
        model: str,
        prompt_version: str | None,
        request: dict[str, Any],
        response: dict[str, Any],
        prompt_tokens: int | None,
        completion_tokens: int | None,
        total_tokens: int | None,
        latency_ms: int,
        status: str,
        error_code: str | None = None,
        error_message: str | None = None,
        retry_count: int = 0,
        prompt_tokens_estimated: int = 0,
        completion_tokens_estimated: int = 0,
    ) -> str: ...

    async def append_event(
        self,
        *,
        user_id: UUID,
        turn_id: str,
        seq: int,
        kind: str,
        phase: str,
        payload: dict[str, Any],
    ) -> Mapping[str, Any]: ...
