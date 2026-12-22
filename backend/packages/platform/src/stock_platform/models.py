"""platform schema 的 ORM 模型（Architecture §9.2）。

枚举一律用 text 列 + 应用层校验：新增枚举值不需要迁移（§2.4 兼容规则）。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, CITEXT, JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from stock_platform.db import Base

SCHEMA = "platform"


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class User(Base, TimestampMixin):
    __tablename__ = "user"
    __table_args__ = (
        CheckConstraint("role in ('user','admin')", name="ck_user_role"),
        CheckConstraint("status in ('active','disabled','deleted')", name="ck_user_status"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    email: Mapped[str] = mapped_column(CITEXT, unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(40))
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="user")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EmailVerificationCode(Base, TimestampMixin):
    """注册/找回验证码（认证前置表，无 user_id，不启用 RLS）。"""

    __tablename__ = "email_verification_code"
    __table_args__ = (
        CheckConstraint(
            "attempts >= 0 AND attempts <= max_attempts",
            name="ck_email_code_attempts",
        ),
        CheckConstraint("expires_at > sent_at", name="ck_email_code_expiry"),
        CheckConstraint(
            "status = 'active' OR code_hash = ''",
            name="ck_email_code_terminal_hash",
        ),
        Index("ix_email_code_expires", "expires_at"),
        Index("ix_email_code_status_expires", "status", "expires_at"),
        {"schema": SCHEMA},
    )

    email: Mapped[str] = mapped_column(CITEXT, primary_key=True)
    purpose: Mapped[str] = mapped_column(String(24), primary_key=True, default="register")
    code_hash: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=10)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    send_ip_hash: Mapped[str | None] = mapped_column(String(64))
    request_id: Mapped[str | None] = mapped_column(String(64))


class EmailCodeSendThrottle(Base, TimestampMixin):
    """验证码发送冷却/配额（认证前置表，无 user_id，不启用 RLS）。"""

    __tablename__ = "email_code_send_throttle"
    __table_args__ = (
        CheckConstraint("hour_count >= 0 AND day_count >= 0", name="ck_email_throttle_counts"),
        Index("ix_email_throttle_last_sent", "last_sent_at"),
        {"schema": SCHEMA},
    )

    scope: Mapped[str] = mapped_column(String(16), primary_key=True)
    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hour_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hour_count: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    day_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    day_count: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)


class RefreshToken(Base):
    __tablename__ = "refresh_token"
    __table_args__ = (
        Index("ix_refresh_token_family", "family_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(f"{SCHEMA}.user.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    family_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    device_name: Mapped[str | None] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    replaced_by: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None


class ApiToken(Base):
    __tablename__ = "api_token"
    __table_args__ = (
        Index("ix_api_token_user", "user_id"),
        CheckConstraint("token_prefix like 'pat_%'", name="ck_api_token_prefix"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # 公开 ID：tok_01J9Z6…
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(f"{SCHEMA}.user.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    token_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    scopes: Mapped[list[str]] = mapped_column(ARRAY(String(16)), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Job(Base):
    __tablename__ = "job"
    __table_args__ = (
        CheckConstraint(
            "status in ('pending','running','succeeded','failed','cancelled')", name="ck_job_status"
        ),
        Index("ix_job_status_available", "status", "available_at"),
        Index("ix_job_user_created", "user_id", "created_at"),
        Index(
            "uq_job_single_flight",
            "kind",
            "scope_key",
            unique=True,
            postgresql_where=text("status in ('pending','running')"),
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(f"{SCHEMA}.user.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    scope_key: Mapped[str] = mapped_column(String(200), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(200), nullable=False)
    canonical_params: Mapped[str] = mapped_column(Text, nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    stage: Mapped[str] = mapped_column(String(24), nullable=False, default="queued")
    message: Mapped[str | None] = mapped_column(Text)
    result_ref: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error_code: Mapped[str | None] = mapped_column(String(48))
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JobEvent(Base):
    """SSE 事件落库（§5.3：重放窗口内不重发、Last-Event-ID 续传）。"""

    __tablename__ = "job_event"
    __table_args__ = (
        UniqueConstraint("job_id", "seq", name="uq_job_event_seq"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(
        String(40), ForeignKey(f"{SCHEMA}.job.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class IdempotencyKey(Base):
    __tablename__ = "idempotency_key"
    __table_args__ = (
        UniqueConstraint("user_id", "endpoint", "key", name="uq_idempotency_user_endpoint_key"),
        Index("ix_idempotency_expires", "expires_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    endpoint: Mapped[str] = mapped_column(String(120), nullable=False)
    key: Mapped[str] = mapped_column(String(200), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_ref: Mapped[str | None] = mapped_column(Text)
    response_body: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status_code: Mapped[int | None] = mapped_column(Integer)
    job_id: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OutboxEvent(Base):
    __tablename__ = "outbox_event"
    __table_args__ = (
        Index("ix_outbox_unpublished", "published_at", "occurred_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    aggregate: Mapped[str] = mapped_column(String(64), nullable=False)
    aggregate_id: Mapped[str | None] = mapped_column(String(64))
    user_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_actor_at", "actor_id", "at"),
        Index("ix_audit_action", "action"),
        # 0031：审计读取/聚合/purge；与迁移逐字一致，供 alembic check 识别。
        Index("ix_audit_actor_at_id", "actor_id", text("at DESC"), text("id DESC")),
        Index("ix_audit_action_at_id", "action", text("at DESC"), text("id DESC")),
        Index("ix_audit_at_id", text("at DESC"), text("id DESC")),
        Index(
            "ix_audit_purgeable",
            "at",
            "id",
            postgresql_where=text("action <> 'account.delete'"),
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True))
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(32))
    target_id: Mapped[str | None] = mapped_column(String(64))
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    request_id: Mapped[str | None] = mapped_column(String(64))
    ip_hash: Mapped[str | None] = mapped_column(String(64))
    source: Mapped[str | None] = mapped_column(String(16))
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class UserSetting(Base):
    __tablename__ = "user_setting"
    __table_args__ = ({"schema": SCHEMA},)

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(f"{SCHEMA}.user.id", ondelete="CASCADE"), primary_key=True
    )
    benchmark_id: Mapped[str] = mapped_column(String(32), nullable=False, default="hs300_tr")
    # 2026-12-20 基准：来源（default/user）与最近设置时间（迁移 0038）。
    benchmark_source: Mapped[str] = mapped_column(
        String(8), nullable=False, default="default", server_default="default"
    )
    benchmark_set_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    privacy_flags: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    display_prefs: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    # 2026-11-11 用户偏好：4 个 bps 阈值 + 窗口（typed，DB CHECK 兜底，迁移 0014）。
    bill_near_equal_tolerance_bps: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100, server_default=text("100")
    )
    bill_chase_margin_bps: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100, server_default=text("100")
    )
    bill_stop_loss_margin_bps: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100, server_default=text("100")
    )
    bill_short_term_margin_bps: Mapped[int] = mapped_column(
        Integer, nullable=False, default=500, server_default=text("500")
    )
    bill_window_trading_days: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=5, server_default=text("5")
    )
    market_session_prefs: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    concept_filter_prefs: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    # 2026-11-22 助手模型偏好：{"provider": ..., "model": ...}；空 = 跟随部署默认（迁移 0024）。
    llm_prefs: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    # 2026-12-13 自动报告开关：{"monthly_enabled": bool, "annual_enabled": bool}（迁移 0030）。
    report_auto_prefs: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ConfigRelease(Base):
    __tablename__ = "config_release"
    __table_args__ = (
        UniqueConstraint("key", "version", name="uq_config_key_version"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    applied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class RateLimitBucket(Base):
    __tablename__ = "rate_limit_bucket"
    __table_args__ = ({"schema": SCHEMA},)

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class LoginAttempt(Base):
    __tablename__ = "login_attempt"
    __table_args__ = (
        Index("ix_login_attempt_email_at", "email", "at"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(CITEXT, nullable=False)
    ip_hash: Mapped[str | None] = mapped_column(String(64))
    success: Mapped[bool] = mapped_column(Boolean, nullable=False)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class BackupRun(Base):
    __tablename__ = "backup_run"
    __table_args__ = ({"schema": SCHEMA},)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    location: Mapped[str | None] = mapped_column(Text)
    checksum: Mapped[str | None] = mapped_column(String(128))
    verified: Mapped[bool | None] = mapped_column(Boolean)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class SchemaVersion(Base):
    __tablename__ = "schema_version"
    __table_args__ = ({"schema": SCHEMA},)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    applied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    app_version: Mapped[str] = mapped_column(String(32), nullable=False)


class ChatConversation(Base, TimestampMixin):
    """每用户每个 kind 唯一的一条会话：`chat`（问答）/ `report`（报告正文与 trace）。"""

    __tablename__ = "chat_conversation"
    __table_args__ = (
        UniqueConstraint("user_id", "kind", name="uq_chat_conversation_user_kind"),
        CheckConstraint("kind in ('chat','report')", name="ck_chat_conversation_kind"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(f"{SCHEMA}.user.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False, default="chat")
    title: Mapped[str] = mapped_column(String(80), nullable=False, default="我的复盘")
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    summary_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    summary_message_id: Mapped[str | None] = mapped_column(String(40))
    summary_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    focus: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    window_turns: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=10)
    turn_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ChatMessage(Base):
    """对话消息（单会话；软删由 deleted_at 控制）。"""

    __tablename__ = "chat_message"
    __table_args__ = (
        CheckConstraint("role in ('user','assistant')", name="ck_chat_message_role"),
        Index("ix_chat_message_conversation_at", "conversation_id", "created_at"),
        Index("ix_chat_message_turn", "turn_id"),
        Index("ix_chat_message_user_at", "user_id", "created_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        String(40),
        ForeignKey(f"{SCHEMA}.chat_conversation.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(f"{SCHEMA}.user.id", ondelete="CASCADE"), nullable=False
    )
    turn_id: Mapped[str | None] = mapped_column(String(40))
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    content_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ok")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ChatTurn(Base):
    """一轮问答的审计主记录。"""

    __tablename__ = "chat_turn"
    __table_args__ = (
        Index("ix_chat_turn_conversation_at", "conversation_id", "created_at"),
        Index("ix_chat_turn_user_at", "user_id", "created_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        String(40),
        ForeignKey(f"{SCHEMA}.chat_conversation.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(f"{SCHEMA}.user.id", ondelete="CASCADE"), nullable=False
    )
    user_message_id: Mapped[str | None] = mapped_column(String(40))
    assistant_message_id: Mapped[str | None] = mapped_column(String(40))
    question: Mapped[str] = mapped_column(Text, nullable=False)
    resolved_query: Mapped[str | None] = mapped_column(Text)
    understanding: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    context_manifest: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # 2026-11-29 P1 LLM Planner：规划结果与所用 Planner（rules/llm），用于回放与观测。
    plan: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    planner: Mapped[str | None] = mapped_column(String(16))
    # 2026-12-07 暂停/恢复：澄清挂起时的提示（重开对话自动弹出澄清输入框）。
    pending_prompt: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="ok")
    degrade_reason: Mapped[str | None] = mapped_column(String(40))
    llm_used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    fallback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ChatTurnEvent(Base):
    """助手单轮执行过程事件（append-only；180 天 TTL）。"""

    __tablename__ = "chat_turn_event"
    __table_args__ = (
        UniqueConstraint("turn_id", "seq", name="uq_chat_turn_event_turn_seq"),
        Index("ix_chat_turn_event_user_at", "user_id", "created_at"),
        Index("ix_chat_turn_event_created_at", "created_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    turn_id: Mapped[str] = mapped_column(
        String(40),
        ForeignKey(f"{SCHEMA}.chat_turn.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(f"{SCHEMA}.user.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    phase: Mapped[str] = mapped_column(String(16), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ChatToolCall(Base):
    """工具调用原始参数/结果，用于回放。"""

    __tablename__ = "chat_tool_call"
    __table_args__ = (
        Index("ix_chat_tool_call_turn_seq", "turn_id", "seq"),
        Index("ix_chat_tool_call_user_at", "user_id", "created_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    turn_id: Mapped[str] = mapped_column(
        String(40), ForeignKey(f"{SCHEMA}.chat_turn.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(f"{SCHEMA}.user.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    tool_name: Mapped[str] = mapped_column(String(40), nullable=False)
    args: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(40))
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    result_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ChatLlmCall(Base):
    """LLM 调用原始请求/响应，用于回放；不存 API key。"""

    __tablename__ = "chat_llm_call"
    __table_args__ = (
        Index("ix_chat_llm_call_turn_seq", "turn_id", "seq"),
        Index("ix_chat_llm_call_user_at", "user_id", "created_at"),
        Index("ix_chat_llm_call_purpose_at", "purpose", "created_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    turn_id: Mapped[str] = mapped_column(
        String(40), ForeignKey(f"{SCHEMA}.chat_turn.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(f"{SCHEMA}.user.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    purpose: Mapped[str] = mapped_column(String(24), nullable=False)
    provider: Mapped[str] = mapped_column(String(24), nullable=False)
    model: Mapped[str] = mapped_column(String(80), nullable=False)
    prompt_version: Mapped[str | None] = mapped_column(String(40))
    request: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    response: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    total_tokens: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class KbDocument(Base):
    """帮助文档索引状态（`platform.kb_document`；公共静态内容，无 `user_id`、无 RLS）。

    设计 `docs/architecture/2026-12-22-help-center-doc-rag-design.md` §5.1。
    `checksum` 是规范化全文 sha256，用于「文档是否变化」的增量判定。
    """

    __tablename__ = "kb_document"
    __table_args__ = ({"schema": SCHEMA},)

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    doc_path: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    doc_title: Mapped[str] = mapped_column(Text, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'indexed'")
    )
    error_code: Mapped[str | None] = mapped_column(Text)
    last_error: Mapped[str | None] = mapped_column(Text)
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class KbChunk(Base):
    """帮助文档切片与向量（`platform.kb_chunk`）。

    `embedding` 是模型输出的稠密向量（1024 维），不是金额/比率，不做标度整数；
    打分在响应边界统一转 `*_bp` 整数（设计 §3.4）。
    """

    __tablename__ = "kb_chunk"
    __table_args__ = (
        UniqueConstraint("document_id", "chunk_index", name="uq_kb_chunk_doc_chunk"),
        Index("kb_chunk_doc_idx", "document_id"),
        Index(
            "kb_chunk_embedding_idx",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
            postgresql_with={"m": 16, "ef_construction": 64},
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(f"{SCHEMA}.kb_document.id", ondelete="CASCADE"),
        nullable=False,
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    heading_path: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    char_len: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(1024))
    embedding_model: Mapped[str | None] = mapped_column(String(64))
    embedded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class KbIngestRun(Base):
    """一次离线索引执行统计（`platform.kb_ingest_run`）。"""

    __tablename__ = "kb_ingest_run"
    __table_args__ = ({"schema": SCHEMA},)

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    files_total: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    files_new: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    files_updated: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    files_deleted: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    files_skipped: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    files_failed: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    chunks_written: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    embed_calls: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    error: Mapped[str | None] = mapped_column(Text)


__all__ = [
    "ApiToken",
    "AuditLog",
    "BackupRun",
    "ChatConversation",
    "ChatLlmCall",
    "ChatMessage",
    "ChatToolCall",
    "ChatTurn",
    "ChatTurnEvent",
    "ConfigRelease",
    "IdempotencyKey",
    "Job",
    "JobEvent",
    "KbChunk",
    "KbDocument",
    "KbIngestRun",
    "LoginAttempt",
    "OutboxEvent",
    "RateLimitBucket",
    "RefreshToken",
    "SchemaVersion",
    "TimestampMixin",
    "User",
    "UserSetting",
]
