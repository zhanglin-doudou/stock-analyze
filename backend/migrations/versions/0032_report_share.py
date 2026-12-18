"""报告分享链接：`review.report_share`（2026-12-18）

设计 `docs/architecture/2026-12-18-report-share.md` §3。

- 一报告一活跃链接：部分唯一索引 `uq_report_share_active (report_id)
  WHERE revoked_at IS NULL`；撤销后索引释放，可再生成。
- 永久到撤销：`expires_at` 允许 NULL（列保留，便于未来引入有效期不改表）。
- **能力表（无 RLS）**：匿名读无 `app.user_id`，按 `platform.api_token` 先例
  不开 RLS；owner 侧操作由仓储显式 `user_id` 过滤（隔离测试豁免清单同步登记）。
- `token_plain` 明文保存以支持刷新回显完整 URL：DB 泄露等同链接泄露，需同等级
  保护（迁移不落任何真实 token）。

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PLATFORM_SCHEMA = "platform"
SCHEMA = "review"
SCHEMA_VERSION = "0032_report_share"
PREVIOUS_SCHEMA_VERSION = "0031_audit_append_only"
APP_VERSION = "0.1.0"


def _stamp_schema_version(version: str) -> None:
    op.execute(
        "INSERT INTO platform.schema_version (id, version, app_version, applied_at) "
        f"VALUES (1, '{version}', '{APP_VERSION}', now()) "
        "ON CONFLICT (id) DO UPDATE SET version = EXCLUDED.version, "
        "app_version = EXCLUDED.app_version, applied_at = EXCLUDED.applied_at"
    )


def upgrade() -> None:
    op.create_table(
        "report_share",
        sa.Column("share_id", sa.String(length=40), primary_key=True),
        sa.Column(
            "report_id",
            sa.String(length=40),
            sa.ForeignKey(f"{SCHEMA}.report.report_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(f"{PLATFORM_SCHEMA}.user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(length=64), nullable=False, unique=True),
        sa.Column("token_plain", sa.String(length=64), nullable=False),
        sa.Column("token_prefix", sa.String(length=16), nullable=False),
        sa.Column("content_snapshot", sa.Text(), nullable=False),
        sa.Column("type", sa.String(length=16), nullable=False),
        sa.Column("period", sa.String(length=32), nullable=False),
        sa.Column("data_as_of", sa.Date()),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column(
            "access_count",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("last_accessed_at", sa.DateTime(timezone=True)),
        schema=SCHEMA,
    )
    # 一报告一活跃链接（撤销后可再生成）。
    op.execute(
        f"CREATE UNIQUE INDEX uq_report_share_active ON {SCHEMA}.report_share (report_id) "
        "WHERE revoked_at IS NULL"
    )
    op.execute(
        f"CREATE INDEX ix_report_share_user_at ON {SCHEMA}.report_share (user_id, created_at DESC)"
    )
    # 能力表（无 RLS）：显式授权，匿名读只走 app 角色 + token_hash 精确查询。
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {SCHEMA}.report_share TO stock_app")
    op.execute(f"GRANT SELECT ON {SCHEMA}.report_share TO stock_backup")
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    op.drop_table("report_share", schema=SCHEMA)
    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
