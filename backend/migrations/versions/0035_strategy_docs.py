"""认知策略 P1：策略文档 / 版本 / 规则（迁移 0035，2026-12-18）

设计 `docs/architecture/2026-12-18-cognitive-strategy-p1-design.md` §4.1。

- 三张表全部带 `user_id` 并启用 tenant RLS（`scripts/ci/gate_rls_coverage.py` 动态计数）。
- `current_version_id` 用 **deferrable initially deferred** FK：同一事务里先插版本、
  再回填文档当前版本，避免循环依赖。
- 枚举列用 text + CHECK（新值免迁移）；金额/比例一律 `*_units` 标度整数。
- `schema_version` 升 0035；downgrade 依次删规则/版本/文档并恢复 0034。

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PLATFORM_SCHEMA = "platform"
SCHEMA = "review"
SCHEMA_VERSION = "0035_strategy_docs"
PREVIOUS_SCHEMA_VERSION = "0034_trade_context"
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
        "strategy_document",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("template_code", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="draft"),
        sa.Column("current_version_no", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("current_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("content_sha256", sa.String(length=64), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            [f"{PLATFORM_SCHEMA}.user.id"],
            name="fk_strategy_document_user",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "char_length(title) between 1 and 120", name="ck_strategy_document_title"
        ),
        sa.CheckConstraint(
            "status in ('draft','active','archived')", name="ck_strategy_document_status"
        ),
        schema=SCHEMA,
    )

    op.create_table(
        "strategy_document_version",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("strategy_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("content_md", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("content_bytes", sa.Integer(), nullable=False),
        sa.Column("change_note", sa.Text(), nullable=True),
        sa.Column(
            "extraction_status", sa.String(length=16), nullable=False, server_default="none"
        ),
        sa.Column("extraction_job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "extraction_summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "extraction_meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("extraction_error_code", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            [f"{PLATFORM_SCHEMA}.user.id"],
            name="fk_strategy_version_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["strategy_id"],
            [f"{SCHEMA}.strategy_document.id"],
            name="fk_strategy_version_document",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "strategy_id", "version_no", name="uq_strategy_version_strategy_no"
        ),
        sa.CheckConstraint(
            "extraction_status in ('none','pending','succeeded','failed')",
            name="ck_strategy_version_extraction_status",
        ),
        schema=SCHEMA,
    )

    op.create_foreign_key(
        "fk_strategy_current_version",
        "strategy_document",
        "strategy_document_version",
        ["current_version_id"],
        ["id"],
        source_schema=SCHEMA,
        referent_schema=SCHEMA,
        deferrable=True,
        initially="DEFERRED",
    )

    op.create_table(
        "strategy_rule",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("strategy_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("clause_key", sa.String(length=64), nullable=False),
        sa.Column("rule_key", sa.String(length=64), nullable=False),
        sa.Column("rule_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("rule_type", sa.String(length=64), nullable=False),
        sa.Column("threshold_units", sa.BigInteger(), nullable=False),
        sa.Column("threshold_scale", sa.SmallInteger(), nullable=False),
        sa.Column("threshold_max_units", sa.BigInteger(), nullable=True),
        sa.Column("threshold_max_scale", sa.SmallInteger(), nullable=True),
        sa.Column("unit", sa.String(length=16), nullable=False),
        sa.Column("sample_min", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="draft"),
        sa.Column("confidence_ppm", sa.Integer(), nullable=True),
        sa.Column(
            "source_span", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
        sa.Column("source_quote", sa.Text(), nullable=True),
        sa.Column("source_quote_sha256", sa.String(length=64), nullable=True),
        sa.Column("explanation_md", sa.Text(), nullable=True),
        sa.Column("manual_edited", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "reconfirm_required", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("rule_params_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "rule_params",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            [f"{PLATFORM_SCHEMA}.user.id"],
            name="fk_strategy_rule_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["strategy_id"],
            [f"{SCHEMA}.strategy_document.id"],
            name="fk_strategy_rule_document",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_version_id"],
            [f"{SCHEMA}.strategy_document_version.id"],
            name="fk_strategy_rule_source_version",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_version_id",
            "clause_key",
            "rule_version",
            name="uq_strategy_rule_source_clause_version",
        ),
        sa.CheckConstraint("threshold_scale between 0 and 8", name="ck_strategy_rule_scale"),
        sa.CheckConstraint(
            "threshold_max_scale is null or threshold_max_scale between 0 and 8",
            name="ck_strategy_rule_max_scale",
        ),
        sa.CheckConstraint(
            "confidence_ppm is null or confidence_ppm between 0 and 1000000",
            name="ck_strategy_rule_confidence",
        ),
        sa.CheckConstraint(
            "status in ('draft','confirmed','rejected','superseded')",
            name="ck_strategy_rule_status",
        ),
        schema=SCHEMA,
    )

    op.create_index(
        "ix_strategy_document_user_status",
        "strategy_document",
        ["user_id", "status", sa.text("updated_at DESC")],
        schema=SCHEMA,
    )
    op.create_index(
        "ix_strategy_version_strategy",
        "strategy_document_version",
        ["strategy_id", sa.text("version_no DESC")],
        schema=SCHEMA,
    )
    op.create_index(
        "ix_strategy_rule_strategy_status",
        "strategy_rule",
        ["strategy_id", "status"],
        schema=SCHEMA,
    )
    op.create_index(
        "ix_strategy_rule_source_clause",
        "strategy_rule",
        ["source_version_id", "clause_key", sa.text("rule_version DESC")],
        schema=SCHEMA,
    )

    for table in ("strategy_document", "strategy_document_version", "strategy_rule"):
        _enable_rls(table)
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    op.drop_constraint(
        "fk_strategy_current_version", "strategy_document", schema=SCHEMA, type_="foreignkey"
    )
    for table in ("strategy_rule", "strategy_document_version", "strategy_document"):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {SCHEMA}.{table}")
        op.execute(f"ALTER TABLE {SCHEMA}.{table} DISABLE ROW LEVEL SECURITY")
    op.drop_table("strategy_rule", schema=SCHEMA)
    op.drop_table("strategy_document_version", schema=SCHEMA)
    op.drop_table("strategy_document", schema=SCHEMA)
    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
