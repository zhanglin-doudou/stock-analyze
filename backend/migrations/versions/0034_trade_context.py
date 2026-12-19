"""认知策略 P0：逐笔入场/退出上下文 `review.trade_context`（2026-12-18）

设计 `docs/architecture/2026-12-18-cognitive-strategy-data-design.md` §5.1/附录 A.4。

- 行域：只对 `trade_position_snapshot` 的 stock/fund 行生成；bond/other 不生成上下文。
- 唯一键 `(user_id, trade_dedupe_key, definition_version, scenario_hash)`；
  `scenario_source` 仅 default/user，`forward_status/feature_status/missing` 为 JSONB。
- tenant RLS；`schema_version` 升 0034，downgrade 恢复 0033。

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PLATFORM_SCHEMA = "platform"
SCHEMA = "review"
SCHEMA_VERSION = "0034_trade_context"
PREVIOUS_SCHEMA_VERSION = "0033_holding_daily"
APP_VERSION = "0.1.0"

TENANT_PREDICATE = "user_id = NULLIF(current_setting('app.user_id', true), '')::uuid"


def _stamp_schema_version(version: str) -> None:
    op.execute(
        "INSERT INTO platform.schema_version (id, version, app_version, applied_at) "
        f"VALUES (1, '{version}', '{APP_VERSION}', now()) "
        "ON CONFLICT (id) DO UPDATE SET version = EXCLUDED.version, "
        "app_version = EXCLUDED.app_version, applied_at = EXCLUDED.applied_at"
    )


def upgrade() -> None:
    op.create_table(
        "trade_context",
        sa.Column("id", sa.String(length=40), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("trade_dedupe_key", sa.String(length=128), nullable=False),
        sa.Column("trade_id", sa.String(length=40), nullable=False),
        sa.Column("trade_version", sa.Integer(), nullable=False),
        sa.Column("side", sa.String(length=8), nullable=False),
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("security_code", sa.String(length=16), nullable=False),
        sa.Column("security_name", sa.String(length=64), nullable=False),
        sa.Column("definition_version", sa.String(length=16), nullable=False),
        sa.Column("asset_definition_version", sa.String(length=16), nullable=False),
        sa.Column("scenario_code", sa.String(length=32), nullable=False),
        sa.Column("scenario_source", sa.String(length=16), nullable=False),
        sa.Column("scenario_hash", sa.String(length=64), nullable=False),
        sa.Column("stop_pct_bps", sa.Integer(), nullable=False),
        sa.Column("target_pct_bps", sa.Integer(), nullable=False),
        sa.Column("horizon_bars", sa.Integer(), nullable=False),
        sa.Column("measure_start_date", sa.Date(), nullable=True),
        sa.Column("measure_end_date", sa.Date(), nullable=True),
        sa.Column("entry_net_price_units", sa.BigInteger(), nullable=True),
        sa.Column("avg_cost_before_units", sa.BigInteger(), nullable=True),
        sa.Column("position_before_units", sa.BigInteger(), nullable=True),
        sa.Column("position_after_units", sa.BigInteger(), nullable=True),
        sa.Column("weight_mv_total_before_units", sa.BigInteger(), nullable=True),
        sa.Column("weight_mv_total_after_units", sa.BigInteger(), nullable=True),
        sa.Column("weight_cost_total_before_units", sa.BigInteger(), nullable=True),
        sa.Column("weight_cost_total_after_units", sa.BigInteger(), nullable=True),
        sa.Column("weight_mv_equity_before_units", sa.BigInteger(), nullable=True),
        sa.Column("weight_mv_equity_after_units", sa.BigInteger(), nullable=True),
        sa.Column("weight_cost_equity_before_units", sa.BigInteger(), nullable=True),
        sa.Column("weight_cost_equity_after_units", sa.BigInteger(), nullable=True),
        sa.Column("industry_weight_before_units", sa.BigInteger(), nullable=True),
        sa.Column("industry_weight_after_units", sa.BigInteger(), nullable=True),
        sa.Column("industry_status_before", sa.String(length=16), nullable=False),
        sa.Column("industry_status_after", sa.String(length=16), nullable=False),
        sa.Column("ret_5d_pre_units", sa.BigInteger(), nullable=True),
        sa.Column("ret_20d_pre_units", sa.BigInteger(), nullable=True),
        sa.Column("up_streak_pre", sa.Integer(), nullable=True),
        sa.Column("dist_high_20_units", sa.BigInteger(), nullable=True),
        sa.Column("dist_high_60_units", sa.BigInteger(), nullable=True),
        sa.Column("fee_bps_units", sa.BigInteger(), nullable=True),
        sa.Column("ret_vs_cost_units", sa.BigInteger(), nullable=True),
        sa.Column("holding_trading_days", sa.Integer(), nullable=True),
        sa.Column("mfe_pct_units", sa.BigInteger(), nullable=True),
        sa.Column("mae_pct_units", sa.BigInteger(), nullable=True),
        sa.Column("mfe_day_index", sa.Integer(), nullable=True),
        sa.Column("mae_day_index", sa.Integer(), nullable=True),
        sa.Column("days_to_stop", sa.Integer(), nullable=True),
        sa.Column("days_to_target", sa.Integer(), nullable=True),
        sa.Column("first_hit", sa.String(length=16), nullable=True),
        sa.Column("post_buy_5_units", sa.BigInteger(), nullable=True),
        sa.Column("post_buy_10_units", sa.BigInteger(), nullable=True),
        sa.Column("post_buy_20_units", sa.BigInteger(), nullable=True),
        sa.Column("post_sell_5_units", sa.BigInteger(), nullable=True),
        sa.Column("post_sell_10_units", sa.BigInteger(), nullable=True),
        sa.Column("post_sell_20_units", sa.BigInteger(), nullable=True),
        sa.Column("max_close_20_units", sa.BigInteger(), nullable=True),
        sa.Column(
            "forward_status",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "feature_status",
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
        sa.Column("status", sa.String(length=16), nullable=False, server_default="ok"),
        sa.Column("bars_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("holding_definition_version", sa.String(length=32), nullable=False),
        sa.Column("holdings_built_through", sa.Date(), nullable=False),
        sa.Column("data_as_of", sa.Date(), nullable=True),
        sa.Column("sector_as_of", sa.Date(), nullable=True),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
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
            name="fk_trade_context_user",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id",
            "trade_dedupe_key",
            "definition_version",
            "scenario_hash",
            name="uq_trade_context_user_dedupe_scenario",
        ),
        sa.CheckConstraint("side in ('buy','sell')", name="ck_trade_context_side"),
        sa.CheckConstraint(
            "status in ('ok','degraded','insufficient','blocked','orphan')",
            name="ck_trade_context_status",
        ),
        sa.CheckConstraint(
            "scenario_source in ('default','user')",
            name="ck_trade_context_scenario_source",
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_trade_context_user_date",
        "trade_context",
        ["user_id", "trade_date", "id"],
        schema=SCHEMA,
    )
    op.create_index(
        "ix_trade_context_user_trade", "trade_context", ["user_id", "trade_id"], schema=SCHEMA
    )
    op.create_index(
        "ix_trade_context_user_scenario",
        "trade_context",
        ["user_id", "scenario_hash"],
        schema=SCHEMA,
    )
    op.execute(f"ALTER TABLE {SCHEMA}.trade_context ENABLE ROW LEVEL SECURITY")
    op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {SCHEMA}.trade_context")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {SCHEMA}.trade_context "
        f"USING ({TENANT_PREDICATE}) WITH CHECK ({TENANT_PREDICATE})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {SCHEMA}.trade_context TO stock_app")
    op.execute(f"GRANT SELECT ON {SCHEMA}.trade_context TO stock_backup")
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {SCHEMA}.trade_context")
    op.execute(f"ALTER TABLE {SCHEMA}.trade_context DISABLE ROW LEVEL SECURITY")
    op.drop_table("trade_context", schema=SCHEMA)
    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
