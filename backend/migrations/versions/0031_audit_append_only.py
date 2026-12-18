"""审计表 append-only 与读取索引（T-AUD-01）

设计 `docs/architecture/2026-12-17-audit-log-read-design.md` §7.2/§7.4/§9.2。

- `platform.audit_log` 只允许追加：收回 `stock_app` 的 UPDATE/DELETE/TRUNCATE，
  并用触发器兜底（owner 迁移/purge 角色例外）。
- 补本人列表、action 过滤、全库聚合与 purge 所需索引。
- 不改表结构、不迁移数据；downgrade 恢复应用角色原授权。

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-17
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "platform"
SCHEMA_VERSION = "0031_audit_append_only"
PREVIOUS_SCHEMA_VERSION = "0030_report_auto_prefs"
APP_VERSION = "0.1.0"

_INDEXES: tuple[tuple[str, str], ...] = (
    (
        "ix_audit_actor_at_id",
        "ON platform.audit_log (actor_id, at DESC, id DESC)",
    ),
    (
        "ix_audit_action_at_id",
        "ON platform.audit_log (action, at DESC, id DESC)",
    ),
    (
        "ix_audit_at_id",
        "ON platform.audit_log (at DESC, id DESC)",
    ),
    (
        "ix_audit_purgeable",
        "ON platform.audit_log (at, id) WHERE action <> 'account.delete'",
    ),
)


def _stamp_schema_version(version: str) -> None:
    op.execute(
        "INSERT INTO platform.schema_version (id, version, app_version, applied_at) "
        f"VALUES (1, '{version}', '{APP_VERSION}', now()) "
        "ON CONFLICT (id) DO UPDATE SET version = EXCLUDED.version, "
        "app_version = EXCLUDED.app_version, applied_at = EXCLUDED.applied_at"
    )


def upgrade() -> None:
    for name, definition in _INDEXES:
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} {definition}")

    op.execute(
        "REVOKE UPDATE, DELETE, TRUNCATE ON platform.audit_log FROM stock_app"
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION platform.audit_log_append_only()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
          IF current_user = 'stock_owner' THEN
            RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
          END IF;
          RAISE EXCEPTION 'platform.audit_log is append-only'
            USING ERRCODE = '42501';
        END;
        $$
        """
    )
    op.execute("DROP TRIGGER IF EXISTS trg_audit_log_append_only ON platform.audit_log")
    op.execute(
        """
        CREATE TRIGGER trg_audit_log_append_only
        BEFORE UPDATE OR DELETE ON platform.audit_log
        FOR EACH ROW EXECUTE FUNCTION platform.audit_log_append_only()
        """
    )
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_audit_log_append_only ON platform.audit_log")
    op.execute("DROP FUNCTION IF EXISTS platform.audit_log_append_only()")
    # 恢复 0001 的运行时授权（仅回滚场景；正常状态不应恢复篡改权限）。
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON platform.audit_log TO stock_app")

    for name, _definition in reversed(_INDEXES):
        op.execute(f"DROP INDEX IF EXISTS platform.{name}")

    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
