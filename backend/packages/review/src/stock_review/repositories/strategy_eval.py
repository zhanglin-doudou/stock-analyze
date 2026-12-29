"""策略评估仓储（P1，迁移 0036）：运行 / 结果 / 证据的持久化操作。

约定：
- 所有方法显式收 `user_id`（多租户第一道防线；RLS 是第二道）。
- 时间由调用方注入（`now`），仓储不取 wall-clock。
- run 只追加状态（queued→running→终态），不改已成功的 summary。
- 读路径只读 P0/P1 本地表，不联网。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import and_, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession
from stock_platform.models import Job

from stock_review.models import (
    MetricResult,
    StrategyDocument,
    StrategyEvalEvidence,
    StrategyEvalResult,
    StrategyEvalRun,
    StrategyRule,
    TradeContext,
)


def _run_dict(row: StrategyEvalRun, *, cancel_requested: bool = False) -> dict[str, Any]:
    return {
        "run_id": row.id,
        "strategy_id": row.strategy_id,
        "strategy_version_id": row.strategy_version_id,
        "period_start": row.period_start,
        "period_end": row.period_end,
        "status": row.status,
        "engine_version": row.engine_version,
        "features_version": row.features_version,
        "rule_catalog_version": row.rule_catalog_version,
        "rules_hash": row.rules_hash,
        "inputs_hash": row.inputs_hash,
        "force": row.force,
        "data_as_of": row.data_as_of,
        "holdings_built_through": row.holdings_built_through,
        "sector_as_of": row.sector_as_of,
        "summary": row.summary,
        "error_code": row.error_code,
        "error_detail": row.error_detail,
        "job_id": row.job_id,
        "cancel_requested": cancel_requested,
        "started_at": row.started_at,
        "finished_at": row.finished_at,
        "created_at": row.created_at,
    }


def _result_dict(row: StrategyEvalResult) -> dict[str, Any]:
    return {
        "result_id": row.id,
        "run_id": row.run_id,
        "rule_id": row.rule_id,
        "verdict": row.verdict,
        "measured_units": row.measured_units,
        "measured_scale": row.measured_scale,
        "threshold_units": row.threshold_units,
        "threshold_scale": row.threshold_scale,
        "threshold_max_units": row.threshold_max_units,
        "threshold_max_scale": row.threshold_max_scale,
        "sample_n": row.sample_n,
        "applicable_n": row.applicable_n,
        "sample_min": row.sample_min,
        "evidence_summary": row.evidence_summary,
        "missing": row.missing,
        "explanation_md": row.explanation_md,
        "computed_at": row.computed_at,
    }


def _evidence_dict(row: StrategyEvalEvidence) -> dict[str, Any]:
    return {
        "evidence_id": row.id,
        "run_id": row.run_id,
        "result_id": row.result_id,
        "rank": row.rank,
        "evidence_type": row.evidence_type,
        "source_id": row.evidence_id,
        "evidence_date": row.evidence_date,
        "label": row.label,
        "value_units": row.value_units,
        "value_scale": row.value_scale,
        "unit": row.unit,
        "value_display": row.value_display,
        "status": row.status,
        "api_path": row.api_path,
        "definition_version": row.definition_version,
        "data_as_of": row.data_as_of,
    }


class StrategyEvalRepository:
    """`review.strategy_eval_*` 读写 + 评估输入指纹所需的只读查询。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ── run ────────────────────────────────────────────────
    async def insert_run(self, **fields: Any) -> dict[str, Any]:
        row = StrategyEvalRun(id=uuid.uuid4(), **fields)
        self.session.add(row)
        await self.session.flush()
        return _run_dict(row)

    async def get_run(self, user_id: uuid.UUID, run_id: uuid.UUID) -> dict[str, Any] | None:
        row = await self.session.scalar(
            select(StrategyEvalRun).where(
                StrategyEvalRun.id == run_id,
                StrategyEvalRun.user_id == user_id,
            )
        )
        if row is None:
            return None
        payload = _run_dict(row)
        if row.job_id:
            flags = await self._cancel_flags(user_id, [str(row.job_id)])
            payload["cancel_requested"] = flags.get(str(row.job_id), False)
        return payload

    async def _cancel_flags(self, user_id: uuid.UUID, job_ids: list[str]) -> dict[str, bool]:
        """`platform.job.cancel_requested` 只读映射（不改 run 状态枚举）。"""
        if not job_ids:
            return {}
        rows = (
            await self.session.execute(
                select(Job.id, Job.cancel_requested).where(
                    Job.user_id == user_id, Job.id.in_(job_ids)
                )
            )
        ).all()
        return {str(job_id): bool(flag) for job_id, flag in rows}

    async def find_succeeded_by_inputs(
        self, user_id: uuid.UUID, strategy_id: uuid.UUID, inputs_hash: str
    ) -> dict[str, Any] | None:
        """同策略 + 同 inputs_hash 的成功 run 才允许复用，禁止跨策略复用。"""
        row = await self.session.scalar(
            select(StrategyEvalRun)
            .where(
                StrategyEvalRun.user_id == user_id,
                StrategyEvalRun.strategy_id == strategy_id,
                StrategyEvalRun.inputs_hash == inputs_hash,
                StrategyEvalRun.status == "succeeded",
            )
            .order_by(StrategyEvalRun.created_at.desc())
            .limit(1)
        )
        return _run_dict(row) if row is not None else None

    async def find_active_run(self, user_id: uuid.UUID) -> dict[str, Any] | None:
        row = await self.session.scalar(
            select(StrategyEvalRun)
            .where(
                StrategyEvalRun.user_id == user_id,
                StrategyEvalRun.status.in_(("queued", "running")),
            )
            .order_by(StrategyEvalRun.created_at.desc())
            .limit(1)
        )
        return _run_dict(row) if row is not None else None

    async def latest_succeeded_run_covering(
        self,
        user_id: uuid.UUID,
        *,
        strategy_id: uuid.UUID | None,
        period_start: date,
        period_end: date,
        active_only: bool = False,
    ) -> dict[str, Any] | None:
        """覆盖给定期间的最新 succeeded run（画像/对比取数，不拼接多个 run）。

        `active_only=True` 供人物画像取数使用：只允许当前 `active` 策略的 run，
        避免归档/草稿策略或历史多激活策略的旧评估污染画像 `rule_consistency`。
        """
        stmt = select(StrategyEvalRun).where(
            StrategyEvalRun.user_id == user_id,
            StrategyEvalRun.status == "succeeded",
            StrategyEvalRun.period_start <= period_start,
            StrategyEvalRun.period_end >= period_end,
        )
        if active_only:
            stmt = stmt.join(
                StrategyDocument, StrategyDocument.id == StrategyEvalRun.strategy_id
            ).where(
                StrategyDocument.user_id == user_id,
                StrategyDocument.status == "active",
            )
        if strategy_id is not None:
            stmt = stmt.where(StrategyEvalRun.strategy_id == strategy_id)
        stmt = stmt.order_by(
            StrategyEvalRun.created_at.desc(),
            StrategyEvalRun.period_end.desc(),
            StrategyEvalRun.id.desc(),
        ).limit(1)
        row = await self.session.scalar(stmt)
        return _run_dict(row) if row is not None else None

    async def latest_succeeded_run_for_version(
        self,
        user_id: uuid.UUID,
        *,
        strategy_id: uuid.UUID,
        strategy_version_id: uuid.UUID,
        period_start: date,
        period_end: date,
    ) -> dict[str, Any] | None:
        """指定策略版本覆盖期间的最新 succeeded run（版本 A/B 对比）。"""
        row = await self.session.scalar(
            select(StrategyEvalRun)
            .where(
                StrategyEvalRun.user_id == user_id,
                StrategyEvalRun.strategy_id == strategy_id,
                StrategyEvalRun.strategy_version_id == strategy_version_id,
                StrategyEvalRun.status == "succeeded",
                StrategyEvalRun.period_start <= period_start,
                StrategyEvalRun.period_end >= period_end,
            )
            .order_by(StrategyEvalRun.created_at.desc())
            .limit(1)
        )
        return _run_dict(row) if row is not None else None

    async def results_with_rules(
        self, user_id: uuid.UUID, run_id: uuid.UUID
    ) -> list[dict[str, Any]]:
        """结果 + 规则元数据（声明 vs 实际、期间/版本对比共用）。"""
        rows = (
            await self.session.execute(
                select(StrategyEvalResult, StrategyRule)
                .join(StrategyRule, StrategyRule.id == StrategyEvalResult.rule_id)
                .where(
                    StrategyEvalResult.user_id == user_id,
                    StrategyEvalResult.run_id == run_id,
                )
                .order_by(StrategyRule.rule_type.asc(), StrategyRule.clause_key.asc())
            )
        ).all()
        payload: list[dict[str, Any]] = []
        for result, rule in rows:
            item = _result_dict(result)
            item.update(
                {
                    "rule_type": rule.rule_type,
                    "clause_key": rule.clause_key,
                    "rule_params": rule.rule_params or {},
                    "unit": rule.unit,
                    "rule_sample_min": rule.sample_min,
                }
            )
            payload.append(item)
        return payload

    async def update_run(
        self, user_id: uuid.UUID, run_id: uuid.UUID, values: dict[str, Any]
    ) -> bool:
        result = await self.session.execute(
            update(StrategyEvalRun)
            .where(StrategyEvalRun.id == run_id, StrategyEvalRun.user_id == user_id)
            .values(**values)
        )
        return bool(getattr(result, "rowcount", 0))

    async def list_runs(
        self,
        user_id: uuid.UUID,
        *,
        strategy_id: uuid.UUID | None,
        status: str | None,
        limit: int,
        cursor: tuple[datetime, uuid.UUID] | None,
    ) -> list[dict[str, Any]]:
        stmt = select(StrategyEvalRun).where(StrategyEvalRun.user_id == user_id)
        if strategy_id is not None:
            stmt = stmt.where(StrategyEvalRun.strategy_id == strategy_id)
        if status is not None:
            stmt = stmt.where(StrategyEvalRun.status == status)
        if cursor is not None:
            created_at, run_id = cursor
            stmt = stmt.where(
                or_(
                    StrategyEvalRun.created_at < created_at,
                    and_(
                        StrategyEvalRun.created_at == created_at,
                        StrategyEvalRun.id < run_id,
                    ),
                )
            )
        stmt = stmt.order_by(StrategyEvalRun.created_at.desc(), StrategyEvalRun.id.desc()).limit(
            limit + 1
        )
        rows = (await self.session.scalars(stmt)).all()
        payloads = [_run_dict(row) for row in rows]
        flags = await self._cancel_flags(user_id, [str(row.job_id) for row in rows if row.job_id])
        for payload in payloads:
            job_id = payload["job_id"]
            payload["cancel_requested"] = flags.get(str(job_id), False) if job_id else False
        return payloads

    # ── result / evidence ──────────────────────────────────
    async def insert_result(self, **fields: Any) -> dict[str, Any]:
        row = StrategyEvalResult(id=uuid.uuid4(), **fields)
        self.session.add(row)
        await self.session.flush()
        return _result_dict(row)

    async def list_results(
        self,
        user_id: uuid.UUID,
        run_id: uuid.UUID,
        *,
        verdict: str | None,
        limit: int,
        cursor: tuple[datetime, uuid.UUID] | None,
    ) -> list[dict[str, Any]]:
        stmt = select(StrategyEvalResult).where(
            StrategyEvalResult.user_id == user_id, StrategyEvalResult.run_id == run_id
        )
        if verdict is not None:
            stmt = stmt.where(StrategyEvalResult.verdict == verdict)
        if cursor is not None:
            computed_at, result_id = cursor
            stmt = stmt.where(
                or_(
                    StrategyEvalResult.computed_at < computed_at,
                    and_(
                        StrategyEvalResult.computed_at == computed_at,
                        StrategyEvalResult.id < result_id,
                    ),
                )
            )
        stmt = stmt.order_by(
            StrategyEvalResult.computed_at.desc(), StrategyEvalResult.id.desc()
        ).limit(limit + 1)
        rows = (await self.session.scalars(stmt)).all()
        return [_result_dict(row) for row in rows]

    async def insert_evidence(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            self.session.add(StrategyEvalEvidence(id=uuid.uuid4(), **row))
        await self.session.flush()

    async def list_evidence(
        self,
        user_id: uuid.UUID,
        run_id: uuid.UUID,
        *,
        result_id: uuid.UUID | None,
        limit: int,
        cursor: tuple[str, int, uuid.UUID] | None,
    ) -> list[dict[str, Any]]:
        stmt = select(StrategyEvalEvidence).where(
            StrategyEvalEvidence.user_id == user_id, StrategyEvalEvidence.run_id == run_id
        )
        if result_id is not None:
            stmt = stmt.where(StrategyEvalEvidence.result_id == result_id)
        if cursor is not None:
            cursor_result, cursor_rank, cursor_id = cursor
            stmt = stmt.where(
                tuple_(
                    StrategyEvalEvidence.result_id,
                    StrategyEvalEvidence.rank,
                    StrategyEvalEvidence.id,
                )
                > tuple_(
                    uuid.UUID(cursor_result),
                    cursor_rank,
                    cursor_id,
                )
            )
        stmt = stmt.order_by(
            StrategyEvalEvidence.result_id.asc(),
            StrategyEvalEvidence.rank.asc(),
            StrategyEvalEvidence.id.asc(),
        ).limit(limit + 1)
        rows = (await self.session.scalars(stmt)).all()
        return [_evidence_dict(row) for row in rows]

    # ── 输入指纹辅助（只读 P0/P1 本地表）────────────────────
    async def context_fingerprints(
        self, user_id: uuid.UUID, *, date_from: date, date_to: date
    ) -> list[str]:
        """期间内上下文行的 `bars_fingerprint` 去重（非 orphan）。"""
        rows = await self.session.scalars(
            select(TradeContext.bars_fingerprint)
            .where(
                TradeContext.user_id == user_id,
                TradeContext.trade_date >= date_from,
                TradeContext.trade_date <= date_to,
                TradeContext.status != "orphan",
            )
            .distinct()
            .order_by(TradeContext.bars_fingerprint)
        )
        return list(rows)

    async def metric_definition_versions(self, user_id: uuid.UUID) -> dict[str, str]:
        """`metric_result` 中出现过的口径版本（逗号连接），作为 inputs_hash 的组成。"""
        rows = await self.session.scalars(
            select(MetricResult.definition_version)
            .where(MetricResult.user_id == user_id)
            .distinct()
            .order_by(MetricResult.definition_version)
        )
        versions = list(rows)
        return {"metric_result": ",".join(versions)} if versions else {}


__all__ = ["StrategyEvalRepository"]
