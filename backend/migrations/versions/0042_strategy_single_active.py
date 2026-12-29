"""认知策略单激活约束（迁移 0042，2026-12-29）

同一用户任意时刻只允许一个 `active` 策略文档，避免人物画像 `rule_consistency`
在多个激活策略之间漂移。

- 历史数据清理：同一用户存在多个 `active` 时，保留 `updated_at` 最新的一条
  （并列按 `version`、`id` 倒序），其余降级为 `draft`；不改动版本/规则/评估行。
- DB 部分唯一索引 `uq_strategy_document_one_active (user_id) WHERE status = 'active'`
  兜住并发激活。
- `schema_version` 升 0042；downgrade 只删索引并恢复 0041。

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-29
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "review"
SCHEMA_VERSION = "0042_strategy_single_active"
PREVIOUS_SCHEMA_VERSION = "0041_persona_share"
APP_VERSION = "0.1.0"
ONE_ACTIVE_PREDICATE = "status = 'active'"


def _stamp_schema_version(version: str) -> None:
    op.execute(
        "INSERT INTO platform.schema_version (id, version, app_version, applied_at) "
        f"VALUES (1, '{version}', '{APP_VERSION}', now()) "
        "ON CONFLICT (id) DO UPDATE SET version = EXCLUDED.version, "
        "app_version = EXCLUDED.app_version, applied_at = EXCLUDED.applied_at"
    )


def upgrade() -> None:
    # 先清理历史多激活数据，再建部分唯一索引；排序口径固定可复现。
    op.execute(
        f"""
        WITH ranked AS (
            SELECT id,
                   row_number() OVER (
                       PARTITION BY user_id
                       ORDER BY updated_at DESC, version DESC, id DESC
                   ) AS rn
            FROM {SCHEMA}.strategy_document
            WHERE status = 'active'
        )
        UPDATE {SCHEMA}.strategy_document AS d
        SET status = 'draft'
        FROM ranked AS r
        WHERE d.id = r.id AND r.rn > 1
        """
    )
    op.create_index(
        "uq_strategy_document_one_active",
        "strategy_document",
        ["user_id"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text(ONE_ACTIVE_PREDICATE),
    )
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    op.drop_index(
        "uq_strategy_document_one_active",
        table_name="strategy_document",
        schema=SCHEMA,
    )
    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
