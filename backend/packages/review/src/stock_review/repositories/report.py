"""报告仓储（2026-12-13）：薄元数据 / 模板副本 / 调度事件。

约定：
- 所有方法显式收 `user_id`（多租户第一道防线；RLS 是第二道）。
- 正文与 trace 不经过本仓储：正文写该 turn 的 assistant `chat_message`，
  trace 写 `chat_tool_call`/`chat_llm_call`/`chat_turn_event`。
- 时间由调用方注入（`started_at`/`finished_at`），仓储不取 wall-clock。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from stock_review.models import PromptTemplate, Report, ReportScheduleEvent


def _report_dict(row: Report) -> dict[str, Any]:
    return {
        "report_id": row.report_id,
        "user_id": str(row.user_id),
        "conversation_id": row.conversation_id,
        "turn_id": row.turn_id,
        "type": row.type,
        "period": row.period,
        "trigger": row.trigger,
        "status": row.status,
        "skill_hash": row.skill_hash,
        "data_as_of": row.data_as_of,
        "error": row.error,
        "created_at": row.created_at,
        "started_at": row.started_at,
        "finished_at": row.finished_at,
    }


def _template_dict(row: PromptTemplate) -> dict[str, Any]:
    return {
        "user_id": str(row.user_id),
        "purpose": row.purpose,
        "template_key": row.template_key,
        "content_hash": row.content_hash,
        "content": row.content,
        "updated_at": row.updated_at,
    }


class ReportRepository:
    """`review.report` 薄元数据读写 + 自动报告硬去重。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create_pending(
        self,
        *,
        user_id: uuid.UUID,
        report_id: str,
        conversation_id: str,
        report_type: str,
        period: str,
        trigger: str,
        status: str = "pending",
        skill_hash: str | None = None,
        skill_content: str | None = None,
    ) -> dict[str, Any]:
        row = Report(
            report_id=report_id,
            user_id=user_id,
            conversation_id=conversation_id,
            type=report_type,
            period=period,
            trigger=trigger,
            status=status,
            skill_hash=skill_hash,
            skill_content=skill_content,
        )
        self.session.add(row)
        await self.session.flush()
        return _report_dict(row)

    async def create_auto_if_absent(
        self,
        *,
        user_id: uuid.UUID,
        report_id: str,
        conversation_id: str,
        report_type: str,
        period: str,
        skill_hash: str | None = None,
        skill_content: str | None = None,
    ) -> dict[str, Any] | None:
        """自动报告占位：命中 `uq_report_auto` 部分唯一索引则返回 None（先占位再入队）。"""
        stmt = (
            pg_insert(Report)
            .values(
                report_id=report_id,
                user_id=user_id,
                conversation_id=conversation_id,
                type=report_type,
                period=period,
                trigger="auto",
                status="pending",
                skill_hash=skill_hash,
                skill_content=skill_content,
            )
            .on_conflict_do_nothing(
                index_elements=["user_id", "type", "period"],
                index_where=text("trigger = 'auto' AND status <> 'failed'"),
            )
            .returning(Report.report_id)
        )
        inserted = await self.session.scalar(stmt)
        if inserted is None:
            return None
        row = await self.session.scalar(
            select(Report).where(Report.user_id == user_id, Report.report_id == report_id)
        )
        return None if row is None else _report_dict(row)

    async def bind_turn(self, user_id: uuid.UUID, report_id: str, turn_id: str) -> None:
        await self.session.execute(
            update(Report)
            .where(Report.user_id == user_id, Report.report_id == report_id)
            .values(turn_id=turn_id)
        )

    async def mark_running(
        self, user_id: uuid.UUID, report_id: str, *, started_at: datetime
    ) -> None:
        await self.session.execute(
            update(Report)
            .where(Report.user_id == user_id, Report.report_id == report_id)
            .values(status="running", started_at=started_at)
        )

    async def mark_succeeded(
        self,
        user_id: uuid.UUID,
        report_id: str,
        *,
        data_as_of: date | None,
        finished_at: datetime,
    ) -> None:
        await self.session.execute(
            update(Report)
            .where(Report.user_id == user_id, Report.report_id == report_id)
            .values(status="succeeded", data_as_of=data_as_of, finished_at=finished_at)
        )

    async def mark_failed(
        self, user_id: uuid.UUID, report_id: str, *, error: str, finished_at: datetime
    ) -> None:
        await self.session.execute(
            update(Report)
            .where(Report.user_id == user_id, Report.report_id == report_id)
            .values(status="failed", error=error, finished_at=finished_at)
        )

    async def get_for_user(self, user_id: uuid.UUID, report_id: str) -> dict[str, Any] | None:
        row = await self.session.scalar(
            select(Report).where(Report.user_id == user_id, Report.report_id == report_id)
        )
        return None if row is None else _report_dict(row)

    async def get_latest_succeeded_for_period(
        self, user_id: uuid.UUID, report_type: str, period: str
    ) -> dict[str, Any] | None:
        row = await self.session.scalar(
            select(Report)
            .where(
                Report.user_id == user_id,
                Report.type == report_type,
                Report.period == period,
                Report.status == "succeeded",
            )
            .order_by(Report.created_at.desc(), Report.report_id.desc())
            .limit(1)
        )
        return None if row is None else _report_dict(row)

    async def has_auto_report(self, user_id: uuid.UUID, report_type: str, period: str) -> bool:
        exists = await self.session.scalar(
            select(func.count())
            .select_from(Report)
            .where(
                Report.user_id == user_id,
                Report.type == report_type,
                Report.period == period,
                Report.trigger == "auto",
                Report.status != "failed",
            )
        )
        return bool(exists)

    async def list_reports(
        self,
        user_id: uuid.UUID,
        report_type: str,
        *,
        period: str | None = None,
        include_all: bool = False,
        per_period: int = 2,
        limit_periods: int = 12,
    ) -> list[dict[str, Any]]:
        """按 period 倒序分组；每个 period 默认取最新 `per_period` 份。

        只返回最近 `limit_periods` 个 period，防止无界扫描（`include_all` 只放宽
        组内份数，不放宽 period 数）。
        """
        ranked = select(
            Report,
            func.row_number()
            .over(
                partition_by=Report.period,
                order_by=[Report.created_at.desc(), Report.report_id.desc()],
            )
            .label("rn"),
        ).where(Report.user_id == user_id, Report.type == report_type)
        if period is not None:
            ranked = ranked.where(Report.period == period)
        subq = ranked.subquery()

        periods_stmt = (
            select(subq.c.period)
            .where(subq.c.user_id == user_id)
            .distinct()
            .order_by(subq.c.period.desc())
            .limit(limit_periods)
        )
        recent_periods = list(await self.session.scalars(periods_stmt))
        if not recent_periods:
            return []

        stmt = select(subq).where(subq.c.period.in_(recent_periods))
        if not include_all:
            stmt = stmt.where(subq.c.rn <= per_period)
        stmt = stmt.order_by(subq.c.period.desc(), subq.c.rn)
        rows = (await self.session.execute(stmt)).mappings().all()
        return [
            {
                "report_id": row["report_id"],
                "type": row["type"],
                "period": row["period"],
                "trigger": row["trigger"],
                "status": row["status"],
                "skill_hash": row["skill_hash"],
                "turn_id": row["turn_id"],
                "data_as_of": row["data_as_of"],
                "error": row["error"],
                "created_at": row["created_at"],
                "finished_at": row["finished_at"],
            }
            for row in rows
        ]

    async def list_latest_per_period(
        self,
        user_id: uuid.UUID,
        report_type: str,
        *,
        limit: int = 2,
        limit_periods: int = 12,
    ) -> list[dict[str, Any]]:
        return await self.list_reports(
            user_id,
            report_type,
            per_period=limit,
            limit_periods=limit_periods,
        )

    async def list_all_for_period(
        self, user_id: uuid.UUID, report_type: str, period: str
    ) -> list[dict[str, Any]]:
        return await self.list_reports(
            user_id,
            report_type,
            period=period,
            include_all=True,
            limit_periods=1,
        )


class PromptTemplateRepository:
    """`review.prompt_template` 用户副本读写（无行即回退默认模板）。

    按 `(user_id, purpose, template_key)` 隔离；`report` 与 `persona` 行互不影响。
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(
        self, user_id: uuid.UUID, purpose: str, template_key: str
    ) -> dict[str, Any] | None:
        row = await self.session.scalar(
            select(PromptTemplate).where(
                PromptTemplate.user_id == user_id,
                PromptTemplate.purpose == purpose,
                PromptTemplate.template_key == template_key,
            )
        )
        return None if row is None else _template_dict(row)

    async def get_for_update(
        self, user_id: uuid.UUID, purpose: str, template_key: str
    ) -> dict[str, Any] | None:
        """悲观锁读当前用户行（乐观锁 CAS 写入在同一事务内使用）。"""
        row = await self.session.scalar(
            select(PromptTemplate)
            .where(
                PromptTemplate.user_id == user_id,
                PromptTemplate.purpose == purpose,
                PromptTemplate.template_key == template_key,
            )
            .with_for_update()
        )
        return None if row is None else _template_dict(row)

    async def upsert(
        self,
        *,
        user_id: uuid.UUID,
        purpose: str,
        template_key: str,
        content_hash: str,
        content: str,
        updated_at: datetime,
    ) -> dict[str, Any]:
        stmt = (
            pg_insert(PromptTemplate)
            .values(
                user_id=user_id,
                purpose=purpose,
                template_key=template_key,
                content_hash=content_hash,
                content=content,
                updated_at=updated_at,
            )
            .on_conflict_do_update(
                index_elements=["user_id", "purpose", "template_key"],
                set_={
                    "content_hash": content_hash,
                    "content": content,
                    "updated_at": updated_at,
                },
            )
        )
        await self.session.execute(stmt)
        row = await self.session.scalar(
            select(PromptTemplate).where(
                PromptTemplate.user_id == user_id,
                PromptTemplate.purpose == purpose,
                PromptTemplate.template_key == template_key,
            )
        )
        assert row is not None
        return _template_dict(row)

    async def delete(self, user_id: uuid.UUID, purpose: str, template_key: str) -> None:
        await self.session.execute(
            delete(PromptTemplate).where(
                PromptTemplate.user_id == user_id,
                PromptTemplate.purpose == purpose,
                PromptTemplate.template_key == template_key,
            )
        )


class ReportScheduleEventRepository:
    """`review.report_schedule_event`：enqueued / missed 事件留痕（状态接口数据源）。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def record(
        self,
        *,
        user_id: uuid.UUID,
        report_type: str,
        period: str,
        event: str,
        reason: str | None = None,
    ) -> None:
        await self.session.execute(
            insert(ReportScheduleEvent).values(
                user_id=user_id,
                type=report_type,
                period=period,
                event=event,
                reason=reason,
            )
        )

    async def has_event(
        self, user_id: uuid.UUID, report_type: str, period: str, event: str
    ) -> bool:
        """同一 (用户, 类型, period, 事件) 只记一次（missed 幂等）。"""
        exists = await self.session.scalar(
            select(func.count())
            .select_from(ReportScheduleEvent)
            .where(
                ReportScheduleEvent.user_id == user_id,
                ReportScheduleEvent.type == report_type,
                ReportScheduleEvent.period == period,
                ReportScheduleEvent.event == event,
            )
        )
        return bool(exists)

    async def list_recent(self, user_id: uuid.UUID, *, limit: int = 20) -> list[dict[str, Any]]:
        rows = (
            await self.session.scalars(
                select(ReportScheduleEvent)
                .where(ReportScheduleEvent.user_id == user_id)
                .order_by(ReportScheduleEvent.created_at.desc(), ReportScheduleEvent.id.desc())
                .limit(limit)
            )
        ).all()
        return [
            {
                "type": row.type,
                "period": row.period,
                "event": row.event,
                "reason": row.reason,
                "created_at": row.created_at,
            }
            for row in rows
        ]

    async def latest_missed(self, user_id: uuid.UUID) -> dict[str, Any] | None:
        row = await self.session.scalar(
            select(ReportScheduleEvent)
            .where(
                ReportScheduleEvent.user_id == user_id,
                ReportScheduleEvent.event == "missed",
            )
            .order_by(ReportScheduleEvent.created_at.desc(), ReportScheduleEvent.id.desc())
            .limit(1)
        )
        if row is None:
            return None
        return {
            "type": row.type,
            "period": row.period,
            "reason": row.reason,
            "created_at": row.created_at,
        }


__all__ = [
    "PromptTemplateRepository",
    "ReportRepository",
    "ReportScheduleEventRepository",
]
