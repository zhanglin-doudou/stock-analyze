"""报告跨层契约：DTO + `ReportStore` 端口（零依赖，不 import review/DB）。

`ReportStore` 只读写 `review.report` 薄元数据；报告正文（Markdown）与执行 trace
不经过此端口——正文写该 turn 的 assistant `chat_message`，trace 写 `chat_*` 表。
实现由 `stock_review.repositories.report.ReportRepository` 提供（顶层注入）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Protocol
from uuid import UUID

REPORT_TYPE_MONTHLY = "monthly"
REPORT_TYPE_ANNUAL = "annual"
REPORT_TYPES: tuple[str, ...] = (REPORT_TYPE_MONTHLY, REPORT_TYPE_ANNUAL)
REPORT_TRIGGERS: tuple[str, ...] = ("manual", "auto")
REPORT_STATUSES: tuple[str, ...] = ("pending", "running", "succeeded", "failed")
# 模板正文最大长度（FR-1.4）；超长一律 422。
REPORT_TEMPLATE_MAX_CHARS = 20_000


@dataclass(frozen=True, slots=True)
class ReportCreateIn:
    """生成请求（API-039）：type 决定月报/年报，period 为 `YYYY-MM` 或 `YYYY`。"""

    report_type: str
    period: str


@dataclass(frozen=True, slots=True)
class ReportListItem:
    """报告列表项（API-040）：不含正文。"""

    report_id: str
    type: str
    period: str
    trigger: str
    status: str
    data_as_of: date | None = None
    error: str | None = None
    created_at: datetime | None = None
    finished_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ReportOut:
    """报告详情（API-041）：含正文 Markdown 与 trace 入口 turn_id。"""

    report_id: str
    type: str
    period: str
    trigger: str
    status: str
    turn_id: str | None = None
    skill_hash: str | None = None
    data_as_of: date | None = None
    error: str | None = None
    created_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    content: str = ""


@dataclass(frozen=True, slots=True)
class ReportTemplateOut:
    """模板读取/写入结果（API-125/126/127）：`is_default` 表示当前用的是内置默认。"""

    type: str
    skill_hash: str
    content: str
    is_default: bool
    updated_at: datetime | None = None


class ReportStore(Protocol):
    """报告薄元数据端口；所有方法显式收 `user_id`（RLS 是第二道防线）。"""

    async def create_pending(
        self,
        *,
        user_id: UUID,
        report_id: str,
        conversation_id: str,
        report_type: str,
        period: str,
        trigger: str,
        skill_hash: str | None = None,
        skill_content: str | None = None,
    ) -> Mapping[str, Any]: ...

    async def bind_turn(self, user_id: UUID, report_id: str, turn_id: str) -> None: ...

    async def mark_running(
        self, user_id: UUID, report_id: str, *, started_at: datetime
    ) -> None: ...

    async def mark_succeeded(
        self,
        user_id: UUID,
        report_id: str,
        *,
        data_as_of: date | None,
        finished_at: datetime,
    ) -> None: ...

    async def mark_failed(
        self, user_id: UUID, report_id: str, *, error: str, finished_at: datetime
    ) -> None: ...

    async def get_for_user(self, user_id: UUID, report_id: str) -> Mapping[str, Any] | None: ...

    async def list_latest_per_period(
        self,
        user_id: UUID,
        report_type: str,
        *,
        limit: int = 2,
        limit_periods: int = 12,
    ) -> Sequence[Mapping[str, Any]]: ...

    async def list_all_for_period(
        self, user_id: UUID, report_type: str, period: str
    ) -> Sequence[Mapping[str, Any]]: ...

    async def get_latest_succeeded_for_period(
        self, user_id: UUID, report_type: str, period: str
    ) -> Mapping[str, Any] | None: ...


__all__ = [
    "REPORT_STATUSES",
    "REPORT_TEMPLATE_MAX_CHARS",
    "REPORT_TRIGGERS",
    "REPORT_TYPES",
    "REPORT_TYPE_ANNUAL",
    "REPORT_TYPE_MONTHLY",
    "ReportCreateIn",
    "ReportListItem",
    "ReportOut",
    "ReportStore",
    "ReportTemplateOut",
]
