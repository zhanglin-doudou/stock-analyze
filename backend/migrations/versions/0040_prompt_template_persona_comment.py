"""人物画像重构：通用提示词模板 + 快照 LLM 短评列（迁移 0040，2026-12-28）

设计 `docs/architecture/2026-12-28-persona-backend-design.md` §5.3。

A. `review.report_template` → `review.prompt_template`：
   - `type` → `template_key`、`skill_hash` → `content_hash`、删 `is_default`
   - 新增 `purpose VARCHAR(16) NOT NULL`（旧行回填 `'report'` 后去掉默认）
   - 主键 `(user_id, purpose, template_key)`；purpose/key 组合 CHECK
   - RLS policy / GRANT 随表重命名保留（OID 不变）
B. `review.persona_snapshot` 增加 `llm_comment_*` 列与 CHECK（旧行默认 `not_generated`）

downgrade：删除 persona_snapshot 新约束/列；删除 prompt_template 中
`purpose='persona'` 行后还原旧结构（允许丢 persona 覆盖/短评）。

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "review"
SCHEMA_VERSION = "0040_prompt_template_persona_comment"
PREVIOUS_SCHEMA_VERSION = "0039_kb_helpdocs"
APP_VERSION = "0.1.0"


def _stamp_schema_version(version: str) -> None:
    op.execute(
        "INSERT INTO platform.schema_version (id, version, app_version, applied_at) "
        f"VALUES (1, '{version}', '{APP_VERSION}', now()) "
        "ON CONFLICT (id) DO UPDATE SET version = EXCLUDED.version, "
        "app_version = EXCLUDED.app_version, applied_at = EXCLUDED.applied_at"
    )


def _upgrade_prompt_template() -> None:
    op.execute(f"ALTER TABLE {SCHEMA}.report_template RENAME TO prompt_template")
    op.execute(
        f"ALTER TABLE {SCHEMA}.prompt_template DROP CONSTRAINT IF EXISTS ck_report_template_type"
    )
    op.execute(
        f"ALTER TABLE {SCHEMA}.prompt_template DROP CONSTRAINT IF EXISTS report_template_pkey"
    )
    op.execute(f"ALTER TABLE {SCHEMA}.prompt_template RENAME COLUMN type TO template_key")
    op.execute(f"ALTER TABLE {SCHEMA}.prompt_template ALTER COLUMN template_key TYPE VARCHAR(32)")
    op.execute(f"ALTER TABLE {SCHEMA}.prompt_template RENAME COLUMN skill_hash TO content_hash")
    op.execute(f"ALTER TABLE {SCHEMA}.prompt_template DROP COLUMN is_default")
    op.execute(
        f"ALTER TABLE {SCHEMA}.prompt_template "
        "ADD COLUMN purpose VARCHAR(16) NOT NULL DEFAULT 'report'"
    )
    op.execute(f"ALTER TABLE {SCHEMA}.prompt_template ALTER COLUMN purpose DROP DEFAULT")
    op.execute(
        f"ALTER TABLE {SCHEMA}.prompt_template "
        "ADD CONSTRAINT ck_prompt_template_purpose CHECK (purpose IN ('report','persona'))"
    )
    op.execute(
        f"ALTER TABLE {SCHEMA}.prompt_template "
        "ADD CONSTRAINT ck_prompt_template_key CHECK ("
        "(purpose = 'report' AND template_key IN ('monthly','annual')) OR "
        "(purpose = 'persona' AND template_key = 'comment'))"
    )
    op.execute(
        f"ALTER TABLE {SCHEMA}.prompt_template "
        "ADD CONSTRAINT prompt_template_pkey PRIMARY KEY (user_id, purpose, template_key)"
    )


def _downgrade_prompt_template() -> None:
    op.execute(f"DELETE FROM {SCHEMA}.prompt_template WHERE purpose = 'persona'")
    op.execute(
        f"ALTER TABLE {SCHEMA}.prompt_template DROP CONSTRAINT IF EXISTS ck_prompt_template_key"
    )
    op.execute(
        f"ALTER TABLE {SCHEMA}.prompt_template DROP CONSTRAINT IF EXISTS ck_prompt_template_purpose"
    )
    op.execute(
        f"ALTER TABLE {SCHEMA}.prompt_template DROP CONSTRAINT IF EXISTS prompt_template_pkey"
    )
    op.execute(
        f"ALTER TABLE {SCHEMA}.prompt_template ADD COLUMN is_default BOOLEAN NOT NULL DEFAULT false"
    )
    op.execute(f"ALTER TABLE {SCHEMA}.prompt_template RENAME COLUMN content_hash TO skill_hash")
    op.execute(f"ALTER TABLE {SCHEMA}.prompt_template RENAME COLUMN template_key TO type")
    op.execute(f"ALTER TABLE {SCHEMA}.prompt_template ALTER COLUMN type TYPE VARCHAR(16)")
    op.execute(f"ALTER TABLE {SCHEMA}.prompt_template DROP COLUMN purpose")
    op.execute(
        f"ALTER TABLE {SCHEMA}.prompt_template "
        "ADD CONSTRAINT ck_report_template_type CHECK (type IN ('monthly','annual'))"
    )
    op.execute(
        f"ALTER TABLE {SCHEMA}.prompt_template "
        "ADD CONSTRAINT report_template_pkey PRIMARY KEY (user_id, type)"
    )
    op.execute(f"ALTER TABLE {SCHEMA}.prompt_template RENAME TO report_template")


def _upgrade_persona_snapshot() -> None:
    op.execute(
        f"ALTER TABLE {SCHEMA}.persona_snapshot "
        "ADD COLUMN llm_comment_status VARCHAR(16) NOT NULL DEFAULT 'not_generated', "
        "ADD COLUMN llm_comment_text TEXT, "
        "ADD COLUMN llm_comment_reason_code VARCHAR(64), "
        "ADD COLUMN llm_comment_prompt_hash VARCHAR(64), "
        "ADD COLUMN llm_comment_prompt_version VARCHAR(32), "
        "ADD COLUMN llm_comment_provider VARCHAR(64), "
        "ADD COLUMN llm_comment_model VARCHAR(128), "
        "ADD COLUMN llm_comment_generated_at TIMESTAMPTZ"
    )
    op.execute(
        f"ALTER TABLE {SCHEMA}.persona_snapshot "
        "ADD CONSTRAINT ck_persona_llm_comment_status "
        "CHECK (llm_comment_status IN ('ok','disabled','not_generated','unavailable'))"
    )
    op.execute(
        f"ALTER TABLE {SCHEMA}.persona_snapshot "
        "ADD CONSTRAINT ck_persona_llm_comment_text "
        "CHECK ((llm_comment_status = 'ok' AND llm_comment_text IS NOT NULL "
        "AND char_length(llm_comment_text) BETWEEN 1 AND 300) "
        "OR (llm_comment_status <> 'ok' AND llm_comment_text IS NULL))"
    )
    op.execute(
        f"ALTER TABLE {SCHEMA}.persona_snapshot "
        "ADD CONSTRAINT ck_persona_llm_comment_reason "
        "CHECK ((llm_comment_status = 'unavailable' AND llm_comment_reason_code IS NOT NULL) "
        "OR (llm_comment_status <> 'unavailable' AND llm_comment_reason_code IS NULL))"
    )
    op.execute(
        f"ALTER TABLE {SCHEMA}.persona_snapshot "
        "ADD CONSTRAINT ck_persona_llm_comment_generated "
        "CHECK ((llm_comment_status = 'ok') = (llm_comment_generated_at IS NOT NULL))"
    )


def _downgrade_persona_snapshot() -> None:
    for name in (
        "ck_persona_llm_comment_generated",
        "ck_persona_llm_comment_reason",
        "ck_persona_llm_comment_text",
        "ck_persona_llm_comment_status",
    ):
        op.execute(f"ALTER TABLE {SCHEMA}.persona_snapshot DROP CONSTRAINT IF EXISTS {name}")
    for column in (
        "llm_comment_generated_at",
        "llm_comment_model",
        "llm_comment_provider",
        "llm_comment_prompt_version",
        "llm_comment_prompt_hash",
        "llm_comment_reason_code",
        "llm_comment_text",
        "llm_comment_status",
    ):
        op.execute(f"ALTER TABLE {SCHEMA}.persona_snapshot DROP COLUMN IF EXISTS {column}")


def upgrade() -> None:
    # 本次 SCHEMA_VERSION 超过旧 VARCHAR(32) 上限，先放宽到 64。
    op.execute("ALTER TABLE platform.schema_version ALTER COLUMN version TYPE VARCHAR(64)")
    _upgrade_prompt_template()
    _upgrade_persona_snapshot()
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    _downgrade_persona_snapshot()
    _downgrade_prompt_template()
    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
    op.execute("ALTER TABLE platform.schema_version ALTER COLUMN version TYPE VARCHAR(32)")
