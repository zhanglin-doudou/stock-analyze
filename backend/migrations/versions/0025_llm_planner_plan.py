"""P1 LLM Planner：chat_turn 增加 plan / planner 列。

`platform.chat_turn` 新增：
- `plan` JSONB（nullable）：本轮工具规划快照（ToolPlan 序列化），便于回放/排查。
- `planner` varchar(16)（nullable）：产出该 plan 的规划器（llm / rules / legacy）。

Revision ID: 0025
Revises: 0024
Create Date: 2026-11-29
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "platform"
SCHEMA_VERSION = "0025_llm_planner_plan"
PREVIOUS_SCHEMA_VERSION = "0024_user_llm_prefs"
APP_VERSION = "0.1.0"


def _stamp_schema_version(version: str) -> None:
    op.execute(
        "INSERT INTO platform.schema_version (id, version, app_version, applied_at) "
        f"VALUES (1, '{version}', '{APP_VERSION}', now()) "
        "ON CONFLICT (id) DO UPDATE SET version = EXCLUDED.version, "
        "app_version = EXCLUDED.app_version, applied_at = EXCLUDED.applied_at"
    )


def upgrade() -> None:
    op.add_column(
        "chat_turn",
        sa.Column("plan", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        schema=SCHEMA,
    )
    op.add_column(
        "chat_turn",
        sa.Column("planner", sa.String(length=16), nullable=True),
        schema=SCHEMA,
    )
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    op.drop_column("chat_turn", "planner", schema=SCHEMA)
    op.drop_column("chat_turn", "plan", schema=SCHEMA)
    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
