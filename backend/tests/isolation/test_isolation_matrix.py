"""越权负向矩阵（Architecture §14.2 / DEV-PLAN P1-16）。

一期每个业务端点都要在"别人的资源"上返回 404（不泄露存在性），
且 `admin` 角色（运维）不得读写业务明细 → 403 `ADMIN_CANNOT_READ_TRADES`。
未携带凭证 → 401。

与 `backend/tests/api/` 下逐端点的正向/越权用例互补：这里只做**矩阵化**的
横向覆盖，参数化保证"新增端点忘记加归属校验"能被立刻发现。
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from stock_contracts.errors import ErrorCode
from stock_ledger.models import ImportBatch, ImportPreview, ImportTemplate, SummaryRule, Trade
from stock_platform.models import ApiToken, AuditLog, ChatConversation, ChatTurn, Job, JobEvent
from stock_review.application.assets import ASSET_DEFINITION_VERSION
from stock_review.models import Report

pytestmark = [pytest.mark.isolation, pytest.mark.api]


# ── 直接落库的脚手架（owner 身份，绕过 RLS）──────────────────


async def _seed_trade(
    engine: AsyncEngine,
    *,
    user_id: uuid.UUID,
    amount_units: int = 1_000_000,
    cash_balance_units: int | None = None,
) -> str:
    trade_id = f"trd_{uuid.uuid4().hex[:12]}"
    async with AsyncSession(engine) as session:
        session.add(
            Trade(
                id=trade_id,
                user_id=user_id,
                batch_id=None,
                trade_date=date(2026, 6, 15),
                security_code="600519",
                security_name="贵州茅台",
                side="buy",
                quantity_units=1_000_000,
                price_units=1_000_000,
                amount_units=amount_units,
                commission_units=0,
                stamp_tax_units=0,
                other_fee_units=0,
                cash_balance_units=cash_balance_units,
                cash_balance_available=cash_balance_units is not None,
                occurrence_idx=0,
                source="import",
                version=1,
                dedupe_key=f"600519:{uuid.uuid4().hex[:10]}",
            )
        )
        await session.commit()
    return trade_id


async def _seed_batch(engine: AsyncEngine, *, user_id: uuid.UUID) -> str:
    batch_id = f"bat_{uuid.uuid4().hex[:12]}"
    async with AsyncSession(engine) as session:
        session.add(
            ImportBatch(
                id=batch_id,
                user_id=user_id,
                preview_id=None,
                status="succeeded",
                mode="full",
                broker="huatai",
                file_name="bill.csv",
                file_sha256="0" * 64,
                file_bytes=128,
                parsed_count=1,
                inserted_count=1,
                skipped_count=0,
                quarantined_count=0,
                columns={"成交日期": "trade_date"},
                warnings=[],
                assumptions={},
                ranges={},
            )
        )
        await session.commit()
    return batch_id


async def _seed_preview(engine: AsyncEngine, *, user_id: uuid.UUID) -> str:
    preview_id = f"prv_{uuid.uuid4().hex[:12]}"
    async with AsyncSession(engine) as session:
        session.add(
            ImportPreview(
                id=preview_id,
                user_id=user_id,
                file_name="bill.csv",
                file_sha256=uuid.uuid4().hex * 2,
                file_bytes=128,
                object_key=f"tests/{preview_id}.csv",
                expires_at=datetime(2027, 1, 1, tzinfo=UTC),
                stage="mapping",
                mapping_version=1,
            )
        )
        await session.commit()
    return preview_id


async def _seed_template(engine: AsyncEngine, *, user_id: uuid.UUID) -> str:
    template_id = f"imt_{uuid.uuid4().hex[:12]}"
    async with AsyncSession(engine) as session:
        session.add(
            ImportTemplate(
                id=template_id,
                user_id=user_id,
                broker="huatai",
                signature=uuid.uuid4().hex * 2,
                header_count=1,
                items=[],
                ignored=[],
            )
        )
        await session.commit()
    return template_id


async def _seed_audit(engine: AsyncEngine, *, user_id: uuid.UUID) -> None:
    async with AsyncSession(engine) as session:
        session.add(
            AuditLog(
                actor_id=user_id,
                action="auth.login",
                meta={},
                request_id=f"req_{uuid.uuid4().hex[:12]}",
                source="api",
            )
        )
        await session.commit()


async def _seed_job(engine: AsyncEngine, *, user_id: uuid.UUID) -> str:
    job_id = f"job_{uuid.uuid4().hex[:12]}"
    async with AsyncSession(engine) as session:
        session.add(
            Job(
                id=job_id,
                user_id=user_id,
                kind="import_commit",
                scope_key=f"{user_id}:{uuid.uuid4().hex[:6]}",
                dedupe_key=f"import_commit:{uuid.uuid4().hex[:8]}",
                canonical_params="{}",
                params={},
                status="pending",
                priority=100,
                attempt=0,
                max_attempts=3,
                progress=0,
                stage="queued",
            )
        )
        await session.flush()
        session.add(JobEvent(job_id=job_id, seq=1, type="progress", payload={"progress": 5}))
        await session.commit()
    return job_id


async def _seed_token(engine: AsyncEngine, *, user_id: uuid.UUID) -> str:
    """直插一条 PAT 元数据（明文不可恢复）；用于 DELETE /tokens/{token_id} 的跨租户用例。"""
    token_id = f"tok_{uuid.uuid4().hex[:12]}"
    async with AsyncSession(engine) as session:
        session.add(
            ApiToken(
                id=token_id,
                user_id=user_id,
                name="seeded",
                token_prefix=f"pat_{uuid.uuid4().hex[:8]}",
                token_hash=f"seed-{uuid.uuid4().hex}",
                scopes=["read"],
                expires_at=datetime(2027, 1, 1, tzinfo=UTC),
            )
        )
        await session.commit()
    return token_id


async def _seed_rule(engine: AsyncEngine, *, user_id: uuid.UUID) -> str:
    """直插一条 owner 的用户规则；用于 PATCH/DELETE /summary-rules/{rule_id} 跨租户用例。"""
    rule_id = f"rul_{uuid.uuid4().hex[:12]}"
    async with AsyncSession(engine) as session:
        session.add(
            SummaryRule(
                id=rule_id,
                user_id=user_id,
                code=f"usr_{uuid.uuid4().hex[:8]}",
                name="越权探针规则",
                category="other",
                side="both",
                match_type="exact",
                pattern=f"probe-{uuid.uuid4().hex[:8]}",
                priority=100,
                enabled=True,
                is_system=False,
                version=1,
            )
        )
        await session.commit()
    return rule_id


async def _seed_chat(engine: AsyncEngine, *, user_id: uuid.UUID) -> tuple[str, str]:
    """直插一条对话 + 一轮问答；用于 chat 资源级 404 用例。"""
    conversation_id = f"cnv_{uuid.uuid4().hex[:12]}"
    turn_id = f"trn_{uuid.uuid4().hex[:12]}"
    async with AsyncSession(engine) as session:
        session.add(
            ChatConversation(
                id=conversation_id,
                user_id=user_id,
                title="越权探针",
            )
        )
        session.add(
            ChatTurn(
                id=turn_id,
                conversation_id=conversation_id,
                user_id=user_id,
                question="probe",
            )
        )
        await session.commit()
    return conversation_id, turn_id


async def _seed_report(engine: AsyncEngine, *, user_id: uuid.UUID) -> str:
    """直插一条 owner 的报告（含专属 report 会话）；用于报告列表/详情越权用例。"""
    conversation_id = f"cnv_{uuid.uuid4().hex[:12]}"
    report_id = f"rpt_{uuid.uuid4().hex[:12]}"
    async with AsyncSession(engine) as session:
        session.add(
            ChatConversation(
                id=conversation_id,
                user_id=user_id,
                kind="report",
                title="越权探针报告会话",
            )
        )
        await session.flush()
        session.add(
            Report(
                report_id=report_id,
                user_id=user_id,
                conversation_id=conversation_id,
                type="monthly",
                period="2026-06",
                trigger="manual",
                status="succeeded",
            )
        )
        await session.commit()
    return report_id


async def _seed_strategy(engine: AsyncEngine, *, user_id: uuid.UUID) -> str:
    """直插一条 owner 的策略文档（含 v1）；用于文档/版本/激活/归档越权用例。"""
    strategy_id = uuid.uuid4()
    version_id = uuid.uuid4()
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into review.strategy_document "
                "(id, user_id, title, status, current_version_no, current_version_id, "
                " content_sha256, version) "
                "values (:id, :uid, '越权探针策略', 'draft', 1, :vid, repeat('a', 64), 1)"
            ),
            {"id": strategy_id, "uid": user_id, "vid": version_id},
        )
        await conn.execute(
            text(
                "insert into review.strategy_document_version "
                "(id, user_id, strategy_id, version_no, content_md, content_sha256, content_bytes) "
                "values (:id, :uid, :sid, 1, '# 越权探针', repeat('a', 64), 7)"
            ),
            {"id": version_id, "uid": user_id, "sid": strategy_id},
        )
    return str(strategy_id)


async def _seed_strategy_rule(engine: AsyncEngine, *, user_id: uuid.UUID, strategy_id: str) -> str:
    """在 owner 的 v1 上直插一条 draft 规则（供规则编辑/确认/拒绝越权用例）。"""
    rule_id = uuid.uuid4()
    async with engine.begin() as conn:
        version_id = await conn.scalar(
            text(
                "select id from review.strategy_document_version "
                "where strategy_id = :sid and user_id = :uid limit 1"
            ),
            {"sid": uuid.UUID(str(strategy_id)), "uid": user_id},
        )
        await conn.execute(
            text(
                "insert into review.strategy_rule "
                "(id, user_id, strategy_id, source_version_id, clause_key, rule_key, "
                " rule_version, rule_type, threshold_units, threshold_scale, unit, "
                " sample_min, status, rule_params) "
                "values (:id, :uid, :sid, :vid, 'c1', :rk, 1, 'min_cash_ratio', "
                "10, 2, 'ratio', 3, 'draft', '{}'::jsonb)"
            ),
            {
                "id": rule_id,
                "uid": user_id,
                "sid": uuid.UUID(str(strategy_id)),
                "vid": version_id,
                "rk": f"rk_{uuid.uuid4().hex[:16]}",
            },
        )
    return str(rule_id)


async def _seed_strategy_eval_run(
    engine: AsyncEngine, *, user_id: uuid.UUID, strategy_id: str
) -> str:
    """在 owner 的策略当前版本上直插一条 succeeded run（供评估跨租户用例）。"""
    run_id = uuid.uuid4()
    async with engine.begin() as conn:
        version_id = await conn.scalar(
            text(
                "select current_version_id from review.strategy_document "
                "where id = :sid and user_id = :uid"
            ),
            {"sid": uuid.UUID(str(strategy_id)), "uid": user_id},
        )
        await conn.execute(
            text(
                "insert into review.strategy_eval_run "
                "(id, user_id, strategy_id, strategy_version_id, period_start, period_end, "
                " status, engine_version, features_version, rule_catalog_version, "
                " rules_hash, inputs_hash, force, summary) "
                "values (:id, :uid, :sid, :vid, :ps, :pe, 'succeeded', "
                " 'strategy_engine@1.1.0', 'features@1.1', 'rules@1.0', "
                " repeat('a', 64), repeat('b', 64), false, '{}'::jsonb)"
            ),
            {
                "id": run_id,
                "uid": user_id,
                "sid": uuid.UUID(str(strategy_id)),
                "vid": version_id,
                "ps": date(2026, 1, 1),
                "pe": date(2026, 12, 31),
            },
        )
    return str(run_id)


async def _seed_persona(engine: AsyncEngine, *, user_id: uuid.UUID) -> str:
    """直插一条 owner 的画像快照；用于画像历史列表隔离用例。"""
    persona_id = uuid.uuid4()
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into review.persona_snapshot "
                "(id, user_id, period_start, period_end, status, engine_version, "
                " features_version, inputs_hash, sample, dimensions, tags, comparison, missing) "
                "values (:id, :uid, :ps, :pe, 'insufficient', 'persona_engine@1.1.0', "
                " 'features@1.1', repeat('a', 64), '{}'::jsonb, '{}'::jsonb, "
                " '[]'::jsonb, '{}'::jsonb, '[]'::jsonb)"
            ),
            {
                "id": persona_id,
                "uid": user_id,
                "ps": date(2026, 1, 1),
                "pe": date(2026, 3, 31),
            },
        )
    return str(persona_id)


async def _seed_round(engine: AsyncEngine, *, user_id: uuid.UUID) -> str:
    """直插一条 owner 的回合（owner 绕过 RLS；走 raw SQL 以避免测试耦合 review 包内部）。"""
    round_id = f"rnd_{uuid.uuid4().hex[:12]}"
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into review.round (id, user_id, security_code, security_name, status, "
                "open_trade_id, close_trade_id, open_date, close_date, quantity_units, cost_units, "
                "proceeds_units, dividend_units, pnl_units, return_rate_units, holding_days, "
                "data_error, oversell_units, fills_count, rebuilt_at) "
                "values (:id, :user_id, '600519', '贵州茅台', 'closed', "
                "'trd_probe_buy', 'trd_probe_sell', :d, :d, 1000000, 1000000, 1200000, 0, "
                "200000, 20000000, 5, false, 0, 0, now())"
            ),
            {"id": round_id, "user_id": user_id, "d": date(2026, 6, 1)},
        )
    return round_id


async def _seed_asset_row(engine: AsyncEngine, *, user_id: uuid.UUID) -> date:
    """直插一条 owner 的资产快照行（owner 绕过 RLS；raw SQL 避免耦合 review 包内部）。"""
    trade_date = date(2026, 6, 30)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into review.asset_daily (id, user_id, trade_date, cash_units, "
                "market_value_units, total_assets_units, holding_cost_units, "
                "unrealized_pnl_units, holding_count, cashflow_units, "
                "prev_total_assets_units, daily_pnl_units, daily_return_units, status, "
                "status_reason, definition_version, rebuilt_at) "
                "values (:id, :user_id, :d, 1000000, 0, 1000000, 0, 0, 0, 0, "
                "NULL, NULL, NULL, 'ok', NULL, :ver, now())"
            ),
            {
                "id": f"ast_{uuid.uuid4().hex}",
                "user_id": user_id,
                "d": trade_date,
                "ver": ASSET_DEFINITION_VERSION,
            },
        )
    return trade_date


# ── 矩阵 ─────────────────────────────────────────────────────

#: 资源级端点：用**别人**的 id 访问必须 404（且不泄露存在性）
RESOURCE_MATRIX: list[tuple[str, str]] = [
    ("get", "/trades/{trade_id}"),
    ("patch", "/trades/{trade_id}"),
    ("delete", "/trades/{trade_id}"),
    ("get", "/trades/{trade_id}/history"),
    ("post", "/trades/{trade_id}/restore"),
    ("delete", "/tokens/{token_id}"),
    ("get", "/imports/{batch_id}"),
    ("get", "/imports/{batch_id}/quarantine"),
    ("post", "/imports/{batch_id}/revoke"),
    ("get", "/jobs/{job_id}"),
    ("post", "/jobs/{job_id}/cancel"),
    ("get", "/jobs/{job_id}/events"),
    # Period2-02（API-016/024/025/030/031）
    ("post", "/imports/{batch_id}/reclassify"),
    ("patch", "/summary-rules/{rule_id}"),
    ("delete", "/summary-rules/{rule_id}"),
    ("get", "/rounds/{round_id}"),
    ("get", "/rounds/{round_id}/fills"),
    # 2026-11-05（API-090/091/093）
    ("put", "/trades/{trade_id}/reason"),
    ("delete", "/trades/{trade_id}/reason"),
    ("get", "/rounds/{round_id}/insights"),
    # 2026-11-13（API-098/099/101/106）：导入预览与用户模板
    ("get", "/imports/previews/{preview_id}"),
    ("put", "/imports/previews/{preview_id}/mapping"),
    ("put", "/imports/previews/{preview_id}/types"),
    ("delete", "/imports/templates/{template_id}"),
    # 2026-11-15（API-107~109）：超卖人工修订
    ("get", "/trades/{trade_id}/oversell-revision"),
    ("put", "/trades/{trade_id}/oversell-revision"),
    ("delete", "/trades/{trade_id}/oversell-revision"),
    # 2026-11-20（API-078/113/114）：助手资源级端点
    ("post", "/chat/sessions/{session_id}/messages"),
    ("get", "/chat/turns/{turn_id}/trace"),
    ("get", "/chat/turns/{turn_id}/events"),
    ("post", "/chat/turns/{turn_id}/replay"),
    # 2026-12-07（API-123/124）：恢复/澄清对他人轮次一律 404（stop 走 200 already_terminal）
    ("post", "/chat/turns/{turn_id}/resume"),
    ("post", "/chat/turns/{turn_id}/clarify"),
    # 2026-12-13（API-041）：报告详情跨租户 404
    ("get", "/reports/{report_id}"),
    # 2026-12-15（API-129）：报告进度 SSE 必须在建流前完成归属校验
    ("get", "/reports/{report_id}/events"),
    # 2026-12-18（API-135）：逐笔上下文详情对他人流水一律 404
    ("get", "/trades/{trade_id}/context"),
    # 2026-12-18（API-140/141/142/143/144/145）：策略文档/版本跨租户 404
    ("get", "/strategies/{strategy_id}"),
    ("put", "/strategies/{strategy_id}"),
    ("post", "/strategies/{strategy_id}/activate"),
    ("post", "/strategies/{strategy_id}/archive"),
    ("get", "/strategies/{strategy_id}/versions"),
    ("get", "/strategies/{strategy_id}/versions/{version_no}"),
    # 2026-12-19（API-146~150/162）：抽取与规则跨租户 404
    ("get", "/strategies/{strategy_id}/rules"),
    ("post", "/strategies/{strategy_id}/extract"),
    ("post", "/strategies/{strategy_id}/rules"),
    ("patch", "/strategies/{strategy_id}/rules/{rule_id}"),
    ("post", "/strategies/{strategy_id}/rules/{rule_id}/confirm"),
    ("post", "/strategies/{strategy_id}/rules/{rule_id}/reject"),
    # 2026-12-19（API-154~157）：评估跨租户 404
    ("get", "/strategy-evaluations/{run_id}"),
    ("post", "/strategy-evaluations/{run_id}/cancel"),
    ("get", "/strategy-evaluations/{run_id}/results"),
    ("get", "/strategy-evaluations/{run_id}/evidence"),
]

#: 业务数据端点：admin 一律 403（运维角色不碰明细）
ADMIN_FORBIDDEN: list[tuple[str, str]] = [
    ("get", "/trades"),
    ("get", "/reconciliation"),
    ("get", "/imports"),
    # Period2-02：admin 不可读回合/桥接业务数据（身份越权 → 403，非 404）
    ("get", "/rounds"),
    ("get", "/rounds/{round_id}"),
    ("get", "/rounds/{round_id}/fills"),
    ("get", "/reconciliation/bridge"),
    # Period2-03：admin 不可读 NAV + 持仓
    ("get", "/nav"),
    # Period2-16：admin 不可读写资产表（身份越权 → 403，不是 404）
    ("get", "/assets"),
    ("get", "/assets/chart"),
    ("post", "/assets/build"),
    # Period2-06：admin 不可读指标（身份越权 → 403）
    ("get", "/metrics"),
    ("get", "/metrics/catalog"),
    ("get", "/metrics/{metric_id}"),
    ("get", "/metrics/{metric_id}/explain"),
    ("get", "/metrics/{metric_id}/drilldown"),
    # Period2-12：Dashboard 聚合（身份越权 → 403）
    ("get", "/dashboard"),
    # 2026-11-09（API-095）：账单旗标月度聚合（身份越权 → 403）
    ("get", "/dashboard/trade-flags"),
    # 2026-10-31（API-087/088）：板块概览与目录（公共目录也不给 admin）
    ("get", "/sectors/overview"),
    ("get", "/sectors"),
    # 2026-11-02（API-036）：五因子归因（身份越权 → 403）
    ("get", "/attribution"),
    # 2026-11-05（API-090~094）：逐笔理由与回合洞察（身份越权 → 403）
    ("put", "/trades/{trade_id}/reason"),
    ("delete", "/trades/{trade_id}/reason"),
    ("get", "/rounds/insights"),
    ("get", "/rounds/{round_id}/insights"),
    ("post", "/rounds/insights/refresh"),
    # 2026-11-13：预览/模板仍是业务数据；管理员列规则是全局配置，不在此矩阵。
    ("get", "/imports/previews/{preview_id}"),
    ("put", "/imports/previews/{preview_id}/mapping"),
    ("put", "/imports/previews/{preview_id}/types"),
    ("get", "/imports/templates"),
    ("delete", "/imports/templates/{template_id}"),
    # 2026-11-15（API-107~111）：超卖修订与账单数据治理
    ("get", "/trades/{trade_id}/oversell-revision"),
    ("put", "/trades/{trade_id}/oversell-revision"),
    ("delete", "/trades/{trade_id}/oversell-revision"),
    ("get", "/settings/trade-flags/status"),
    ("post", "/settings/reset-bill-data"),
    # 2026-11-20（API-077/078/112~115）：助手
    ("post", "/chat/sessions"),
    ("post", "/chat/sessions/{session_id}/messages"),
    ("get", "/chat/conversation"),
    ("delete", "/chat/conversation"),
    ("get", "/chat/turns/{turn_id}/trace"),
    ("get", "/chat/turns/{turn_id}/events"),
    ("post", "/chat/turns/{turn_id}/replay"),
    # 2026-11-29（API-120）：能力目录（身份越权 → 403）
    ("get", "/chat/capabilities"),
    # 2026-12-07（API-122/124/125）：停止(=暂停)/恢复/澄清（身份越权 → 403）
    ("post", "/chat/turns/{turn_id}/stop"),
    ("post", "/chat/turns/{turn_id}/resume"),
    ("post", "/chat/turns/{turn_id}/clarify"),
    # 2026-12-13（API-039~041/125~128）：报告与模板是业务数据（身份越权 → 403）；
    # 模板 {type} 是 monthly/annual 枚举常量而非租户资源，跨账号各读自己的副本/默认。
    ("post", "/reports"),
    ("get", "/reports"),
    ("get", "/reports/{report_id}"),
    ("get", "/reports/{report_id}/events"),
    ("get", "/reports/auto/status"),
    ("get", "/prompt-templates/{purpose}/{template_key}"),
    ("put", "/prompt-templates/{purpose}/{template_key}"),
    ("post", "/prompt-templates/{purpose}/{template_key}/revert"),
    # 2026-12-18（API-131/132/134/135/136）：认知策略 P0 业务数据（身份越权 → 403）
    ("get", "/holdings/daily"),
    ("get", "/portfolio/exposure"),
    ("post", "/holdings/rebuild"),
    ("get", "/trades/{trade_id}/context"),
    ("get", "/trade-contexts"),
    # 2026-12-23（API-164）：重建逐笔上下文属业务数据（身份越权 → 403）
    ("post", "/trade-contexts/rebuild"),
    # 2026-12-18（API-137~145/151）：认知策略 P1（身份越权 → 403）
    ("get", "/features"),
    ("get", "/strategies"),
    ("post", "/strategies"),
    ("get", "/strategies/{strategy_id}"),
    ("put", "/strategies/{strategy_id}"),
    ("post", "/strategies/{strategy_id}/activate"),
    ("post", "/strategies/{strategy_id}/archive"),
    ("get", "/strategies/{strategy_id}/versions"),
    ("get", "/strategies/{strategy_id}/versions/{version_no}"),
    ("get", "/strategy-templates"),
    # 2026-12-19（API-146~150/162）：抽取与规则（身份越权 → 403）
    ("get", "/strategies/{strategy_id}/rules"),
    ("post", "/strategies/{strategy_id}/extract"),
    ("post", "/strategies/{strategy_id}/rules"),
    ("patch", "/strategies/{strategy_id}/rules/{rule_id}"),
    ("post", "/strategies/{strategy_id}/rules/{rule_id}/confirm"),
    ("post", "/strategies/{strategy_id}/rules/{rule_id}/reject"),
    # 2026-12-19（API-152~157）：评估（身份越权 → 403）
    ("post", "/strategy-evaluations"),
    ("get", "/strategy-evaluations"),
    ("get", "/strategy-evaluations/{run_id}"),
    ("post", "/strategy-evaluations/{run_id}/cancel"),
    ("get", "/strategy-evaluations/{run_id}/results"),
    ("get", "/strategy-evaluations/{run_id}/evidence"),
    # 2026-12-19（API-158~161）：画像与对比（身份越权 → 403）
    ("get", "/persona"),
    ("get", "/persona/history"),
    ("post", "/persona/rebuild"),
    ("get", "/strategy-comparisons"),
    # 2026-12-28（API-168~170）：人物画像分享（身份越权 → 403）
    ("post", "/persona/shares"),
    ("get", "/persona/share"),
    ("delete", "/persona/shares/{share_id}"),
    # 2026-12-28（API-172）：分享页截图（登录 + write；admin 身份越权 → 403）
    ("post", "/shares/screenshot"),
]

#: 列表型端点：A/B 各自造数据，B 的列表不得包含 A 的行（跨租户列表隔离）
LIST_ISOLATION_MATRIX: list[tuple[str, str]] = [
    ("get", "/trades"),
    ("get", "/imports"),
    ("get", "/jobs"),
    ("get", "/reconciliation"),
    # Period2-02
    ("get", "/rounds"),
    ("get", "/summary-rules"),
    ("get", "/reconciliation/bridge"),
    # Period2-16：资产表列表（seed 自定义 asset_daily 行，按 date 断言）
    ("get", "/assets"),
    ("get", "/assets/chart"),
    # Period2-12：Dashboard 跨租户不串号（B 的持仓/计数为空，A 自己可见）
    ("get", "/dashboard"),
    # 2026-11-05（API-092）：回合洞察列表（period=2026-06 命中隔离种子回合）
    ("get", "/rounds/insights"),
    # 2026-11-13（API-100）：用户列映射模板列表
    ("get", "/imports/templates"),
    # 2026-12-13（API-040）：报告列表（owner 有报告，B 的列表为空）
    ("get", "/reports"),
    # 2026-12-18（API-138）：策略文档列表（owner 有文档，B 的列表为空）
    ("get", "/strategies"),
    # 2026-12-19（API-153）：评估列表（owner 有 run，B 的列表为空）
    ("get", "/strategy-evaluations"),
    # 2026-12-19（API-159）：画像历史列表（owner 有快照，B 的列表为空）
    ("get", "/persona/history"),
    # 2026-12-17（API-065）：本人审计列表
    ("get", "/audit-logs"),
]

#: 无凭证 → 401：覆盖全部受保护端点（gate_tenant_coverage.py 逐端点校验完整性）。
#: 少数端点 body/header 校验先于认证依赖执行，测试侧用 `_unauth_kwargs` 补最小合法载荷，
#: 保证断言的是「认证层」而不是 422。
UNAUTHENTICATED_MATRIX: list[tuple[str, str]] = [
    ("get", "/audit-logs"),
    ("get", "/admin/audit-logs"),
    ("post", "/auth/logout"),
    ("get", "/auth/me"),
    ("patch", "/auth/me"),
    ("delete", "/account"),
    ("post", "/tokens"),
    ("get", "/tokens"),
    ("delete", "/tokens/{token_id}"),
    ("get", "/jobs"),
    ("get", "/jobs/{job_id}"),
    ("get", "/jobs/{job_id}/events"),
    ("post", "/jobs/{job_id}/cancel"),
    ("get", "/trades"),
    ("get", "/trades/{trade_id}"),
    ("patch", "/trades/{trade_id}"),
    ("delete", "/trades/{trade_id}"),
    ("post", "/trades/{trade_id}/restore"),
    ("get", "/trades/{trade_id}/history"),
    ("get", "/reconciliation"),
    ("post", "/imports/preview"),
    ("post", "/imports"),
    ("get", "/imports"),
    ("get", "/imports/{batch_id}"),
    ("get", "/imports/{batch_id}/quarantine"),
    ("post", "/imports/{batch_id}/revoke"),
    # Period2-02（API-016/022~025/027~031）
    ("post", "/imports/{batch_id}/reclassify"),
    ("get", "/summary-rules"),
    ("post", "/summary-rules"),
    ("patch", "/summary-rules/{rule_id}"),
    ("delete", "/summary-rules/{rule_id}"),
    ("get", "/reconciliation/bridge"),
    ("post", "/jobs/rebuild-rounds"),
    ("get", "/rounds"),
    ("get", "/rounds/{round_id}"),
    ("get", "/rounds/{round_id}/fills"),
    # Period2-03（API-032 净值与收益 + 每日持仓）
    ("get", "/nav"),
    # Period2-16（API-081/082 资产表）
    ("get", "/assets"),
    ("get", "/assets/chart"),
    ("post", "/assets/build"),
    # Period2-06（API-033/034/035/079 指标）
    ("get", "/metrics"),
    ("get", "/metrics/catalog"),
    ("get", "/metrics/{metric_id}"),
    ("get", "/metrics/{metric_id}/explain"),
    ("get", "/metrics/{metric_id}/drilldown"),
    # Period2-07（API-083 按月编排；admin 403 由 tests/api/test_api_083 显式覆盖）
    ("post", "/jobs/rebuild-period"),
    # Period2-12（API-084 Dashboard 聚合）
    ("get", "/dashboard"),
    # 2026-11-09（API-095 账单旗标月度聚合）
    ("get", "/dashboard/trade-flags"),
    # 2026-10-31（API-087/088 板块概览/目录）
    ("get", "/sectors/overview"),
    ("get", "/sectors"),
    # 2026-11-02（API-036 五因子归因）
    ("get", "/attribution"),
    # 2026-11-05（API-090/091/093 逐笔理由/回合洞察详情）
    ("put", "/trades/{trade_id}/reason"),
    ("delete", "/trades/{trade_id}/reason"),
    ("get", "/rounds/{round_id}/insights"),
    # 2026-11-05（API-092/094 回合洞察列表/刷新）
    ("get", "/rounds/insights"),
    ("post", "/rounds/insights/refresh"),
    # 2026-11-13（API-055/096/097 用户偏好）
    ("get", "/settings"),
    ("patch", "/settings"),
    ("post", "/settings/trade-flags/rebuild"),
    # 2026-12-20（API-056/163 用户基准设置与目录搜索）：仅本人上下文，无跨租户资源 id；
    # admin 可设置本人基准（设计 M-r3-08），故不入 ADMIN_FORBIDDEN，只补 401 兜底。
    ("put", "/settings/benchmark"),
    ("get", "/benchmarks/search"),
    # 2026-11-13（API-098~106 导入映射）
    ("get", "/imports/previews/{preview_id}"),
    ("put", "/imports/previews/{preview_id}/mapping"),
    ("put", "/imports/previews/{preview_id}/types"),
    ("get", "/imports/templates"),
    ("delete", "/imports/templates/{template_id}"),
    ("get", "/admin/import-column-rules"),
    ("post", "/admin/import-column-rules"),
    ("patch", "/admin/import-column-rules/{rule_id}"),
    ("delete", "/admin/import-column-rules/{rule_id}"),
    # 2026-11-15（API-107~111）
    ("get", "/trades/{trade_id}/oversell-revision"),
    ("put", "/trades/{trade_id}/oversell-revision"),
    ("delete", "/trades/{trade_id}/oversell-revision"),
    ("get", "/settings/trade-flags/status"),
    ("post", "/settings/reset-bill-data"),
    # 2026-11-20（API-077/078/112~115）
    ("post", "/chat/sessions"),
    ("post", "/chat/sessions/{session_id}/messages"),
    ("get", "/chat/conversation"),
    ("delete", "/chat/conversation"),
    ("get", "/chat/turns/{turn_id}/trace"),
    ("get", "/chat/turns/{turn_id}/events"),
    ("post", "/chat/turns/{turn_id}/replay"),
    # 2026-12-07（API-122/124/125）
    ("post", "/chat/turns/{turn_id}/stop"),
    ("post", "/chat/turns/{turn_id}/resume"),
    ("post", "/chat/turns/{turn_id}/clarify"),
    # 2026-11-29（API-120）
    ("get", "/chat/capabilities"),
    # 2026-12-13（API-039~041/125~128 报告与模板）
    ("post", "/reports"),
    ("get", "/reports"),
    ("get", "/reports/auto/status"),
    ("get", "/reports/{report_id}"),
    ("get", "/reports/{report_id}/events"),
    ("get", "/prompt-templates/{purpose}/{template_key}"),
    ("put", "/prompt-templates/{purpose}/{template_key}"),
    ("post", "/prompt-templates/{purpose}/{template_key}/revert"),
    # 2026-12-18（API-043/045/130 报告分享）
    ("post", "/reports/{report_id}/shares"),
    ("get", "/reports/{report_id}/share"),
    ("delete", "/shares/{share_id}"),
    # 2026-12-28（API-170 人物画像分享撤销；跨租户 → 404）
    ("delete", "/persona/shares/{share_id}"),
    # 2026-12-18（API-131/132/134/135/136 认知策略 P0）
    ("get", "/holdings/daily"),
    ("get", "/portfolio/exposure"),
    ("post", "/holdings/rebuild"),
    ("get", "/trades/{trade_id}/context"),
    ("get", "/trade-contexts"),
    # 2026-12-23（API-164）
    ("post", "/trade-contexts/rebuild"),
    # 2026-12-18（API-137~145/151 认知策略 P1）
    ("get", "/features"),
    ("get", "/strategies"),
    ("post", "/strategies"),
    ("get", "/strategies/{strategy_id}"),
    ("put", "/strategies/{strategy_id}"),
    ("post", "/strategies/{strategy_id}/activate"),
    ("post", "/strategies/{strategy_id}/archive"),
    ("get", "/strategies/{strategy_id}/versions"),
    ("get", "/strategies/{strategy_id}/versions/{version_no}"),
    ("get", "/strategy-templates"),
    # 2026-12-19（API-146~150/162 认知策略 P1 抽取与规则）
    ("get", "/strategies/{strategy_id}/rules"),
    ("post", "/strategies/{strategy_id}/extract"),
    ("post", "/strategies/{strategy_id}/rules"),
    ("patch", "/strategies/{strategy_id}/rules/{rule_id}"),
    ("post", "/strategies/{strategy_id}/rules/{rule_id}/confirm"),
    ("post", "/strategies/{strategy_id}/rules/{rule_id}/reject"),
    # 2026-12-19（API-152~157 认知策略 P1 评估）
    ("post", "/strategy-evaluations"),
    ("get", "/strategy-evaluations"),
    ("get", "/strategy-evaluations/{run_id}"),
    ("post", "/strategy-evaluations/{run_id}/cancel"),
    ("get", "/strategy-evaluations/{run_id}/results"),
    ("get", "/strategy-evaluations/{run_id}/evidence"),
    # 2026-12-19（API-158~161 认知策略 P1 画像与对比）
    ("get", "/persona"),
    ("get", "/persona/history"),
    ("post", "/persona/rebuild"),
    ("get", "/strategy-comparisons"),
    # 2026-12-28（API-168~170 人物画像分享；API-171 公开端点不入)
    ("post", "/persona/shares"),
    ("get", "/persona/share"),
    ("delete", "/persona/shares/{share_id}"),
    # 2026-12-28（API-172 分享页截图：需登录 + write）
    ("post", "/shares/screenshot"),
]

#: 路径参数占位值（只用于越权/401 用例；资源不存在时恰好也走 404 分支）。
_PLACEHOLDERS = {
    "trade_id": "trd_01J9Z6PLACEHOLDER",
    "batch_id": "bat_01J9Z6PLACEHOLDER",
    "job_id": "job_01J9Z6PLACEHOLDER",
    "token_id": "tok_01J9Z6PLACEHOLDER",
    # 策略规则路由的 `{rule_id}` 是 UUID 类型（summary-rules 是 str，UUID 串两者都合法）
    "rule_id": "018f6b1c-7d2e-7a4b-9c3f-0a1b2c3d4e61",
    "round_id": "rnd_01J9Z6PLACEHOLDER",
    "metric_id": "perf.placeholder",
    "preview_id": "prv_01J9Z6PLACEHOLDER",
    "template_id": "imt_01J9Z6PLACEHOLDER",
    "session_id": "cnv_01J9Z6PLACEHOLDER",
    "turn_id": "trn_01J9Z6PLACEHOLDER",
    "report_id": "rpt_01J9Z6PLACEHOLDER",
    "share_id": "shr_01J9Z6PLACEHOLDER",
    "strategy_id": "018f6b1c-7d2e-7a4b-9c3f-0a1b2c3d4e5f",
    "strategy_rule_id": "018f6b1c-7d2e-7a4b-9c3f-0a1b2c3d4e60",
    "run_id": "018f6b1c-7d2e-7a4b-9c3f-0a1b2c3d4e62",
    "version_no": "1",
    "type": "monthly",
    "purpose": "persona",
    "template_key": "comment",
}


#: 必填 query 参数的端点（矩阵里的通用请求需要补最小合法 query）；按方法区分，
#: 避免把 GET 的 query 误加到同路径的 POST（如 `/reports`）。
_REQUIRED_QUERY: dict[tuple[str, str], str] = {
    ("get", "/reconciliation"): "?period=2026-06",
    ("get", "/reconciliation/bridge"): "?period=2026-06",
    # Period2-03：/nav 需要 period 参数才能通过 StrictQueryRoute 校验（避免 400 而非 401）
    ("get", "/nav"): "?period=2026-06",
    # Period2-06：指标端点需 period 才能通过 query 校验
    ("get", "/metrics"): "?period=2026-06",
    ("get", "/metrics/{metric_id}"): "?period=2026-06",
    ("get", "/metrics/{metric_id}/explain"): "?period=2026-06",
    ("get", "/metrics/{metric_id}/drilldown"): "?period=2026-06",
    # 2026-11-02（API-036）：period 必填，缺了会 422 而非 401/403
    ("get", "/attribution"): "?period=2026-06",
    # 2026-11-05（API-092）：period 必填（StrictQueryRoute 校验）
    ("get", "/rounds/insights"): "?period=2026-06",
    # 2026-12-13（API-040）：报告列表 type 必填
    ("get", "/reports"): "?type=monthly",
    # 2026-12-19（API-161）：对比必须带策略与模式（否则 422 而非 401/403）
    ("get", "/strategy-comparisons"): (
        "?strategy_id=018f6b1c-7d2e-7a4b-9c3f-0a1b2c3d4e5f&mode=declared"
        "&run_id=018f6b1c-7d2e-7a4b-9c3f-0a1b2c3d4e62"
    ),
    # 2026-12-28（API-169）：区间必填（否则 422 而非 401/403）
    ("get", "/persona/share"): "?period_start=2026-01-01&period_end=2026-01-31",
}


def _required_query(method: str, template: str) -> str:
    return _REQUIRED_QUERY.get((method, template), "")


def _fill(template: str, **ids: str) -> str:
    return template.format(**{**_PLACEHOLDERS, **ids})


def _unauth_kwargs(method: str, template: str) -> dict[str, Any]:
    """让请求先通过 body/header 校验，从而抵达认证层（否则会先 422）。"""
    kwargs: dict[str, Any] = {}
    if template == "/account":
        kwargs["headers"] = {"Idempotency-Key": "unauth-probe-" + "x" * 20}
    elif template == "/strategies" and method == "post":
        kwargs["headers"] = {"Idempotency-Key": "unauth-probe-" + "x" * 20}
        kwargs["json"] = {"title": "probe", "content_md": "# probe"}
    elif template == "/strategies/{strategy_id}" and method == "put":
        kwargs["headers"] = {"If-Match": '"1"'}
        kwargs["json"] = {"content_md": "# probe"}
    elif template in {
        "/strategies/{strategy_id}/activate",
        "/strategies/{strategy_id}/archive",
    }:
        kwargs["headers"] = {
            "If-Match": '"1"',
            "Idempotency-Key": "unauth-probe-" + "x" * 20,
        }
    elif template == "/tokens" and method == "post":
        kwargs["json"] = {"name": "probe", "scopes": ["read"]}
    elif template == "/trades/{trade_id}" and method == "patch":
        kwargs["headers"] = {"If-Match": '"1"'}
        kwargs["json"] = {"note": "probe"}
    elif template == "/imports/preview":
        kwargs["files"] = {"file": ("probe.csv", b"date,code\n", "text/csv")}
    elif template == "/imports" and method == "post":
        kwargs["json"] = {"preview_id": "prv_probe", "mode": "full"}
    elif template == "/imports/{batch_id}/reclassify":
        kwargs["json"] = {}
    elif template == "/summary-rules" and method == "post":
        kwargs["json"] = {
            "name": "probe",
            "category": "other",
            "match_type": "exact",
            "pattern": "probe",
        }
    elif template == "/summary-rules/{rule_id}" and method == "patch":
        kwargs["headers"] = {"If-Match": 'W/"1"'}
        kwargs["json"] = {"name": "probe"}
    elif template == "/auth/me" and method == "patch":
        kwargs["json"] = {"display_name": "probe"}
    elif template == "/settings" and method == "patch":
        kwargs["headers"] = {"If-Match": 'W/"1"'}
        kwargs["json"] = {"appearance": {"theme": "dark"}}
    elif template == "/settings/benchmark" and method == "put":
        # 恢复默认的最小合法 body；认证应在此前返回 401，而非 422。
        kwargs["headers"] = {"If-Match": 'W/"1"'}
        kwargs["json"] = {"benchmark_id": None, "window": 200}
    elif template == "/settings/trade-flags/rebuild":
        kwargs["headers"] = {"Idempotency-Key": "unauth-probe-" + "x" * 20}
        kwargs["json"] = {"scope": "months", "months": ["2026-06"]}
    elif template == "/jobs/rebuild-rounds":
        kwargs["json"] = {"scope": "full"}
    elif template == "/assets/build":
        kwargs["headers"] = {"Idempotency-Key": "unauth-probe-" + "x" * 20}
    elif template == "/jobs/rebuild-period":
        kwargs["headers"] = {"Idempotency-Key": "unauth-probe-" + "x" * 20}
        kwargs["json"] = {"period": "2026-06"}
    elif template == "/trades/{trade_id}/reason" and method == "put":
        kwargs["json"] = {"reason_code": "plan_build"}
    elif template == "/rounds/insights/refresh":
        kwargs["headers"] = {"Idempotency-Key": "unauth-probe-" + "x" * 20}
        kwargs["json"] = {"period": "2026-06"}
    elif template == "/imports/previews/{preview_id}/mapping":
        kwargs["headers"] = {"If-Match": "1"}
        kwargs["json"] = {"items": [], "ignored": [], "acknowledge_unmapped": False}
    elif template == "/imports/previews/{preview_id}/types":
        kwargs["headers"] = {"If-Match": "1"}
        kwargs["json"] = {"resolutions": []}
    elif template == "/admin/import-column-rules" and method == "post":
        kwargs["json"] = {"broker": "generic", "header_norm": "probe", "target_field": "note"}
    elif template == "/admin/import-column-rules/{rule_id}" and method == "patch":
        kwargs["headers"] = {"If-Match": "1"}
        kwargs["json"] = {"enabled": False}
    elif template == "/chat/sessions/{session_id}/messages":
        kwargs["json"] = {"message": "probe"}
    elif template == "/chat/turns/{turn_id}/replay":
        kwargs["json"] = {"mode": "deterministic"}
    elif template == "/chat/turns/{turn_id}/clarify":
        kwargs["json"] = {"answer_text": "probe"}
    elif template == "/trades/{trade_id}/oversell-revision" and method == "put":
        kwargs["json"] = {"cost": "1.00"}
    elif template == "/settings/reset-bill-data":
        kwargs["headers"] = {"Idempotency-Key": "unauth-probe-" + "x" * 20}
    elif template == "/reports":
        kwargs["headers"] = {"Idempotency-Key": "unauth-probe-" + "x" * 20}
        kwargs["json"] = {"type": "monthly", "period": "2026-05"}
    elif template.startswith("/prompt-templates/") and method == "put":
        kwargs["headers"] = {"If-Match": "sha256:" + "a" * 64}
        kwargs["json"] = {"content": "probe"}
    elif template == "/strategies/{strategy_id}/extract":
        kwargs["headers"] = {"Idempotency-Key": "unauth-probe-" + "x" * 20}
        kwargs["json"] = {"version_id": _PLACEHOLDERS["strategy_rule_id"]}
    elif template == "/strategies/{strategy_id}/rules" and method == "post":
        kwargs["headers"] = {"Idempotency-Key": "unauth-probe-" + "x" * 20}
        kwargs["json"] = {
            "rule_type": "min_cash_ratio",
            "threshold": {"value": "0.1", "scale": 2},
            "sample_min": 3,
        }
    elif template == "/strategies/{strategy_id}/rules/{rule_id}" and method == "patch":
        kwargs["headers"] = {"If-Match": '"1"'}
        kwargs["json"] = {"sample_min": 5}
    elif template in {
        "/strategies/{strategy_id}/rules/{rule_id}/confirm",
        "/strategies/{strategy_id}/rules/{rule_id}/reject",
    }:
        kwargs["headers"] = {
            "If-Match": '"1"',
            "Idempotency-Key": "unauth-probe-" + "x" * 20,
        }
    elif template == "/strategy-evaluations" and method == "post":
        kwargs["headers"] = {"Idempotency-Key": "unauth-probe-" + "x" * 20}
        kwargs["json"] = {
            "strategy_id": _PLACEHOLDERS["strategy_id"],
            "period_start": "2026-01-01",
            "period_end": "2026-12-31",
            "force": False,
        }
    elif template == "/strategy-evaluations/{run_id}/cancel":
        kwargs["headers"] = {"Idempotency-Key": "unauth-probe-" + "x" * 20}
    elif template == "/persona/rebuild":
        kwargs["headers"] = {"Idempotency-Key": "unauth-probe-" + "x" * 20}
        kwargs["json"] = {"period_start": "2026-01-01", "period_end": "2026-03-31"}
    elif template == "/persona/shares" and method == "post":
        kwargs["json"] = {"period_start": "2026-01-01", "period_end": "2026-01-31"}
    elif template == "/shares/screenshot" and method == "post":
        kwargs["json"] = {"url": "http://localhost:5173/s?token=shr_probe&type=persona"}
    elif template == "/trade-contexts/rebuild":
        kwargs["headers"] = {"Idempotency-Key": "unauth-probe-" + "x" * 20}
    return kwargs


async def _call(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    headers: dict[str, str],
    *,
    json_body: dict[str, Any] | None = None,
) -> httpx.Response:
    return await client.request(method.upper(), url, headers=headers, json=json_body)


@pytest.mark.parametrize(("method", "template"), RESOURCE_MATRIX)
async def test_cross_account_returns_404(
    client: httpx.AsyncClient,
    api_prefix: str,
    account_factory: Any,
    owner_engine: AsyncEngine,
    method: str,
    template: str,
) -> None:
    owner = await account_factory()
    intruder = await account_factory()
    ids = {
        "trade_id": await _seed_trade(owner_engine, user_id=owner.user_id),
        "batch_id": await _seed_batch(owner_engine, user_id=owner.user_id),
        "job_id": await _seed_job(owner_engine, user_id=owner.user_id),
        "token_id": await _seed_token(owner_engine, user_id=owner.user_id),
        "rule_id": await _seed_rule(owner_engine, user_id=owner.user_id),
        "round_id": await _seed_round(owner_engine, user_id=owner.user_id),
        "preview_id": await _seed_preview(owner_engine, user_id=owner.user_id),
        "template_id": await _seed_template(owner_engine, user_id=owner.user_id),
        "strategy_id": await _seed_strategy(owner_engine, user_id=owner.user_id),
    }
    ids["strategy_rule_id"] = await _seed_strategy_rule(
        owner_engine, user_id=owner.user_id, strategy_id=ids["strategy_id"]
    )
    ids["run_id"] = await _seed_strategy_eval_run(
        owner_engine, user_id=owner.user_id, strategy_id=ids["strategy_id"]
    )
    if "/strategies/{strategy_id}/rules/{rule_id}" in template:
        # 策略规则路由与 summary-rules 共用 `{rule_id}`；这里换成策略规则自身的 UUID
        ids["rule_id"] = ids["strategy_rule_id"]
    ids["session_id"], ids["turn_id"] = await _seed_chat(owner_engine, user_id=owner.user_id)
    ids["report_id"] = await _seed_report(owner_engine, user_id=owner.user_id)
    headers = dict(intruder.headers)
    json_body: dict[str, Any] | None = None
    if template == "/strategies/{strategy_id}/extract":
        headers["Idempotency-Key"] = "cross-tenant-extract"
        json_body = {"version_id": _PLACEHOLDERS["strategy_rule_id"]}
    elif template == "/strategies/{strategy_id}/rules" and method == "post":
        headers["Idempotency-Key"] = "cross-tenant-rule"
        json_body = {
            "rule_type": "min_cash_ratio",
            "threshold": {"value": "0.1", "scale": 2},
            "sample_min": 3,
        }
    elif "/rules/{rule_id}" in template and method == "patch":
        headers["If-Match"] = '"1"'
        json_body = {"sample_min": 5}
    elif template.endswith("/confirm") or template.endswith("/reject"):
        headers["If-Match"] = '"1"'
        headers["Idempotency-Key"] = "cross-tenant-rule-status"
    elif method == "patch":
        headers["If-Match"] = '"1"'
        json_body = (
            {"name": "跨租户越权尝试"}
            if template == "/summary-rules/{rule_id}"
            else {"note": "跨租户越权尝试"}
        )
    elif template == "/imports/previews/{preview_id}/mapping":
        headers["If-Match"] = "1"
        json_body = {"items": [], "ignored": [], "acknowledge_unmapped": False}
    elif template == "/imports/previews/{preview_id}/types":
        headers["If-Match"] = "1"
        json_body = {"resolutions": []}
    elif template == "/chat/sessions/{session_id}/messages":
        json_body = {"message": "跨租户越权尝试"}
    elif template == "/chat/turns/{turn_id}/replay":
        json_body = {"mode": "deterministic"}
    elif template == "/chat/turns/{turn_id}/clarify":
        json_body = {"answer_text": "跨租户越权尝试"}
    elif template == "/trades/{trade_id}/oversell-revision" and method == "put":
        json_body = {"cost": "1.00"}
    elif template == "/strategies/{strategy_id}" and method == "put":
        headers["If-Match"] = '"1"'
        json_body = {"content_md": "# 跨租户越权尝试"}
    elif template in {
        "/strategies/{strategy_id}/activate",
        "/strategies/{strategy_id}/archive",
    }:
        headers["If-Match"] = '"1"'
        headers["Idempotency-Key"] = "cross-tenant-strategy"
    elif template == "/strategy-evaluations" and method == "post":
        headers["Idempotency-Key"] = "cross-tenant-eval"
        json_body = {
            "strategy_id": ids["strategy_id"],
            "period_start": "2026-01-01",
            "period_end": "2026-12-31",
            "force": False,
        }
    elif template == "/strategy-evaluations/{run_id}/cancel":
        headers["Idempotency-Key"] = "cross-tenant-eval-cancel"
    elif method == "put":
        # 2026-11-05（API-090）：理由写入需通过 body 校验才能抵达资源归属判定
        json_body = {"reason_code": "plan_build"}
    # intruder 用「真实存在但属于别人」的 id 访问
    url = api_prefix + _fill(template, **ids)
    resp = await _call(client, method, url, headers, json_body=json_body)
    assert resp.status_code == 404, f"{method.upper()} {template} → {resp.status_code}"
    expected_code = (
        ErrorCode.IMPORT_TEMPLATE_NOT_FOUND
        if template == "/imports/templates/{template_id}"
        else ErrorCode.IMPORT_PREVIEW_NOT_FOUND
        if template.startswith("/imports/previews/")
        else ErrorCode.NOT_FOUND
    )
    assert resp.json()["code"] == expected_code.value


@pytest.mark.parametrize(("method", "template"), LIST_ISOLATION_MATRIX)
async def test_cross_account_list_isolated(
    client: httpx.AsyncClient,
    api_prefix: str,
    account_factory: Any,
    owner_engine: AsyncEngine,
    method: str,
    template: str,
) -> None:
    owner = await account_factory()
    intruder = await account_factory()
    # owner 造数据（两条带余额流水制造一条对账断链；batch/job 各一条）
    await _seed_trade(
        owner_engine, user_id=owner.user_id, amount_units=1_000_000, cash_balance_units=50_000_000
    )
    trade_id = await _seed_trade(
        owner_engine, user_id=owner.user_id, amount_units=1_000_000, cash_balance_units=99_000_000
    )
    batch_id = await _seed_batch(owner_engine, user_id=owner.user_id)
    job_id = await _seed_job(owner_engine, user_id=owner.user_id)
    rule_id = await _seed_rule(owner_engine, user_id=owner.user_id)
    round_id = await _seed_round(owner_engine, user_id=owner.user_id)
    template_id = await _seed_template(owner_engine, user_id=owner.user_id)
    asset_date = await _seed_asset_row(owner_engine, user_id=owner.user_id)
    report_id = await _seed_report(owner_engine, user_id=owner.user_id)
    strategy_id = await _seed_strategy(owner_engine, user_id=owner.user_id)
    run_id = await _seed_strategy_eval_run(
        owner_engine, user_id=owner.user_id, strategy_id=strategy_id
    )
    persona_id = await _seed_persona(owner_engine, user_id=owner.user_id)
    await _seed_audit(owner_engine, user_id=owner.user_id)

    url = api_prefix + template + _required_query(method, template)
    resp = await _call(client, method, url, intruder.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    if template == "/reconciliation":
        assert body["breaks"] == [], "B 的对账看到了 A 的断链"
        assert body["checked_rows"] == 0
        owner_resp = await _call(client, method, url, owner.headers)
        assert owner_resp.status_code == 200
        assert owner_resp.json()["break_count"] == 1, "A 自己的断链应可见（防止假阳性）"
        return

    if template == "/summary-rules":
        # 系统规则是共享代码资产（人人可见），私有规则必须只对本人可见。
        assert all(item["is_system"] for item in body["items"]), "B 的规则列表含 A 的私有规则"
        owner_resp = await _call(client, method, url, owner.headers)
        assert owner_resp.status_code == 200
        owner_ids = {item["rule_id"] for item in owner_resp.json()["items"]}
        assert rule_id in owner_ids, "A 自己的私有规则应可见（防止假阳性）"
        return

    if template == "/assets":
        # 资产行按 (user_id, trade_date) 隔离，且没有通用 id 字段：按 date 断言。
        assert body["items"] == [], "B 的资产表看到了 A 的行"
        owner_resp = await _call(client, method, url, owner.headers)
        assert owner_resp.status_code == 200, owner_resp.text
        owner_dates = {item["date"] for item in owner_resp.json()["items"]}
        assert asset_date.isoformat() in owner_dates, "A 自己的资产行应可见（防止假阳性）"
        return

    if template == "/dashboard":
        # 聚合对象：B 的持仓/已平仓计数为空；A 自己的回合计入（防止"两边都空"的假通过）。
        assert body["asset_overview"]["holdings"] == [], "B 的看板看到了 A 的持仓"
        assert body["history_overview"]["closed_round_count"] == 0, "B 的看板看到了 A 的回合"
        owner_resp = await _call(client, method, url, owner.headers)
        assert owner_resp.status_code == 200, owner_resp.text
        assert owner_resp.json()["history_overview"]["closed_round_count"] == 1, (
            "A 自己的回合应计入看板（防止假阳性）"
        )
        return

    if template == "/assets/chart":
        # 图线只含本人非 blocked 行；B 无数据 → n_points=0。
        assert body["n_points"] == 0, "B 的资产图看到了 A 的行"
        owner_resp = await _call(client, method, url, owner.headers)
        assert owner_resp.status_code == 200, owner_resp.text
        assert owner_resp.json()["n_points"] >= 1, "A 自己的资产图应可见（防止假阳性）"
        return

    if template == "/reconciliation/bridge":
        # 桥接为单对象：B 无任何 cash_balance → blocked 且 identity 全 0；
        # A 有自己的流水 → identity 非全 0（防止"两边都是 blocked"的假通过）。
        assert body["status"] == "blocked", body
        assert body["identity"]["initial_cash"] == "0.00"
        owner_resp = await _call(client, method, url, owner.headers)
        assert owner_resp.status_code == 200
        assert owner_resp.json()["identity"] != body["identity"], "A 的桥接结果应包含自己的数据"
        return

    if template == "/audit-logs":
        assert all(item["actor"]["id"] == str(intruder.user_id) for item in body["items"]), (
            "B 的审计列表看到了 A 的事件"
        )
        owner_resp = await _call(client, method, url, owner.headers)
        assert owner_resp.status_code == 200
        assert any(
            item["actor"]["id"] == str(owner.user_id) for item in owner_resp.json()["items"]
        ), "A 自己的审计事件应可见（防止假阳性）"
        return

    id_field = {
        "/trades": "trade_id",
        "/imports": "batch_id",
        "/jobs": "job_id",
        "/summary-rules": "rule_id",
        "/rounds": "round_id",
        "/rounds/insights": "round_id",
        "/imports/templates": "template_id",
        "/reports": "report_id",
        "/strategies": "strategy_id",
        "/strategy-evaluations": "run_id",
        "/persona/history": "persona_id",
    }[template]
    expected = {
        "trade_id": trade_id,
        "batch_id": batch_id,
        "job_id": job_id,
        "rule_id": rule_id,
        "round_id": round_id,
        "template_id": template_id,
        "report_id": report_id,
        "strategy_id": strategy_id,
        "run_id": run_id,
        "persona_id": persona_id,
    }[id_field]
    assert body["items"] == [], f"B 的 {template} 泄露了 A 的数据"
    owner_resp = await _call(client, method, url, owner.headers)
    assert owner_resp.status_code == 200
    owner_ids = {item[id_field] for item in owner_resp.json()["items"]}
    assert expected in owner_ids, "A 自己的数据应可见（防止假阳性）"


@pytest.mark.parametrize(("method", "template"), ADMIN_FORBIDDEN)
async def test_admin_forbidden_on_business_data(
    client: httpx.AsyncClient,
    api_prefix: str,
    admin: Any,
    method: str,
    template: str,
) -> None:
    url = api_prefix + _fill(template) + _required_query(method, template)
    headers = dict(admin.headers)
    json_body: dict[str, Any] | None = None
    if template == "/chat/sessions/{session_id}/messages":
        json_body = {"message": "admin probe"}
    elif template == "/chat/turns/{turn_id}/replay":
        json_body = {"mode": "deterministic"}
    elif template == "/chat/turns/{turn_id}/clarify":
        json_body = {"answer_text": "admin probe"}
    elif template == "/trades/{trade_id}/oversell-revision" and method == "put":
        json_body = {"cost": "1.00"}
    elif template == "/settings/reset-bill-data":
        headers["Idempotency-Key"] = "admin-probe-" + "x" * 20
    elif template == "/imports/previews/{preview_id}/mapping":
        headers["If-Match"] = "1"
        json_body = {"items": [], "ignored": [], "acknowledge_unmapped": False}
    elif template == "/imports/previews/{preview_id}/types":
        headers["If-Match"] = "1"
        json_body = {"resolutions": []}
    elif template == "/reports":
        headers["Idempotency-Key"] = "admin-probe-" + "x" * 20
        json_body = {"type": "monthly", "period": "2026-05"}
    elif template == "/persona/shares" and method == "post":
        json_body = {"period_start": "2026-01-01", "period_end": "2026-01-31"}
    elif template == "/shares/screenshot" and method == "post":
        json_body = {"url": "http://localhost:5173/s?token=shr_probe&type=persona"}
    elif template == "/strategies" and method == "post":
        headers["Idempotency-Key"] = "admin-probe-" + "x" * 20
        json_body = {"title": "admin probe", "content_md": "# probe"}
    elif template == "/strategies/{strategy_id}" and method == "put":
        headers["If-Match"] = '"1"'
        json_body = {"content_md": "# admin probe"}
    elif template in {
        "/strategies/{strategy_id}/activate",
        "/strategies/{strategy_id}/archive",
    }:
        headers["If-Match"] = '"1"'
        headers["Idempotency-Key"] = "admin-probe-" + "x" * 20
    elif template == "/strategies/{strategy_id}/extract":
        headers["Idempotency-Key"] = "admin-probe-" + "x" * 20
        json_body = {"version_id": _PLACEHOLDERS["strategy_rule_id"]}
    elif template == "/strategies/{strategy_id}/rules" and method == "post":
        headers["Idempotency-Key"] = "admin-probe-" + "x" * 20
        json_body = {
            "rule_type": "min_cash_ratio",
            "threshold": {"value": "0.1", "scale": 2},
            "sample_min": 3,
        }
    elif template == "/strategies/{strategy_id}/rules/{rule_id}" and method == "patch":
        headers["If-Match"] = '"1"'
        json_body = {"sample_min": 5}
    elif template in {
        "/strategies/{strategy_id}/rules/{rule_id}/confirm",
        "/strategies/{strategy_id}/rules/{rule_id}/reject",
    }:
        headers["If-Match"] = '"1"'
        headers["Idempotency-Key"] = "admin-probe-" + "x" * 20
    elif template == "/strategy-evaluations" and method == "post":
        headers["Idempotency-Key"] = "admin-probe-" + "x" * 20
        json_body = {
            "strategy_id": _PLACEHOLDERS["strategy_id"],
            "period_start": "2026-01-01",
            "period_end": "2026-12-31",
            "force": False,
        }
    elif template == "/strategy-evaluations/{run_id}/cancel":
        headers["Idempotency-Key"] = "admin-probe-" + "x" * 20
    elif template == "/persona/rebuild":
        headers["Idempotency-Key"] = "admin-probe-" + "x" * 20
        json_body = {"period_start": "2026-01-01", "period_end": "2026-03-31"}
    elif template.startswith("/prompt-templates/") and method == "put":
        headers["If-Match"] = "sha256:" + "a" * 64
        json_body = {"content": "admin probe"}
    elif method == "put":
        json_body = {"reason_code": "plan_build"}
    elif template == "/rounds/insights/refresh":
        headers["Idempotency-Key"] = "admin-probe-" + "x" * 20
        json_body = {"period": "2026-06"}
    resp = await _call(client, method, url, headers, json_body=json_body)
    assert resp.status_code == 403, f"{method.upper()} {template} → {resp.status_code}"
    assert resp.json()["code"] == ErrorCode.ADMIN_CANNOT_READ_TRADES.value


@pytest.mark.parametrize(("method", "template"), UNAUTHENTICATED_MATRIX)
async def test_unauthenticated_returns_401(
    client: httpx.AsyncClient,
    api_prefix: str,
    method: str,
    template: str,
) -> None:
    """无凭证 → 401；全部受保护端点参数化（实现按契约用 TOKEN_EXPIRED 兜"缺少认证凭证"）。"""
    resp = await client.request(
        method.upper(),
        api_prefix + _fill(template) + _required_query(method, template),
        **_unauth_kwargs(method, template),
    )
    assert resp.status_code == 401, f"{method.upper()} {template} → {resp.status_code} {resp.text}"
    assert resp.json()["code"] == ErrorCode.TOKEN_EXPIRED.value
