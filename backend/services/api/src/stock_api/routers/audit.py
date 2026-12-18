"""审计读取（API-065 本人 / API-066 admin 聚合）。

- 本人视图只读 `actor_id=当前用户`，读取不留痕。
- admin 视图只返回聚合计数，不返回任何可定位单条事件的字段；读取本身写
  `audit.admin_read`，与读取同事务（fail-closed）。
- 非 admin 访问 admin 视图统一 404（不泄露端点存在性）。
- 时间响应 UTC；日/时桶按 Asia/Shanghai 切分（设计 §3.5）。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from stock_contracts.audit_actions import require_registered_action
from stock_contracts.enums import Role
from stock_contracts.errors import ApiError, ErrorCode
from stock_platform import audit
from stock_platform.cursor import decode_cursor, encode_cursor
from stock_platform.obs import current_request_id
from stock_platform.repositories.audit import AuditLogRepository
from stock_platform.repositories.users import UserRepository
from stock_platform.tenant import TenantContext

from stock_api.deps import get_state, get_tenant
from stock_api.routing import StrictQueryRoute
from stock_api.schemas import (
    AdminAuditBucketOut,
    AdminAuditPage,
    AdminAuditSummaryOut,
    AdminAuditTopActionOut,
    AuditActorOut,
    AuditEventOut,
    AuditLogPage,
    AuditTargetOut,
)

router = APIRouter(tags=["audit"], route_class=StrictQueryRoute)

_CURSOR_TTL_SECONDS = 24 * 3600


def _aware(value: datetime | None, field: str) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail=f"{field} 必须带时区")
    return value.astimezone(UTC)


def _fingerprint(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _decode_bound_cursor(
    cursor: str, *, user_id: uuid.UUID, fingerprint: str, now: datetime
) -> dict[str, str]:
    payload = decode_cursor(cursor)
    if payload.get("u") != str(user_id) or payload.get("f") != fingerprint:
        raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标与当前查询不匹配")
    try:
        expires = int(payload["e"])
    except (KeyError, ValueError) as exc:
        raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标缺少有效期") from exc
    if expires < int(now.timestamp()):
        raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标已过期")
    return payload


def _decode_dt(payload: dict[str, str], key: str) -> datetime:
    try:
        value = datetime.fromisoformat(payload[key])
    except (KeyError, ValueError) as exc:
        raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标时间格式错误") from exc
    if value.tzinfo is None:
        raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标时间缺少时区")
    return value.astimezone(UTC)


def _event_out(row: Any) -> AuditEventOut:
    target = None
    if row["target_type"] or row["target_id"]:
        target = AuditTargetOut(type=row["target_type"], id=row["target_id"])
    return AuditEventOut(
        event_id=int(row["id"]),
        actor=AuditActorOut(id=row["actor_id"]),
        action=row["action"],
        target=target,
        at=row["at"],
        request_id=row["request_id"],
        ip_hash=row["ip_hash"],
        source=row["source"],
        metadata=audit.redact(dict(row["meta"] or {})),
    )


@router.get("/audit-logs", response_model=AuditLogPage, operation_id="listAuditLogs")
async def list_audit_logs(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    action: Annotated[str | None, Query(max_length=64)] = None,
    target_type: Annotated[str | None, Query(max_length=32)] = None,
    date_from: Annotated[datetime | None, Query(alias="from")] = None,
    date_to: Annotated[datetime | None, Query(alias="to")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> AuditLogPage:
    state = get_state(request)
    user_id = ctx.require_user()
    if action is not None:
        require_registered_action(action)
    since = _aware(date_from, "from")
    until = _aware(date_to, "to")
    if since is not None and until is not None and since >= until:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail="from 必须早于 to")

    now = state.clock.now()
    fingerprint = _fingerprint(
        {
            "action": action,
            "target_type": target_type,
            "from": since.isoformat() if since else None,
            "to": until.isoformat() if until else None,
        }
    )
    cursor_at: datetime | None = None
    cursor_id: int | None = None
    if cursor is not None:
        payload = _decode_bound_cursor(
            cursor, user_id=user_id, fingerprint=fingerprint, now=now
        )
        cursor_at = _decode_dt(payload, "t")
        try:
            cursor_id = int(payload["i"])
        except (KeyError, ValueError) as exc:
            raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标缺少事件 ID") from exc

    async with state.db.session(user_id=user_id, begin=True) as session:
        allowed, retry_after = await state.limiter.hit(
            session, f"audit:{user_id}", limit=120, window_seconds=60
        )
        if not allowed:
            raise ApiError(
                ErrorCode.RATE_LIMITED, headers={"Retry-After": str(retry_after)}
            )
        rows = await AuditLogRepository().list_for_actor(
            session,
            actor_id=user_id,
            action=action,
            target_type=target_type,
            since=since,
            until=until,
            cursor_at=cursor_at,
            cursor_id=cursor_id,
            limit=limit + 1,
        )

    has_more = len(rows) > limit
    kept = rows[:limit]
    next_cursor = None
    if has_more and kept:
        last = kept[-1]
        next_cursor = encode_cursor(
            {
                "u": str(user_id),
                "f": fingerprint,
                "t": last["at"].isoformat(),
                "i": str(last["id"]),
                "e": str(int(now.timestamp()) + _CURSOR_TTL_SECONDS),
            }
        )
    return AuditLogPage(
        items=[_event_out(row) for row in kept],
        next_cursor=next_cursor,
        has_more=has_more,
    )


@router.get(
    "/admin/audit-logs", response_model=AdminAuditPage, operation_id="adminListAuditLogs"
)
async def admin_list_audit_logs(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    date_from: Annotated[datetime | None, Query(alias="from")] = None,
    date_to: Annotated[datetime | None, Query(alias="to")] = None,
    bucket: Annotated[Literal["hour", "day"], Query()] = "day",
    action: Annotated[str | None, Query(max_length=64)] = None,
    source: Annotated[Literal["api"] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> AdminAuditPage:
    state = get_state(request)
    user_id = ctx.require_user()
    if ctx.role is not Role.ADMIN:
        raise ApiError(ErrorCode.NOT_FOUND, detail="资源不存在")
    if action is not None:
        require_registered_action(action)

    now = state.clock.now()
    since = _aware(date_from, "from") or (now - timedelta(hours=24))
    until = _aware(date_to, "to") or now
    if since >= until:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail="from 必须早于 to")
    if bucket == "hour" and until - since > timedelta(days=7):
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail="bucket=hour 的区间不能超过 7 天")

    fingerprint = _fingerprint(
        {
            "from": since.isoformat(),
            "to": until.isoformat(),
            "bucket": bucket,
            "action": action,
            "source": source,
        }
    )
    cursor_bucket: datetime | None = None
    cursor_action: str | None = None
    cursor_source: str | None = None
    if cursor is not None:
        payload = _decode_bound_cursor(
            cursor, user_id=user_id, fingerprint=fingerprint, now=now
        )
        cursor_bucket = _decode_dt(payload, "b")
        try:
            cursor_action = payload["a"]
            cursor_source = payload["s"]
        except KeyError as exc:
            raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标缺少聚合排序键") from exc

    async with state.db.session(user_id=user_id, begin=True) as session:
        allowed, retry_after = await state.limiter.hit(
            session, f"admin_audit:{user_id}", limit=30, window_seconds=60
        )
        if not allowed:
            raise ApiError(
                ErrorCode.RATE_LIMITED, headers={"Retry-After": str(retry_after)}
            )
        db_user = await UserRepository(session).by_id(user_id)
        if db_user is None or db_user.role != Role.ADMIN.value:
            raise ApiError(ErrorCode.NOT_FOUND, detail="资源不存在")

        repo = AuditLogRepository()
        rows = await repo.aggregate_system(
            session,
            bucket=bucket,
            action=action,
            source=source,
            since=since,
            until=until,
            cursor_bucket=cursor_bucket,
            cursor_action=cursor_action,
            cursor_source=cursor_source,
            limit=limit + 1,
        )
        total_events, distinct_actors = await repo.summarize_system(
            session, action=action, source=source, since=since, until=until
        )
        top_rows = await repo.top_actions_system(
            session, action=action, source=source, since=since, until=until
        )

        has_more = len(rows) > limit
        kept = rows[:limit]
        await audit.record(
            session,
            action="audit.admin_read",
            actor_id=user_id,
            target_type="audit_log",
            meta={
                "endpoint": "/admin/audit-logs",
                "filters": {
                    "from": since.isoformat(),
                    "to": until.isoformat(),
                    "bucket": bucket,
                    "action": action,
                    "source": source,
                },
                "buckets": len(kept),
                "row_count": len(kept),
            },
            request_id=current_request_id(),
            source="api",
        )

    next_cursor = None
    if has_more and kept:
        last = kept[-1]
        next_cursor = encode_cursor(
            {
                "u": str(user_id),
                "f": fingerprint,
                "b": last["bucket_start"].isoformat(),
                "a": last["action"],
                "s": last["source"] or "",
                "e": str(int(now.timestamp()) + _CURSOR_TTL_SECONDS),
            }
        )
    return AdminAuditPage(
        items=[
            AdminAuditBucketOut(
                bucket_start=row["bucket_start"],
                action=row["action"],
                source=row["source"],
                events=int(row["events"]),
                actors=int(row["actors"]),
                failures=int(row["failures"]),
                first_at=row["first_at"],
                last_at=row["last_at"],
            )
            for row in kept
        ],
        summary=AdminAuditSummaryOut(
            total_events=total_events,
            distinct_actors=distinct_actors,
            top_actions=[
                AdminAuditTopActionOut(action=row["action"], events=int(row["events"]))
                for row in top_rows
            ],
        ),
        next_cursor=next_cursor,
        has_more=has_more,
    )
