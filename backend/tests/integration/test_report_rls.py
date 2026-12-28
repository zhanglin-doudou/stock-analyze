"""G7 扩展 + 报告约束：`review.report*` 三表 RLS、`chat_conversation.kind` 共存与去重（迁移 0029）。"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

pytestmark = [pytest.mark.integration]


async def _user(engine, email: str) -> uuid.UUID:
    uid = uuid.uuid4()
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into platform.user (id, email, password_hash, role, status) "
                "values (:id, :email, 'hash', 'user', 'active')"
            ),
            {"id": uid, "email": email},
        )
    return uid


async def _seed(engine, uid: uuid.UUID) -> None:
    """同一用户同时拥有 chat / report 两条会话（unique 由 (user_id, kind) 决定）。"""
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into platform.chat_conversation (id, user_id, kind, title) "
                "values ('cnv_chat', :uid, 'chat', '问答'), "
                "('cnv_report', :uid, 'report', '报告')"
            ),
            {"uid": uid},
        )
        await conn.execute(
            text(
                "insert into review.report "
                "(report_id, user_id, conversation_id, type, period, trigger, status) "
                "values ('rpt_rls', :uid, 'cnv_report', 'monthly', '2026-11', 'manual', 'succeeded')"
            ),
            {"uid": uid},
        )
        await conn.execute(
            text(
                "insert into review.prompt_template "
                "(user_id, purpose, template_key, content_hash, content) "
                "values (:uid, 'report', 'monthly', 'h1', 'body')"
            ),
            {"uid": uid},
        )
        await conn.execute(
            text(
                "insert into review.report_schedule_event "
                "(user_id, type, period, event, reason) "
                "values (:uid, 'monthly', '2026-11', 'missed', 'bars_missing')"
            ),
            {"uid": uid},
        )


async def _count(app_engine, table: str, tenant: uuid.UUID | None) -> int:
    async with app_engine.begin() as conn:
        if tenant is not None:
            await conn.execute(
                text("select set_config('app.user_id', :uid, true)"), {"uid": str(tenant)}
            )
        return int(await conn.scalar(text(f"select count(*) from review.{table}")) or 0)


async def test_report_tables_are_tenant_isolated(owner_engine, app_engine) -> None:
    a = await _user(owner_engine, "report-rls-a@example.test")
    b = await _user(owner_engine, "report-rls-b@example.test")
    await _seed(owner_engine, a)
    for table in ("report", "prompt_template", "report_schedule_event"):
        assert await _count(app_engine, table, a) == 1
        assert await _count(app_engine, table, b) == 0
        assert await _count(app_engine, table, None) == 0


async def test_chat_and_report_conversations_coexist(owner_engine) -> None:
    a = await _user(owner_engine, "report-kind-a@example.test")
    await _seed(owner_engine, a)
    async with owner_engine.begin() as conn:
        kinds = [
            row[0]
            for row in await conn.execute(
                text("select kind from platform.chat_conversation where user_id = :uid"),
                {"uid": a},
            )
        ]
        assert sorted(kinds) == ["chat", "report"]

    # 同一 (user_id, kind) 不能重复（唯一约束 (user_id, kind)）。
    with pytest.raises(IntegrityError):
        async with owner_engine.begin() as conn:
            await conn.execute(
                text(
                    "insert into platform.chat_conversation (id, user_id, kind, title) "
                    "values ('cnv_dup', :uid, 'chat', 'dup')"
                ),
                {"uid": a},
            )


async def test_auto_report_partial_unique_dedup(owner_engine) -> None:
    a = await _user(owner_engine, "report-auto-a@example.test")
    await _seed(owner_engine, a)
    async with owner_engine.begin() as conn:
        await conn.execute(
            text(
                "insert into review.report "
                "(report_id, user_id, conversation_id, type, period, trigger, status) "
                "values ('rpt_auto1', :uid, 'cnv_report', 'monthly', '2026-12', 'auto', 'pending')"
            ),
            {"uid": a},
        )
    # 同 (user_id, type, period) 的第二条 auto 非 failed 报告被部分唯一索引拦截。
    with pytest.raises(IntegrityError):
        async with owner_engine.begin() as conn:
            await conn.execute(
                text(
                    "insert into review.report "
                    "(report_id, user_id, conversation_id, type, period, trigger, status) "
                    "values ('rpt_auto2', :uid, 'cnv_report', 'monthly', '2026-12', 'auto', 'running')"
                ),
                {"uid": a},
            )
    # failed 不占用去重位，可以再次自动生成。
    async with owner_engine.begin() as conn:
        await conn.execute(
            text(
                "insert into review.report "
                "(report_id, user_id, conversation_id, type, period, trigger, status) "
                "values ('rpt_auto3', :uid, 'cnv_report', 'monthly', '2026-12', 'auto', 'failed')"
            ),
            {"uid": a},
        )
