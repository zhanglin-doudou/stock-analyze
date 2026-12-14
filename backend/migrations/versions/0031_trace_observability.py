"""执行留痕可观测性：工具/LLM 调用补重试、错误信息与 token 估算（2026-12-14）

在既有 `platform.chat_tool_call` / `platform.chat_llm_call` 上扩展，不新增第二套
trace 表：

- `chat_tool_call`：`retry_count`（重试次数）、`error_message`（可读错误）、
  `result_tokens`（工具结果 token 估算）。
- `chat_llm_call`：`retry_count`、`error_message`、
  `prompt_tokens_estimated` / `completion_tokens_estimated`（输入/输出 token 估算，
  与供应商实际 usage 的 `prompt_tokens` / `completion_tokens` 并存）。

token 估算为整数近似口径，仅用于可观测性，不参与计费或校验。

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-14
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "platform"
SCHEMA_VERSION = "0031_trace_observability"
PREVIOUS_SCHEMA_VERSION = "0030_report_auto_prefs"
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
        "chat_tool_call",
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        schema=SCHEMA,
    )
    op.add_column(
        "chat_tool_call",
        sa.Column("error_message", sa.Text()),
        schema=SCHEMA,
    )
    op.add_column(
        "chat_tool_call",
        sa.Column("result_tokens", sa.Integer(), nullable=False, server_default="0"),
        schema=SCHEMA,
    )
    op.add_column(
        "chat_llm_call",
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        schema=SCHEMA,
    )
    op.add_column(
        "chat_llm_call",
        sa.Column("error_message", sa.Text()),
        schema=SCHEMA,
    )
    op.add_column(
        "chat_llm_call",
        sa.Column("prompt_tokens_estimated", sa.Integer(), nullable=False, server_default="0"),
        schema=SCHEMA,
    )
    op.add_column(
        "chat_llm_call",
        sa.Column("completion_tokens_estimated", sa.Integer(), nullable=False, server_default="0"),
        schema=SCHEMA,
    )
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    op.drop_column("chat_llm_call", "completion_tokens_estimated", schema=SCHEMA)
    op.drop_column("chat_llm_call", "prompt_tokens_estimated", schema=SCHEMA)
    op.drop_column("chat_llm_call", "error_message", schema=SCHEMA)
    op.drop_column("chat_llm_call", "retry_count", schema=SCHEMA)
    op.drop_column("chat_tool_call", "result_tokens", schema=SCHEMA)
    op.drop_column("chat_tool_call", "error_message", schema=SCHEMA)
    op.drop_column("chat_tool_call", "retry_count", schema=SCHEMA)
    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
