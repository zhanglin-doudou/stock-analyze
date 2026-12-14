"""`load_report`：读取本人某期最新成功报告正文（只读，正文来自 assistant chat_message）。

- 期间解析用注入 `Clock`（禁止 wall-clock）；`last_month`/`prev_year`/`latest` 相对今天。
- 无报告/期间非法/正文缺失一律返回结构化 `found=false`，不抛异常（工具降级）。
- 正文超字符预算时截断并标记 `truncated=true`，避免挤爆上下文。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date
from typing import Any

from stock_contracts.chat.dto import ToolResult
from stock_contracts.chat.enums import ToolName
from stock_platform.repositories.chat import ChatRepository

from stock_review.repositories.report import ReportRepository

from ._common import ToolContext, make_citation, ok

_MONTHLY_RE = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])$")
_ANNUAL_RE = re.compile(r"^\d{4}$")
_REPORT_TYPES = ("monthly", "annual")


def resolve_report_period(report_type: str, period: Any, today: date) -> str | None:
    """把工具入参 period 解析成具体期间；非法/类型不匹配返回 None。"""
    value = str(period).strip() if period is not None else ""
    if report_type == "monthly":
        if value in ("latest", "last_month"):
            year, month = today.year, today.month - 1
            if month == 0:
                year, month = year - 1, 12
            return f"{year:04d}-{month:02d}"
        if value == "prev_year":
            return None
        return value if _MONTHLY_RE.match(value) else None
    if report_type == "annual":
        if value in ("latest", "prev_year"):
            return f"{today.year - 1:04d}"
        if value == "last_month":
            return None
        return value if _ANNUAL_RE.match(value) else None
    return None


def _not_found(report_type: str, period: str, reason: str) -> ToolResult:
    return ok(
        ToolName.LOAD_REPORT,
        data={
            "found": False,
            "type": report_type,
            "period": period,
            "reason": reason,
        },
    )


async def run(ctx: ToolContext, args: Mapping[str, Any], *, prefix: str) -> ToolResult:
    report_type = str(args.get("type") or "").strip()
    if report_type not in _REPORT_TYPES:
        return _not_found(report_type, str(args.get("period") or ""), "invalid_type")

    raw_period = args.get("period")
    period = resolve_report_period(report_type, raw_period, ctx.clock.today())
    if period is None:
        return _not_found(report_type, str(raw_period or ""), "invalid_period")

    row = await ReportRepository(ctx.session).get_latest_succeeded_for_period(
        ctx.user_id, report_type, period
    )
    turn_id = row.get("turn_id") if row else None
    if row is None or not turn_id:
        return _not_found(report_type, period, "not_found")

    message = await ChatRepository(ctx.session).assistant_message_for_turn(ctx.user_id, turn_id)
    content = (message or {}).get("content") or ""
    if not content.strip():
        return _not_found(report_type, period, "content_missing")

    budget = max(0, ctx.settings.report_load_max_content_chars)
    truncated = len(content) > budget
    if truncated:
        content = content[:budget] + f"\n\n…（正文超过 {budget} 字，已截断）"

    generated_at = row.get("finished_at") or row.get("created_at")
    data_as_of = row.get("data_as_of")
    citation = make_citation(
        prefix=prefix,
        index=1,
        label="报告期",
        value=period,
        endpoint=f"GET /api/v1/reports/{row['report_id']}",
        params={"type": report_type, "period": period},
        definition_version=None,
        data_as_of=data_as_of,
    )
    return ok(
        ToolName.LOAD_REPORT,
        data={
            "found": True,
            "type": report_type,
            "period": row["period"],
            "generated_at": generated_at.isoformat() if generated_at else None,
            "skill_hash": row.get("skill_hash"),
            "turn_id": turn_id,
            "content": content,
            "truncated": truncated,
        },
        citations=[citation] if citation else None,
        data_as_of=data_as_of,
        row_count=1,
    )


__all__ = ["resolve_report_period", "run"]
