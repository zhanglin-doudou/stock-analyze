"""认知策略 P1：策略评估运行 / 结果 / 证据（迁移 0036，2026-12-19）

设计 `docs/architecture/2026-12-18-cognitive-strategy-p1-design.md` §4.2。

- 三张表全部带 `user_id` 并启用 tenant RLS（`scripts/ci/gate_rls_coverage.py` 动态计数）。
- `job_id` 用 `varchar(40)` 对齐 `platform.job.id`（`job_*` 字符串，非 UUID；
  与 0035 `strategy_document_version.extraction_job_id` 同口径）。
- 枚举列用 text + CHECK（新值免迁移）；数值一律 `*_units` 标度整数。
- 追加 API-162 手工规则并发约束：同文档 + 同源版本 + 同 `rule_type` 的
  `manual-*` 规则在 `draft/confirmed` 状态下唯一（`rejected/superseded` 保留审计，
  不占用唯一位），由 DB 部分唯一索引兜底并发创建。
- `schema_version` 升 0036；downgrade 依次删证据/结果/运行与部分唯一索引并恢复 0035。

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-19
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PLATFORM_SCHEMA = "platform"
SCHEMA = "review"
SCHEMA_VERSION = "0036_strategy_eval"
PREVIOUS_SCHEMA_VERSION = "0035_strategy_docs"
APP_VERSION = "0.1.0"

TENANT_PREDICATE = "user_id = NULLIF(current_setting('app.user_id', true), '')::uuid"
MANUAL_RULE_PREDICATE = "clause_key LIKE 'manual-%' AND status IN ('draft','confirmed')"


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
        "strategy_eval_run",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("strategy_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("strategy_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="queued"),
        sa.Column("engine_version", sa.String(length=32), nullable=False),
        sa.Column("features_version", sa.String(length=32), nullable=False),
        sa.Column("rule_catalog_version", sa.String(length=32), nullable=False),
        sa.Column("rules_hash", sa.String(length=64), nullable=False),
        sa.Column("inputs_hash", sa.String(length=64), nullable=False),
        sa.Column("force", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("data_as_of", sa.Date(), nullable=True),
        sa.Column("holdings_built_through", sa.Date(), nullable=True),
        sa.Column("sector_as_of", sa.Date(), nullable=True),
        sa.Column(
            "summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("job_id", sa.String(length=40), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            [f"{PLATFORM_SCHEMA}.user.id"],
            name="fk_strategy_eval_run_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["strategy_id"],
            [f"{SCHEMA}.strategy_document.id"],
            name="fk_strategy_eval_run_document",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["strategy_version_id"],
            [f"{SCHEMA}.strategy_document_version.id"],
            name="fk_strategy_eval_run_version",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status in ('queued','running','succeeded','failed','cancelled')",
            name="ck_strategy_eval_run_status",
        ),
        sa.CheckConstraint("period_start <= period_end", name="ck_strategy_eval_run_period"),
        schema=SCHEMA,
    )

    op.create_table(
        "strategy_eval_result",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("rule_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("verdict", sa.String(length=16), nullable=False),
        sa.Column("measured_units", sa.BigInteger(), nullable=True),
        sa.Column("measured_scale", sa.SmallInteger(), nullable=True),
        sa.Column("threshold_units", sa.BigInteger(), nullable=False),
        sa.Column("threshold_scale", sa.SmallInteger(), nullable=False),
        sa.Column("threshold_max_units", sa.BigInteger(), nullable=True),
        sa.Column("threshold_max_scale", sa.SmallInteger(), nullable=True),
        sa.Column("sample_n", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("applicable_n", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sample_min", sa.Integer(), nullable=False),
        sa.Column(
            "evidence_summary",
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
        sa.Column("explanation_md", sa.Text(), nullable=True),
        sa.Column(
            "computed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            [f"{PLATFORM_SCHEMA}.user.id"],
            name="fk_strategy_eval_result_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            [f"{SCHEMA}.strategy_eval_run.id"],
            name="fk_strategy_eval_result_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["rule_id"],
            [f"{SCHEMA}.strategy_rule.id"],
            name="fk_strategy_eval_result_rule",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "rule_id", name="uq_strategy_eval_result_run_rule"),
        sa.CheckConstraint(
            "verdict in ('pass','violation','insufficient','not_applicable')",
            name="ck_strategy_eval_result_verdict",
        ),
        sa.CheckConstraint(
            "measured_scale is null or measured_scale between 0 and 8",
            name="ck_strategy_eval_result_measured_scale",
        ),
        sa.CheckConstraint(
            "threshold_scale between 0 and 8", name="ck_strategy_eval_result_threshold_scale"
        ),
        sa.CheckConstraint(
            "threshold_max_scale is null or threshold_max_scale between 0 and 8",
            name="ck_strategy_eval_result_threshold_max_scale",
        ),
        schema=SCHEMA,
    )

    op.create_table(
        "strategy_eval_evidence",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("result_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("evidence_type", sa.String(length=32), nullable=False),
        sa.Column("evidence_id", sa.String(length=64), nullable=False),
        sa.Column("evidence_date", sa.Date(), nullable=True),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("value_units", sa.BigInteger(), nullable=True),
        sa.Column("value_scale", sa.SmallInteger(), nullable=True),
        sa.Column("unit", sa.String(length=16), nullable=True),
        sa.Column("value_display", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("api_path", sa.Text(), nullable=False),
        sa.Column("definition_version", sa.String(length=32), nullable=False),
        sa.Column("data_as_of", sa.Date(), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            [f"{PLATFORM_SCHEMA}.user.id"],
            name="fk_strategy_eval_evidence_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            [f"{SCHEMA}.strategy_eval_run.id"],
            name="fk_strategy_eval_evidence_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["result_id"],
            [f"{SCHEMA}.strategy_eval_result.id"],
            name="fk_strategy_eval_evidence_result",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("result_id", "rank", name="uq_strategy_eval_evidence_result_rank"),
        sa.CheckConstraint(
            "evidence_type in "
            "('holding','exposure','trade_context','trade_position_snapshot','trade','round','metric')",
            name="ck_strategy_eval_evidence_type",
        ),
        sa.CheckConstraint(
            "value_scale is null or value_scale between 0 and 8",
            name="ck_strategy_eval_evidence_value_scale",
        ),
        schema=SCHEMA,
    )

    op.create_index(
        "ix_strategy_eval_run_inputs",
        "strategy_eval_run",
        ["user_id", "inputs_hash"],
        schema=SCHEMA,
    )
    op.create_index(
        "ix_strategy_eval_run_user_created",
        "strategy_eval_run",
        ["user_id", sa.text("created_at DESC")],
        schema=SCHEMA,
    )
    op.create_index(
        "ix_strategy_eval_run_status",
        "strategy_eval_run",
        ["user_id", "status"],
        schema=SCHEMA,
    )
    op.create_index(
        "ix_strategy_eval_result_run",
        "strategy_eval_result",
        ["run_id", "verdict"],
        schema=SCHEMA,
    )
    op.create_index(
        "ix_strategy_eval_evidence_result",
        "strategy_eval_evidence",
        ["result_id", "rank"],
        schema=SCHEMA,
    )

    # API-162 并发兜底：同文档 + 同源版本 + 同 rule_type 的 manual 规则在
    # draft/confirmed 状态下唯一（应用层先查，DB 索引兜住并发创建）。
    op.create_index(
        "uq_strategy_rule_manual_type_active",
        "strategy_rule",
        ["strategy_id", "source_version_id", "rule_type"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text(MANUAL_RULE_PREDICATE),
    )

    for table in ("strategy_eval_run", "strategy_eval_result", "strategy_eval_evidence"):
        _enable_rls(table)
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    for table in ("strategy_eval_evidence", "strategy_eval_result", "strategy_eval_run"):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {SCHEMA}.{table}")
        op.execute(f"ALTER TABLE {SCHEMA}.{table} DISABLE ROW LEVEL SECURITY")
    op.drop_index(
        "uq_strategy_rule_manual_type_active",
        table_name="strategy_rule",
        schema=SCHEMA,
    )
    op.drop_table("strategy_eval_evidence", schema=SCHEMA)
    op.drop_table("strategy_eval_result", schema=SCHEMA)
    op.drop_table("strategy_eval_run", schema=SCHEMA)
    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
