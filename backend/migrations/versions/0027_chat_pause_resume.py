"""星星助手暂停/恢复：chat_turn 增加 pending_prompt。

`platform.chat_turn` 新增：
- `pending_prompt` JSONB（nullable）：澄清挂起时的提示（问题/可选项/轮次），
  供重开对话时自动弹出澄清输入框。状态列沿用 text（paused / awaiting_input）。

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "platform"
SCHEMA_VERSION = "0027_chat_pause_resume"
PREVIOUS_SCHEMA_VERSION = "0026_user_last_login"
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
        sa.Column("pending_prompt", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        schema=SCHEMA,
    )
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    op.drop_column("chat_turn", "pending_prompt", schema=SCHEMA)
    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
