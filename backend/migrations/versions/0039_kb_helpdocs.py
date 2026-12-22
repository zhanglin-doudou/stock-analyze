"""帮助中心文档索引：pgvector 扩展 + `platform.kb_*` 三表（迁移 0039，2026-12-22）

设计 `docs/architecture/2026-12-22-help-center-doc-rag-design.md` §5.1。

- `CREATE EXTENSION IF NOT EXISTS vector`：缺扩展时**立即失败并提示 pgvector**，
  不静默跳过建表（AC-11）；`downgrade()` 只删表，不回滚扩展（避免误删他人依赖）。
- 新建 `platform.kb_document` / `kb_chunk` / `kb_ingest_run`：公共帮助文档，
  **无 `user_id`、无 RLS**（与 `market.*` 公共缓存同类）。
- `kb_chunk.embedding vector(1024)` + HNSW 余弦索引（m=16, ef_construction=64）。
- `schema_version` 升 0039；downgrade 删三表并恢复 0038。

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "platform"
SCHEMA_VERSION = "0039_kb_helpdocs"
PREVIOUS_SCHEMA_VERSION = "0038_benchmark_instrument"
APP_VERSION = "0.1.0"

VECTOR_DIM = 1024


def _stamp_schema_version(version: str) -> None:
    op.execute(
        "INSERT INTO platform.schema_version (id, version, app_version, applied_at) "
        f"VALUES (1, '{version}', '{APP_VERSION}', now()) "
        "ON CONFLICT (id) DO UPDATE SET version = EXCLUDED.version, "
        "app_version = EXCLUDED.app_version, applied_at = EXCLUDED.applied_at"
    )


def _ensure_vector_extension() -> None:
    """检查并创建 `vector` 扩展；不可用/无权限时给出可操作的失败提示（AC-11）。"""
    bind = op.get_bind()
    installed = bind.execute(sa.text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")).first()
    if installed is not None:
        return
    available = bind.execute(
        sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")
    ).first()
    if available is None:
        raise RuntimeError(
            "迁移 0039 需要 pgvector：当前数据库未提供 vector 扩展。"
            "请使用 pgvector/pgvector:pg16 镜像（dev/prod），或由 DBA 执行 "
            "CREATE EXTENSION vector 后重跑迁移。"
        )
    try:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    except Exception as exc:
        raise RuntimeError(
            "迁移 0039 无法创建 pgvector 扩展（通常是 stock_owner 无 superuser 权限）。"
            "请由 DBA 以超级用户执行 CREATE EXTENSION vector 后重跑迁移；"
            "dev 环境用 pgvector/pgvector:pg16 镜像即可（init 脚本已预装）。"
        ) from exc


def _create_document() -> None:
    op.create_table(
        "kb_document",
        sa.Column("id", PGUUID(as_uuid=True), primary_key=True),
        sa.Column("doc_path", sa.Text(), nullable=False, unique=True),
        sa.Column("doc_title", sa.Text(), nullable=False),
        sa.Column("checksum", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("chunk_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="indexed"),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        schema=SCHEMA,
    )


def _create_chunk() -> None:
    op.create_table(
        "kb_chunk",
        sa.Column("id", PGUUID(as_uuid=True), primary_key=True),
        sa.Column(
            "document_id",
            PGUUID(as_uuid=True),
            sa.ForeignKey(f"{SCHEMA}.kb_document.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("heading_path", sa.Text(), nullable=False, server_default=""),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.Text(), nullable=False),
        sa.Column("char_len", sa.Integer(), nullable=False),
        sa.Column("embedding", Vector(VECTOR_DIM), nullable=True),
        sa.Column("embedding_model", sa.String(length=64), nullable=True),
        sa.Column("embedded_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("document_id", "chunk_index", name="uq_kb_chunk_doc_chunk"),
        schema=SCHEMA,
    )
    op.create_index("kb_chunk_doc_idx", "kb_chunk", ["document_id"], schema=SCHEMA)
    op.execute(
        f"CREATE INDEX kb_chunk_embedding_idx ON {SCHEMA}.kb_chunk "
        "USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)"
    )


def _create_ingest_run() -> None:
    op.create_table(
        "kb_ingest_run",
        sa.Column("id", PGUUID(as_uuid=True), primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("files_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("files_new", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("files_updated", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("files_deleted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("files_skipped", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("files_failed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("chunks_written", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("embed_calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
        schema=SCHEMA,
    )


def _grant() -> None:
    for table in ("kb_document", "kb_chunk", "kb_ingest_run"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {SCHEMA}.{table} TO stock_app")
        op.execute(f"GRANT SELECT ON {SCHEMA}.{table} TO stock_backup")


def upgrade() -> None:
    _ensure_vector_extension()
    _create_document()
    _create_chunk()
    _create_ingest_run()
    _grant()
    _stamp_schema_version(SCHEMA_VERSION)


def downgrade() -> None:
    op.drop_table("kb_ingest_run", schema=SCHEMA)
    op.drop_table("kb_chunk", schema=SCHEMA)
    op.drop_table("kb_document", schema=SCHEMA)
    # 不回滚 CREATE EXTENSION vector：可能有其它对象依赖，保留由 DBA 决定。
    _stamp_schema_version(PREVIOUS_SCHEMA_VERSION)
