"""认知策略 P1：人物画像快照（迁移 0037，2026-12-19）

设计 `docs/architecture/2026-12-18-cognitive-strategy-p1-design.md` §4.3/§9。

- 单表 `review.persona_snapshot`：用户 × 期间 × 引擎版本 × 输入指纹唯一（同期间同输入幂等）。
- 全部带 `user_id` 并启用 tenant RLS（`scripts/ci/gate_rls_coverage.py` 动态计数）。
- 枚举列用 text + CHECK；中性标签/维度/证据为 JSONB，不下沉为宽表。
- `schema_version` 升 0037；downgrade 删表并恢复 0036。

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-19
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PLATFORM_SCHEMA = "platform"
SCHEMA = "review"
SCHEMA_VERSION = "0037_persona"
PREVIOUS_SCHEMA_VERSION = "0036_strategy_eval"
APP_VERSION = "0.1.0"

TENANT_PREDICATE = "user_id = NULLIF(current_setting('app.user_id', true), '')::uuid"


def _stamp_schema_version(version: str) -> None:
    op.execute(
        "INSERT INTO platform.schema_version (id, version, app_version, applied_at) "
        f"VALUES (1, '{version}', '{APP_VERSION}', now()) "
        "ON CONFLICT (id) DO UPDATE SET version = EXCLUDED.version, "
        "app_version = EXCLUDED.app_version, applied_at = EXCLUDED.applied_at"
    )


def _enable_rls(table: str) -> None:
    op.execute(f"ALTER TABLE {SCHEMA}.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {SCHEMA}.{table}")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {SCHEMA}.{table} "
        f"USING ({TENANT_PREDICATE}) WITH CHECK ({TENANT_PREDICATE})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {SCHEMA}.{table} TO stock_app")
    op.execute(f"GRANT SELECT ON {SCHEMA}.{table} TO stock_backup")


def upgrade() -> None:
    op.create_table(
        "persona_snapshot",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("engine_version", sa.String(length=32), nullable=False),
        sa.Column("features_version", sa.String(length=32), nullable=False),
        sa.Column("inputs_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "sample",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "dimensions",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "tags",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "comparison",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "missing",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "computed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            [f"{PLATFORM_SCHEMA}.user.id"],
            name="fk_persona_snapshot_user",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id",
            "period_start",
            "period_end",
            "engine_version",
            "inputs_hash",
            name="uq_persona_user_period_engine_inputs",
        ),
        sa.CheckConstraint("status in ('ok','partial','insufficient')", name="ck_persona_status"),
        sa.CheckConstraint("period_start <= period_end", name="ck_persona_period"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_persona_user_period",
        "persona_snapshot",
        ["user_id", sa.text("period_end DESC")],
        schema=SCHEMA,
    )
    _enable_rls("persona_snapshot")
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {SCHEMA}.persona_snapshot")
    op.execute(f"ALTER TABLE {SCHEMA}.persona_snapshot DISABLE ROW LEVEL SECURITY")
    op.drop_table("persona_snapshot", schema=SCHEMA)
    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
