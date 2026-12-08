"""下线导入 legacy 兼容：过期旧预览、归一映射来源（2026-12-08）

设计 `docs/architecture/2026-11-13-import-mapping-refactor.md` D-19：
legacy 单步流程随本版下线，提交只接受 `stage=ready` 的映射/类型快照。

- 仍在有效期内的 `stage='legacy'` 预览统一置为已过期：旧客户端再次提交会明确
  收到 `IMPORT_PREVIEW_EXPIRED`，而不是无法完成的阶段冲突；
- 历史批次 `mapping_source='legacy'` 归一为 `manual`，并把列默认值改为 `manual`。

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "ledger"
SCHEMA_VERSION = "0028_retire_import_legacy"
PREVIOUS_SCHEMA_VERSION = "0027_chat_pause_resume"
APP_VERSION = "0.1.0"


def _stamp_schema_version(version: str) -> None:
    op.execute(
        "INSERT INTO platform.schema_version (id, version, app_version, applied_at) "
        f"VALUES (1, '{version}', '{APP_VERSION}', now()) "
        "ON CONFLICT (id) DO UPDATE SET version = EXCLUDED.version, "
        "app_version = EXCLUDED.app_version, applied_at = EXCLUDED.applied_at"
    )


def upgrade() -> None:
    op.execute(
        f"UPDATE {SCHEMA}.import_preview SET expires_at = now() "
        "WHERE stage = 'legacy' AND consumed_at IS NULL"
    )
    op.execute(
        f"UPDATE {SCHEMA}.import_batch SET mapping_source = 'manual' "
        "WHERE mapping_source = 'legacy'"
    )
    op.execute(
        f"ALTER TABLE {SCHEMA}.import_batch ALTER COLUMN mapping_source SET DEFAULT 'manual'"
    )
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    op.execute(
        f"ALTER TABLE {SCHEMA}.import_batch ALTER COLUMN mapping_source SET DEFAULT 'legacy'"
    )
    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
