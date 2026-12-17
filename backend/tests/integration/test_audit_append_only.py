"""审计表 append-only 与索引（T-AUD-01）直连验证。"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration

_INDEXES = {
    "ix_audit_actor_at_id",
    "ix_audit_action_at_id",
    "ix_audit_at_id",
    "ix_audit_purgeable",
}


async def _insert_audit(owner_engine) -> int:
    async with owner_engine.begin() as conn:
        return (
            await conn.execute(
                text(
                    "insert into platform.audit_log (action, meta, source) "
                    "values ('auth.login', '{}'::jsonb, 'api') returning id"
                )
            )
        ).scalar_one()


async def test_audit_indexes_exist(owner_engine) -> None:
    async with owner_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "select indexname from pg_indexes "
                    "where schemaname = 'platform' and tablename = 'audit_log'"
                )
            )
        ).scalars()
    assert set(rows) >= _INDEXES


async def test_app_role_cannot_update_or_delete(owner_engine, app_engine) -> None:
    audit_id = await _insert_audit(owner_engine)

    async with app_engine.connect() as conn:
        with pytest.raises(DBAPIError):
            await conn.execute(
                text("update platform.audit_log set action = 'tampered' where id = :id"),
                {"id": audit_id},
            )

    async with app_engine.connect() as conn:
        with pytest.raises(DBAPIError):
            await conn.execute(
                text("delete from platform.audit_log where id = :id"),
                {"id": audit_id},
            )

    async with owner_engine.connect() as conn:
        action = (
            await conn.execute(
                text("select action from platform.audit_log where id = :id"),
                {"id": audit_id},
            )
        ).scalar_one()
    assert action == "auth.login"


async def test_owner_role_can_delete(owner_engine) -> None:
    audit_id = await _insert_audit(owner_engine)
    async with owner_engine.begin() as conn:
        await conn.execute(
            text("delete from platform.audit_log where id = :id"),
            {"id": audit_id},
        )
    async with owner_engine.connect() as conn:
        remaining = (
            await conn.execute(
                text("select count(*) from platform.audit_log where id = :id"),
                {"id": audit_id},
            )
        ).scalar_one()
    assert remaining == 0
