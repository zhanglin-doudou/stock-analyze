"""认知策略 P0：逐日持仓 / 组合暴露 / 逐笔持仓快照（2026-12-18）

设计 `docs/architecture/2026-12-18-cognitive-strategy-data-design.md` §5.1/附录 A.1~A.3。

- 新建 `review.holding_daily`（非 blocked 日的非零持仓）、
  `review.portfolio_exposure_daily`（镜像 asset_daily 日期，金额副本 + asset_daily_id）、
  `review.trade_position_snapshot`（资产重放副产物的逐笔 before/after）。
- `review.asset_build_state` 增 H7 列（持仓/暴露/快照第二水位线）：
  `holdings_definition_version/holdings_built_through/holdings_status/
  holdings_status_reason/sector_as_of/holding_rows_count/exposure_rows_count/
  snapshot_rows_count`。资产会计版本复用既有 `definition_version`，
  **不新增** `asset_definition_version` 列。
- 三表启用 tenant RLS；`schema_version` 升 0033，downgrade 恢复 0032。
- 状态枚举：`holding_daily.status` 仅 ok/degraded（blocked 日不写行）；
  `exposure.status` ok/degraded/blocked（stale 只在读路径派生，不落库）；
  `snapshot.status` ok/blocked/orphan。

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PLATFORM_SCHEMA = "platform"
SCHEMA = "review"
SCHEMA_VERSION = "0033_holding_daily"
PREVIOUS_SCHEMA_VERSION = "0032_report_share"
APP_VERSION = "0.1.0"

TENANT_PREDICATE = "user_id = NULLIF(current_setting('app.user_id', true), '')::uuid"
RLS_TABLES: tuple[str, ...] = (
    "holding_daily",
    "portfolio_exposure_daily",
    "trade_position_snapshot",
)

H7_COLUMNS: tuple[tuple[str, sa.types.TypeEngine[object], bool], ...] = (
    ("holdings_definition_version", sa.String(length=32), True),
    ("holdings_built_through", sa.Date(), True),
    ("holdings_status", sa.String(length=16), True),
    ("holdings_status_reason", sa.String(length=256), True),
    ("sector_as_of", sa.Date(), True),
    ("holding_rows_count", sa.Integer(), False),
    ("exposure_rows_count", sa.Integer(), False),
    ("snapshot_rows_count", sa.Integer(), False),
)


def _stamp_schema_version(version: str) -> None:
    op.execute(
        "INSERT INTO platform.schema_version (id, version, app_version, applied_at) "
        f"VALUES (1, '{version}', '{APP_VERSION}', now()) "
        "ON CONFLICT (id) DO UPDATE SET version = EXCLUDED.version, "
        "app_version = EXCLUDED.app_version, applied_at = EXCLUDED.applied_at"
    )


def _create_holding_daily() -> None:
    op.create_table(
        "holding_daily",
        sa.Column("id", sa.String(length=40), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("security_code", sa.String(length=16), nullable=False),
        sa.Column("security_name", sa.String(length=64), nullable=False),
        sa.Column("asset_class", sa.String(length=16), nullable=False),
        sa.Column("quantity_units", sa.BigInteger(), nullable=False),
        sa.Column("cost_units", sa.BigInteger(), nullable=False),
        sa.Column("avg_cost_units", sa.BigInteger(), nullable=False),
        sa.Column("close_price_units", sa.BigInteger(), nullable=True),
        sa.Column("market_value_units", sa.BigInteger(), nullable=False),
        sa.Column("unrealized_pnl_units", sa.BigInteger(), nullable=False),
        sa.Column("weight_mv_total_units", sa.BigInteger(), nullable=True),
        sa.Column("weight_cost_total_units", sa.BigInteger(), nullable=True),
        sa.Column("weight_mv_equity_units", sa.BigInteger(), nullable=True),
        sa.Column("weight_cost_equity_units", sa.BigInteger(), nullable=True),
        sa.Column("weight_industry_units", sa.BigInteger(), nullable=True),
        sa.Column("industry_code", sa.String(length=32), nullable=True),
        sa.Column("industry_name", sa.String(length=64), nullable=True),
        sa.Column("industry_status", sa.String(length=16), nullable=False),
        sa.Column("industry_effective_from", sa.Date(), nullable=True),
        sa.Column("classification_version", sa.String(length=16), nullable=True),
        sa.Column("sector_as_of", sa.Date(), nullable=True),
        sa.Column("valuation_basis", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="ok"),
        sa.Column("status_reason", sa.String(length=256), nullable=True),
        sa.Column("definition_version", sa.String(length=16), nullable=False),
        sa.Column("rebuilt_at", sa.DateTime(timezone=True), nullable=False),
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
            name="fk_holding_daily_user",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id", "trade_date", "security_code", name="uq_holding_daily_user_date_code"
        ),
        sa.CheckConstraint("quantity_units > 0", name="ck_holding_daily_quantity"),
        sa.CheckConstraint("cost_units >= 0", name="ck_holding_daily_cost"),
        sa.CheckConstraint("avg_cost_units >= 0", name="ck_holding_daily_avg_cost"),
        sa.CheckConstraint("market_value_units >= 0", name="ck_holding_daily_market_value"),
        sa.CheckConstraint("status in ('ok','degraded')", name="ck_holding_daily_status"),
        sa.CheckConstraint(
            "industry_status in ('pit','not_covered','missing','not_applicable')",
            name="ck_holding_daily_industry_status",
        ),
        sa.CheckConstraint(
            "valuation_basis in ('market','cost','new_stock_cost')",
            name="ck_holding_daily_valuation_basis",
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_holding_daily_user_security_date",
        "holding_daily",
        ["user_id", "security_code", "trade_date"],
        schema=SCHEMA,
    )


def _create_exposure_daily() -> None:
    op.create_table(
        "portfolio_exposure_daily",
        sa.Column("id", sa.String(length=40), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("asset_daily_id", sa.String(length=40), nullable=False),
        sa.Column("cash_units", sa.BigInteger(), nullable=False),
        sa.Column("holding_market_value_units", sa.BigInteger(), nullable=False),
        sa.Column("total_assets_units", sa.BigInteger(), nullable=False),
        sa.Column("holding_cost_units", sa.BigInteger(), nullable=False),
        sa.Column("unrealized_pnl_units", sa.BigInteger(), nullable=False),
        sa.Column("equity_market_value_units", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("equity_cost_units", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column(
            "non_stock_market_value_units", sa.BigInteger(), nullable=False, server_default="0"
        ),
        sa.Column("mapped_market_value_units", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column(
            "unclassified_market_value_units",
            sa.BigInteger(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("coverage_units", sa.BigInteger(), nullable=True),
        sa.Column("equity_ratio_units", sa.BigInteger(), nullable=True),
        sa.Column("position_ratio_units", sa.BigInteger(), nullable=True),
        sa.Column("cash_ratio_units", sa.BigInteger(), nullable=True),
        sa.Column("holding_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("equity_holding_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("classified_holding_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("top1_mv_total_units", sa.BigInteger(), nullable=True),
        sa.Column("top3_mv_total_units", sa.BigInteger(), nullable=True),
        sa.Column("top1_mv_equity_units", sa.BigInteger(), nullable=True),
        sa.Column("top3_mv_equity_units", sa.BigInteger(), nullable=True),
        sa.Column("hhi_total_units", sa.BigInteger(), nullable=True),
        sa.Column("hhi_equity_units", sa.BigInteger(), nullable=True),
        sa.Column("industry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("industry_top1_units", sa.BigInteger(), nullable=True),
        sa.Column("industry_hhi_units", sa.BigInteger(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="ok"),
        sa.Column("status_reason", sa.String(length=256), nullable=True),
        sa.Column(
            "missing",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("data_as_of", sa.Date(), nullable=True),
        sa.Column("sector_as_of", sa.Date(), nullable=True),
        sa.Column("definition_version", sa.String(length=16), nullable=False),
        sa.Column("rebuilt_at", sa.DateTime(timezone=True), nullable=False),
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
            name="fk_exposure_daily_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["asset_daily_id"],
            [f"{SCHEMA}.asset_daily.id"],
            name="fk_exposure_daily_asset",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "trade_date", name="uq_exposure_daily_user_date"),
        sa.CheckConstraint(
            "total_assets_units = cash_units + holding_market_value_units",
            name="ck_exposure_daily_total",
        ),
        sa.CheckConstraint("holding_count >= 0", name="ck_exposure_daily_holding_count"),
        sa.CheckConstraint("equity_holding_count >= 0", name="ck_exposure_daily_equity_count"),
        sa.CheckConstraint(
            "classified_holding_count >= 0", name="ck_exposure_daily_classified_count"
        ),
        sa.CheckConstraint(
            "status in ('ok','degraded','blocked')", name="ck_exposure_daily_status"
        ),
        schema=SCHEMA,
    )


def _create_trade_position_snapshot() -> None:
    op.create_table(
        "trade_position_snapshot",
        sa.Column("id", sa.String(length=40), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("trade_dedupe_key", sa.String(length=128), nullable=False),
        sa.Column("trade_id", sa.String(length=40), nullable=False),
        sa.Column("trade_version", sa.Integer(), nullable=False),
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("side", sa.String(length=8), nullable=False),
        sa.Column("security_code", sa.String(length=16), nullable=False),
        sa.Column("quantity_before_units", sa.BigInteger(), nullable=False),
        sa.Column("quantity_after_units", sa.BigInteger(), nullable=False),
        sa.Column("cost_before_units", sa.BigInteger(), nullable=False),
        sa.Column("cost_after_units", sa.BigInteger(), nullable=False),
        sa.Column("avg_cost_before_units", sa.BigInteger(), nullable=True),
        sa.Column("avg_cost_after_units", sa.BigInteger(), nullable=True),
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
        sa.Column("streak_start_date", sa.Date(), nullable=True),
        sa.Column("streak_first_buy_net_units", sa.BigInteger(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="ok"),
        sa.Column(
            "missing",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("holding_definition_version", sa.String(length=32), nullable=False),
        sa.Column("asset_definition_version", sa.String(length=16), nullable=False),
        sa.Column("holdings_built_through", sa.Date(), nullable=False),
        sa.Column("data_as_of", sa.Date(), nullable=True),
        sa.Column("sector_as_of", sa.Date(), nullable=True),
        sa.Column("rebuilt_at", sa.DateTime(timezone=True), nullable=False),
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
            name="fk_tps_user",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id",
            "trade_dedupe_key",
            "holding_definition_version",
            name="uq_tps_user_dedupe_version",
        ),
        sa.CheckConstraint("side in ('buy','sell')", name="ck_tps_side"),
        sa.CheckConstraint("quantity_before_units >= 0", name="ck_tps_qty_before"),
        sa.CheckConstraint("quantity_after_units >= 0", name="ck_tps_qty_after"),
        sa.CheckConstraint("status in ('ok','blocked','orphan')", name="ck_tps_status"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_tps_user_date", "trade_position_snapshot", ["user_id", "trade_date"], schema=SCHEMA
    )
    op.create_index(
        "ix_tps_user_trade", "trade_position_snapshot", ["user_id", "trade_id"], schema=SCHEMA
    )


def _add_state_columns() -> None:
    for name, type_, nullable in H7_COLUMNS:
        kwargs: dict[str, object] = {"nullable": nullable}
        if not nullable:
            kwargs["server_default"] = "0"
        op.add_column("asset_build_state", sa.Column(name, type_, **kwargs), schema=SCHEMA)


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


def upgrade() -> None:
    _create_holding_daily()
    _create_exposure_daily()
    _create_trade_position_snapshot()
    _add_state_columns()
    _enable_rls()
    _grant_roles()
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    for table in reversed(RLS_TABLES):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {SCHEMA}.{table}")
        op.execute(f"ALTER TABLE {SCHEMA}.{table} DISABLE ROW LEVEL SECURITY")
    for name, _type, _nullable in reversed(H7_COLUMNS):
        op.drop_column("asset_build_state", name, schema=SCHEMA)
    op.drop_table("trade_position_snapshot", schema=SCHEMA)
    op.drop_table("portfolio_exposure_daily", schema=SCHEMA)
    op.drop_table("holding_daily", schema=SCHEMA)
    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
