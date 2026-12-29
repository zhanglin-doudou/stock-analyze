"""认知策略仓储（P1，迁移 0035）：文档 / 版本 / 规则的持久化操作。

约定：
- 所有方法显式收 `user_id`（多租户第一道防线；RLS 是第二道）。
- 时间由调用方注入（`now`），仓储不取 wall-clock。
- 乐观锁：`update_*` 的 WHERE 带 `version = :expected`，0 行由应用层转 409。
- 正文/规则只读查询不返回 ORM 关系图，避免隐式懒加载。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from stock_review.models import StrategyDocument, StrategyDocumentVersion, StrategyRule


def _document_dict(row: StrategyDocument) -> dict[str, Any]:
    return {
        "strategy_id": row.id,
        "title": row.title,
        "template_code": row.template_code,
        "status": row.status,
        "current_version_no": row.current_version_no,
        "current_version_id": row.current_version_id,
        "content_sha256": row.content_sha256,
        "archived_at": row.archived_at,
        "version": row.version,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _version_dict(row: StrategyDocumentVersion, *, include_content: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "version_id": row.id,
        "strategy_id": row.strategy_id,
        "version_no": row.version_no,
        "content_sha256": row.content_sha256,
        "content_bytes": row.content_bytes,
        "change_note": row.change_note,
        "extraction_status": row.extraction_status,
        "extraction_summary": row.extraction_summary or {},
        "extraction_error_code": row.extraction_error_code,
        "created_at": row.created_at,
    }
    if include_content:
        payload["content_md"] = row.content_md
    return payload


def _rule_dict(row: StrategyRule) -> dict[str, Any]:
    return {
        "rule_id": row.id,
        "rule_key": row.rule_key,
        "rule_version": row.rule_version,
        "rule_type": row.rule_type,
        "clause_key": row.clause_key,
        "status": row.status,
        "threshold_units": row.threshold_units,
        "threshold_scale": row.threshold_scale,
        "threshold_max_units": row.threshold_max_units,
        "threshold_max_scale": row.threshold_max_scale,
        "unit": row.unit,
        "sample_min": row.sample_min,
        "confidence_ppm": row.confidence_ppm,
        "source_version_id": row.source_version_id,
        "source_span": row.source_span,
        "source_quote": row.source_quote,
        "explanation_md": row.explanation_md,
        "rule_params_hash": row.rule_params_hash,
        "rule_params": row.rule_params,
        "manual_edited": row.manual_edited,
        "reconfirm_required": row.reconfirm_required,
        "confirmed_at": row.confirmed_at,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


class StrategyRepository:
    """`review.strategy_document*` / `strategy_rule` 读写。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ── 文档 ──────────────────────────────────────────────
    async def create_document(
        self,
        *,
        user_id: uuid.UUID,
        title: str,
        template_code: str | None,
        now: datetime,
    ) -> dict[str, Any]:
        row = StrategyDocument(
            id=uuid.uuid4(),
            user_id=user_id,
            title=title,
            template_code=template_code,
            status="draft",
            current_version_no=0,
            version=1,
            created_at=now,
            updated_at=now,
        )
        self.session.add(row)
        await self.session.flush()
        return _document_dict(row)

    async def get_document(self, user_id: uuid.UUID, strategy_id: uuid.UUID) -> dict[str, Any] | None:
        row = await self.session.scalar(
            select(StrategyDocument).where(
                StrategyDocument.id == strategy_id,
                StrategyDocument.user_id == user_id,
            )
        )
        return _document_dict(row) if row is not None else None

    async def other_active_document(
        self, user_id: uuid.UUID, strategy_id: uuid.UUID
    ) -> dict[str, Any] | None:
        """同用户除当前文档外的 active 策略（单激活冲突校验）。"""
        row = await self.session.scalar(
            select(StrategyDocument)
            .where(
                StrategyDocument.user_id == user_id,
                StrategyDocument.status == "active",
                StrategyDocument.id != strategy_id,
            )
            .order_by(StrategyDocument.updated_at.desc(), StrategyDocument.id.desc())
            .limit(1)
        )
        return _document_dict(row) if row is not None else None

    async def list_documents(
        self,
        user_id: uuid.UUID,
        *,
        status: str | None,
        limit: int,
        cursor: tuple[datetime, uuid.UUID] | None,
    ) -> list[dict[str, Any]]:
        stmt = select(StrategyDocument).where(StrategyDocument.user_id == user_id)
        if status is not None:
            stmt = stmt.where(StrategyDocument.status == status)
        if cursor is not None:
            updated_at, strategy_id = cursor
            stmt = stmt.where(
                or_(
                    StrategyDocument.updated_at < updated_at,
                    and_(
                        StrategyDocument.updated_at == updated_at,
                        StrategyDocument.id < strategy_id,
                    ),
                )
            )
        stmt = stmt.order_by(
            StrategyDocument.updated_at.desc(), StrategyDocument.id.desc()
        ).limit(limit + 1)
        rows = (await self.session.scalars(stmt)).all()
        return [_document_dict(row) for row in rows]

    async def add_version(
        self,
        *,
        user_id: uuid.UUID,
        strategy_id: uuid.UUID,
        version_no: int,
        content_md: str,
        content_sha256: str,
        content_bytes: int,
        change_note: str | None,
    ) -> dict[str, Any]:
        row = StrategyDocumentVersion(
            id=uuid.uuid4(),
            user_id=user_id,
            strategy_id=strategy_id,
            version_no=version_no,
            content_md=content_md,
            content_sha256=content_sha256,
            content_bytes=content_bytes,
            change_note=change_note,
            extraction_status="none",
        )
        self.session.add(row)
        await self.session.flush()
        return _version_dict(row, include_content=True)

    async def set_initial_version(
        self,
        *,
        user_id: uuid.UUID,
        strategy_id: uuid.UUID,
        version_id: uuid.UUID,
        version_no: int,
        content_sha256: str,
        now: datetime,
    ) -> bool:
        """建文档时回填 v1（不额外 +1：创建本身即 version=1）。"""
        result = await self.session.execute(
            update(StrategyDocument)
            .where(
                StrategyDocument.id == strategy_id,
                StrategyDocument.user_id == user_id,
                StrategyDocument.version == 1,
                StrategyDocument.current_version_no == 0,
            )
            .values(
                current_version_id=version_id,
                current_version_no=version_no,
                content_sha256=content_sha256,
                updated_at=now,
            )
        )
        return bool(getattr(result, "rowcount", 0))

    async def publish_version(
        self,
        *,
        user_id: uuid.UUID,
        strategy_id: uuid.UUID,
        expected_version: int,
        version_id: uuid.UUID,
        version_no: int,
        content_sha256: str,
        now: datetime,
    ) -> bool:
        """把新版本设为当前版本，同时 `version+1`；0 行 = 并发冲突。"""
        result = await self.session.execute(
            update(StrategyDocument)
            .where(
                StrategyDocument.id == strategy_id,
                StrategyDocument.user_id == user_id,
                StrategyDocument.version == expected_version,
                StrategyDocument.status != "archived",
            )
            .values(
                current_version_id=version_id,
                current_version_no=version_no,
                content_sha256=content_sha256,
                version=StrategyDocument.version + 1,
                updated_at=now,
            )
        )
        return bool(getattr(result, "rowcount", 0))

    async def set_status(
        self,
        *,
        user_id: uuid.UUID,
        strategy_id: uuid.UUID,
        expected_version: int,
        expected_status: str,
        new_status: str,
        now: datetime,
    ) -> bool:
        """状态变更（激活/归档）；WHERE 同时锁定 status，避免并发双写。"""
        values: dict[str, Any] = {
            "status": new_status,
            "version": StrategyDocument.version + 1,
            "updated_at": now,
        }
        if new_status == "archived":
            values["archived_at"] = now
        result = await self.session.execute(
            update(StrategyDocument)
            .where(
                StrategyDocument.id == strategy_id,
                StrategyDocument.user_id == user_id,
                StrategyDocument.version == expected_version,
                StrategyDocument.status == expected_status,
            )
            .values(**values)
        )
        return bool(getattr(result, "rowcount", 0))

    async def versions(
        self,
        user_id: uuid.UUID,
        strategy_id: uuid.UUID,
        *,
        limit: int,
        cursor: int | None,
    ) -> list[dict[str, Any]]:
        stmt = select(StrategyDocumentVersion).where(
            StrategyDocumentVersion.user_id == user_id,
            StrategyDocumentVersion.strategy_id == strategy_id,
        )
        if cursor is not None:
            stmt = stmt.where(StrategyDocumentVersion.version_no < cursor)
        stmt = stmt.order_by(StrategyDocumentVersion.version_no.desc()).limit(limit + 1)
        rows = (await self.session.scalars(stmt)).all()
        return [_version_dict(row, include_content=False) for row in rows]

    async def version_by_no(
        self, user_id: uuid.UUID, strategy_id: uuid.UUID, version_no: int
    ) -> dict[str, Any] | None:
        row = await self.session.scalar(
            select(StrategyDocumentVersion).where(
                StrategyDocumentVersion.user_id == user_id,
                StrategyDocumentVersion.strategy_id == strategy_id,
                StrategyDocumentVersion.version_no == version_no,
            )
        )
        return _version_dict(row, include_content=True) if row is not None else None

    async def version_by_id(
        self,
        user_id: uuid.UUID,
        strategy_id: uuid.UUID,
        version_id: uuid.UUID,
        *,
        include_content: bool = True,
    ) -> dict[str, Any] | None:
        """按 `version_id` 取版本（抽取入口；必须同时属于该文档与本人）。"""
        row = await self.session.scalar(
            select(StrategyDocumentVersion).where(
                StrategyDocumentVersion.id == version_id,
                StrategyDocumentVersion.user_id == user_id,
                StrategyDocumentVersion.strategy_id == strategy_id,
            )
        )
        return _version_dict(row, include_content=include_content) if row is not None else None

    async def update_version_extraction(
        self,
        *,
        user_id: uuid.UUID,
        strategy_id: uuid.UUID,
        version_id: uuid.UUID,
        status: str,
        job_id: str | None = None,
        summary: dict[str, Any] | None = None,
        meta: dict[str, Any] | None = None,
        error_code: str | None = None,
    ) -> bool:
        """更新版本抽取状态（pending/succeeded/failed）；0 行 = 版本已被删除/越权。"""
        values: dict[str, Any] = {
            "extraction_status": status,
            "extraction_error_code": error_code,
        }
        if job_id is not None:
            values["extraction_job_id"] = job_id
        if summary is not None:
            values["extraction_summary"] = summary
        if meta is not None:
            values["extraction_meta"] = meta
        result = await self.session.execute(
            update(StrategyDocumentVersion)
            .where(
                StrategyDocumentVersion.id == version_id,
                StrategyDocumentVersion.user_id == user_id,
                StrategyDocumentVersion.strategy_id == strategy_id,
            )
            .values(**values)
        )
        return bool(getattr(result, "rowcount", 0))

    # ── 规则（16b 写入；16a 只读计数/列表）────────────────
    async def rule_counts(
        self, user_id: uuid.UUID, strategy_id: uuid.UUID
    ) -> dict[str, int]:
        rows = await self.session.execute(
            select(StrategyRule.status, func.count())
            .where(
                StrategyRule.user_id == user_id,
                StrategyRule.strategy_id == strategy_id,
            )
            .group_by(StrategyRule.status)
        )
        return {status: int(count) for status, count in rows.all()}

    async def rules(
        self, user_id: uuid.UUID, strategy_id: uuid.UUID
    ) -> list[dict[str, Any]]:
        rows = (
            await self.session.scalars(
                select(StrategyRule)
                .where(
                    StrategyRule.user_id == user_id,
                    StrategyRule.strategy_id == strategy_id,
                )
                .order_by(StrategyRule.rule_type, StrategyRule.clause_key)
            )
        ).all()
        return [_rule_dict(row) for row in rows]

    async def confirmed_rule_count(
        self, user_id: uuid.UUID, strategy_id: uuid.UUID
    ) -> int:
        return int(
            await self.session.scalar(
                select(func.count()).where(
                    StrategyRule.user_id == user_id,
                    StrategyRule.strategy_id == strategy_id,
                    StrategyRule.status == "confirmed",
                )
            )
            or 0
        )

    # ── 规则写入（16b：抽取/编辑/确认/拒绝/手工创建）────────
    async def rules_for_version(
        self, user_id: uuid.UUID, strategy_id: uuid.UUID, version_id: uuid.UUID
    ) -> list[dict[str, Any]]:
        rows = (
            await self.session.scalars(
                select(StrategyRule)
                .where(
                    StrategyRule.user_id == user_id,
                    StrategyRule.strategy_id == strategy_id,
                    StrategyRule.source_version_id == version_id,
                )
                .order_by(StrategyRule.clause_key, StrategyRule.rule_version)
            )
        ).all()
        return [_rule_dict(row) for row in rows]

    async def list_rules(
        self,
        user_id: uuid.UUID,
        strategy_id: uuid.UUID,
        *,
        status: str | None,
        version_id: uuid.UUID | None,
        limit: int,
        cursor: tuple[datetime, uuid.UUID] | None,
    ) -> list[dict[str, Any]]:
        stmt = select(StrategyRule).where(
            StrategyRule.user_id == user_id, StrategyRule.strategy_id == strategy_id
        )
        if status is not None:
            stmt = stmt.where(StrategyRule.status == status)
        if version_id is not None:
            stmt = stmt.where(StrategyRule.source_version_id == version_id)
        if cursor is not None:
            created_at, rule_id = cursor
            stmt = stmt.where(
                or_(
                    StrategyRule.created_at < created_at,
                    and_(StrategyRule.created_at == created_at, StrategyRule.id < rule_id),
                )
            )
        stmt = stmt.order_by(
            StrategyRule.created_at.desc(), StrategyRule.id.desc()
        ).limit(limit + 1)
        rows = (await self.session.scalars(stmt)).all()
        return [_rule_dict(row) for row in rows]

    async def rule_by_id(
        self, user_id: uuid.UUID, strategy_id: uuid.UUID, rule_id: uuid.UUID
    ) -> dict[str, Any] | None:
        row = await self.session.scalar(
            select(StrategyRule).where(
                StrategyRule.id == rule_id,
                StrategyRule.user_id == user_id,
                StrategyRule.strategy_id == strategy_id,
            )
        )
        return _rule_dict(row) if row is not None else None

    async def insert_rule(self, **fields: Any) -> dict[str, Any]:
        row = StrategyRule(id=uuid.uuid4(), **fields)
        self.session.add(row)
        await self.session.flush()
        return _rule_dict(row)

    async def update_rule(
        self,
        *,
        user_id: uuid.UUID,
        strategy_id: uuid.UUID,
        rule_id: uuid.UUID,
        values: dict[str, Any],
    ) -> bool:
        result = await self.session.execute(
            update(StrategyRule)
            .where(
                StrategyRule.id == rule_id,
                StrategyRule.user_id == user_id,
                StrategyRule.strategy_id == strategy_id,
            )
            .values(**values)
        )
        return bool(getattr(result, "rowcount", 0))

    async def delete_rule(
        self, user_id: uuid.UUID, strategy_id: uuid.UUID, rule_id: uuid.UUID
    ) -> bool:
        result = await self.session.execute(
            delete(StrategyRule).where(
                StrategyRule.id == rule_id,
                StrategyRule.user_id == user_id,
                StrategyRule.strategy_id == strategy_id,
            )
        )
        return bool(getattr(result, "rowcount", 0))


__all__ = ["StrategyRepository"]
