"""用户基准：证券目录 `market.instrument` 与同步状态（迁移 0038，2026-12-20）

设计 `docs/architecture/2026-12-20-benchmark-instrument-and-base100-chart.md` §4/§10.1。

- 新建 `market.instrument`（公共缓存，无 RLS、无 user_id、可再生）：
  类型化 id `idx:/etf:/stock:` + 历史别名（source=legacy）；
- 新建 `market.instrument_sync_state`（主键 `dataset_key`）：目录同步状态机；
- `platform.user_setting` 增加 `benchmark_source`（default/user）与 `benchmark_set_at`；
- 回填：非默认 benchmark_id 视为用户显式设置（source=user）；
- seed 3 条历史别名（is_searchable=false、source=legacy、benchmark_eligible=false）；
- 授权沿用三角色模型：`stock_app` DML、`stock_backup` 只读；
- `schema_version` 升 0038；downgrade 删两表 + 两列并恢复 0037。

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-20
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "market"
PLATFORM_SCHEMA = "platform"
SCHEMA_VERSION = "0038_benchmark_instrument"
PREVIOUS_SCHEMA_VERSION = "0037_persona"
APP_VERSION = "0.1.0"


def _stamp_schema_version(version: str) -> None:
    op.execute(
        "INSERT INTO platform.schema_version (id, version, app_version, applied_at) "
        f"VALUES (1, '{version}', '{APP_VERSION}', now()) "
        "ON CONFLICT (id) DO UPDATE SET version = EXCLUDED.version, "
        "app_version = EXCLUDED.app_version, applied_at = EXCLUDED.applied_at"
    )


def _create_instrument() -> None:
    op.create_table(
        "instrument",
        sa.Column("instrument_id", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("code", sa.String(length=16), nullable=False),
        sa.Column("exchange", sa.String(length=8), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("return_basis", sa.String(length=16), nullable=False),
        sa.Column("price_precision", sa.SmallInteger(), nullable=False),
        sa.Column("bar_symbol", sa.String(length=16), nullable=False),
        sa.Column("vendor_api", sa.String(length=32), nullable=False),
        sa.Column("vendor_symbol", sa.String(length=32), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("is_searchable", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "benchmark_eligible", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("listed_on", sa.Date(), nullable=True),
        sa.Column("delisted_on", sa.Date(), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("miss_count", sa.SmallInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("first_miss_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tombstoned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("catalog_version", sa.String(length=24), nullable=False),
        sa.Column("pulled_at", sa.DateTime(timezone=True), nullable=False),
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
        sa.CheckConstraint("kind in ('index','etf','stock')", name="ck_instrument_kind"),
        sa.CheckConstraint(
            "return_basis in ('total_return','price','price_proxy')",
            name="ck_instrument_return_basis",
        ),
        sa.CheckConstraint("price_precision in (2,3)", name="ck_instrument_precision"),
        sa.CheckConstraint("source in ('akshare','legacy')", name="ck_instrument_source"),
        sa.PrimaryKeyConstraint("instrument_id"),
        schema=SCHEMA,
    )
    op.create_index("ix_instrument_kind_code", "instrument", ["kind", "code"], schema=SCHEMA)
    op.create_index("ix_instrument_code", "instrument", ["code"], schema=SCHEMA)
    op.create_index(
        "ix_instrument_search", "instrument", ["is_searchable", "kind", "name"], schema=SCHEMA
    )
    op.create_index(
        "ix_instrument_eligible", "instrument", ["is_active", "benchmark_eligible"], schema=SCHEMA
    )


def _create_sync_state() -> None:
    op.create_table(
        "instrument_sync_state",
        sa.Column("dataset_key", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("as_of", sa.Date(), nullable=True),
        sa.Column("entity_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "previous_entity_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("tombstone_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "missing_but_active_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("guard_status", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("guard_reason", sa.String(length=256), nullable=False, server_default=""),
        sa.Column("guard_override", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("guard_override_reason", sa.String(length=256), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("pulled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("error_detail", sa.String(length=512), nullable=True),
        sa.PrimaryKeyConstraint("dataset_key"),
        schema=SCHEMA,
    )


def _seed_legacy_aliases() -> None:
    seed = (
        (
            "hs300_tr",
            "index",
            "000300",
            "CSI",
            "沪深300（全收益代理）",
            "510300",
            "em_fund",
            "510300",
        ),
        (
            "zz500_tr",
            "index",
            "000905",
            "CSI",
            "中证500（全收益代理）",
            "510500",
            "em_fund",
            "510500",
        ),
        (
            "csi1000_tr",
            "index",
            "000852",
            "CSI",
            "中证1000（全收益代理）",
            "512100",
            "em_fund",
            "512100",
        ),
    )
    for alias, kind, code, exchange, name, bar_symbol, vendor_api, vendor_symbol in seed:
        op.execute(
            sa.text(
                f"INSERT INTO {SCHEMA}.instrument "
                "(instrument_id, kind, code, exchange, name, return_basis, price_precision, "
                "bar_symbol, vendor_api, vendor_symbol, is_active, is_searchable, "
                "benchmark_eligible, last_seen_at, miss_count, source, catalog_version, pulled_at) "
                "VALUES (:iid, :kind, :code, :ex, :name, 'price_proxy', 2, :bar, :vapi, :vsym, "
                "true, false, false, now(), 0, 'legacy', 'seed', now()) "
                "ON CONFLICT (instrument_id) DO NOTHING"
            ).bindparams(
                iid=alias,
                kind=kind,
                code=code,
                ex=exchange,
                name=name,
                bar=bar_symbol,
                vapi=vendor_api,
                vsym=vendor_symbol,
            )
        )


def _grant() -> None:
    for table in ("instrument", "instrument_sync_state"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {SCHEMA}.{table} TO stock_app")
        op.execute(f"GRANT SELECT ON {SCHEMA}.{table} TO stock_backup")


def upgrade() -> None:
    _create_instrument()
    _create_sync_state()
    _seed_legacy_aliases()
    op.add_column(
        "user_setting",
        sa.Column(
            "benchmark_source",
            sa.String(length=8),
            nullable=False,
            server_default="default",
        ),
        schema=PLATFORM_SCHEMA,
    )
    op.add_column(
        "user_setting",
        sa.Column("benchmark_set_at", sa.DateTime(timezone=True), nullable=True),
        schema=PLATFORM_SCHEMA,
    )
    op.execute(
        f"UPDATE {PLATFORM_SCHEMA}.user_setting SET benchmark_source='user', "
        "benchmark_set_at=updated_at WHERE benchmark_id <> 'hs300_tr'"
    )
    _grant()
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    op.drop_column("user_setting", "benchmark_set_at", schema=PLATFORM_SCHEMA)
    op.drop_column("user_setting", "benchmark_source", schema=PLATFORM_SCHEMA)
    op.drop_table("instrument_sync_state", schema=SCHEMA)
    op.drop_table("instrument", schema=SCHEMA)
    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
