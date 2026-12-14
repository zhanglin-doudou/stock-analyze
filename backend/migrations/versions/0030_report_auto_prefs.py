"""用户自动报告偏好（2026-12-13 报告设计 §5，Task 11）

`platform.user_setting` 新增 `report_auto_prefs` JSONB：
`{"monthly_enabled": bool, "annual_enabled": bool}`，缺键/空对象 = 关闭。
与 0024 `llm_prefs` 同模式：JSONB + server_default '{}'，读写侧宽容回落默认。

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "platform"
SCHEMA_VERSION = "0030_report_auto_prefs"
PREVIOUS_SCHEMA_VERSION = "0029_report"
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
        "user_setting",
        sa.Column(
            "report_auto_prefs",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        schema=SCHEMA,
    )
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    op.drop_column("user_setting", "report_auto_prefs", schema=SCHEMA)
    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
