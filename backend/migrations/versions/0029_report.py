"""LLM 可定制报告：薄元数据 + 模板 + 调度事件（2026-12-13）

设计 `docs/architecture/2026-12-13-llm-skill-md-reports.md` §5.2。

- `platform.chat_conversation` 增 `kind`（chat/report），唯一约束由 `(user_id)`
  改为 `(user_id, kind)`：报告会话只存正文与 trace，不参与问答历史读取，
  清空聊天也不删除报告会话（AC-18/AC-19）。
- 新增 `review.report`（薄元数据，正文在 chat_message、trace 在 chat_*）、
  `review.report_template`（用户副本）、`review.report_schedule_event`
  （FR-4.6 missed 可见性）；三表均启用 tenant RLS。
- 自动报告硬去重：部分唯一索引 `(user_id, type, period) where trigger='auto'
  and status <> 'failed'`；`turn_id` 非空时部分唯一 `(user_id, turn_id)`。

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PLATFORM_SCHEMA = "platform"
SCHEMA = "review"
SCHEMA_VERSION = "0029_report"
PREVIOUS_SCHEMA_VERSION = "0028_retire_import_legacy"
APP_VERSION = "0.1.0"

TENANT_PREDICATE = "user_id = NULLIF(current_setting('app.user_id', true), '')::uuid"
RLS_TABLES: tuple[str, ...] = (
    "report",
    "report_template",
    "report_schedule_event",
)


def _stamp_schema_version(version: str) -> None:
    op.execute(
        "INSERT INTO platform.schema_version (id, version, app_version, applied_at) "
        f"VALUES (1, '{version}', '{APP_VERSION}', now()) "
        "ON CONFLICT (id) DO UPDATE SET version = EXCLUDED.version, "
        "app_version = EXCLUDED.app_version, applied_at = EXCLUDED.applied_at"
    )


def _create_report() -> None:
    op.create_table(
        "report",
        sa.Column("report_id", sa.String(length=40), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(f"{PLATFORM_SCHEMA}.user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            sa.String(length=40),
            sa.ForeignKey(f"{PLATFORM_SCHEMA}.chat_conversation.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "turn_id",
            sa.String(length=40),
            sa.ForeignKey(f"{PLATFORM_SCHEMA}.chat_turn.id", ondelete="RESTRICT"),
        ),
        sa.Column("type", sa.String(length=16), nullable=False),
        sa.Column("period", sa.String(length=32), nullable=False),
        sa.Column("trigger", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("skill_hash", sa.String(length=80)),
        sa.Column("skill_content", sa.Text()),
        sa.Column("data_as_of", sa.Date()),
        sa.Column("error", sa.Text()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("type in ('monthly','annual')", name="ck_report_type"),
        sa.CheckConstraint("trigger in ('manual','auto')", name="ck_report_trigger"),
        sa.CheckConstraint(
            "status in ('pending','running','succeeded','failed')", name="ck_report_status"
        ),
        schema=SCHEMA,
    )
    op.execute(
        f"CREATE INDEX ix_report_user_type_period_at ON {SCHEMA}.report "
        "(user_id, type, period, created_at DESC)"
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_report_turn ON {SCHEMA}.report (user_id, turn_id) "
        "WHERE turn_id IS NOT NULL"
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_report_auto ON {SCHEMA}.report (user_id, type, period) "
        "WHERE trigger = 'auto' AND status <> 'failed'"
    )


def _create_report_template() -> None:
    op.create_table(
        "report_template",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(f"{PLATFORM_SCHEMA}.user.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("type", sa.String(length=16), primary_key=True),
        sa.Column("skill_hash", sa.String(length=80), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("type in ('monthly','annual')", name="ck_report_template_type"),
        schema=SCHEMA,
    )


def _create_report_schedule_event() -> None:
    op.create_table(
        "report_schedule_event",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(f"{PLATFORM_SCHEMA}.user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("type", sa.String(length=16), nullable=False),
        sa.Column("period", sa.String(length=32), nullable=False),
        sa.Column("event", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.String(length=64)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("event in ('enqueued','missed')", name="ck_report_event_event"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_report_schedule_event_user_at",
        "report_schedule_event",
        ["user_id", "created_at"],
        schema=SCHEMA,
    )


def _enable_rls() -> None:
    for table in RLS_TABLES:
        op.execute(f"ALTER TABLE {SCHEMA}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {SCHEMA}.{table}")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {SCHEMA}.{table} "
            f"USING ({TENANT_PREDICATE}) WITH CHECK ({TENANT_PREDICATE})"
        )


def _grant_roles() -> None:
    tables = ", ".join(f"{SCHEMA}.{table}" for table in RLS_TABLES)
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {tables} TO stock_app")
    op.execute(f"GRANT SELECT ON {tables} TO stock_backup")
    op.execute(
        f"GRANT USAGE, SELECT ON SEQUENCE {SCHEMA}.report_schedule_event_id_seq TO stock_app"
    )


def _add_conversation_kind() -> None:
    op.add_column(
        "chat_conversation",
        sa.Column("kind", sa.Text(), nullable=False, server_default=sa.text("'chat'")),
        schema=PLATFORM_SCHEMA,
    )
    op.drop_constraint(
        "uq_chat_conversation_user", "chat_conversation", schema=PLATFORM_SCHEMA, type_="unique"
    )
    op.create_unique_constraint(
        "uq_chat_conversation_user_kind",
        "chat_conversation",
        ["user_id", "kind"],
        schema=PLATFORM_SCHEMA,
    )
    op.create_check_constraint(
        "ck_chat_conversation_kind",
        "chat_conversation",
        "kind in ('chat','report')",
        schema=PLATFORM_SCHEMA,
    )


def upgrade() -> None:
    _add_conversation_kind()
    _create_report()
    _create_report_template()
    _create_report_schedule_event()
    _enable_rls()
    _grant_roles()
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    for table in reversed(RLS_TABLES):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {SCHEMA}.{table}")
    op.drop_table("report_schedule_event", schema=SCHEMA)
    op.drop_table("report_template", schema=SCHEMA)
    op.drop_table("report", schema=SCHEMA)

    # 回退前先清掉报告会话（含其消息/轮次/调用），否则恢复 (user_id) 唯一约束会冲突。
    op.execute(f"DELETE FROM {PLATFORM_SCHEMA}.chat_conversation WHERE kind = 'report'")
    op.drop_constraint(
        "ck_chat_conversation_kind",
        "chat_conversation",
        schema=PLATFORM_SCHEMA,
        type_="check",
    )
    op.drop_constraint(
        "uq_chat_conversation_user_kind",
        "chat_conversation",
        schema=PLATFORM_SCHEMA,
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_chat_conversation_user",
        "chat_conversation",
        ["user_id"],
        schema=PLATFORM_SCHEMA,
    )
    op.drop_column("chat_conversation", "kind", schema=PLATFORM_SCHEMA)
    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
