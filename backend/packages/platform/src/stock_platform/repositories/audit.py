"""审计读取仓储（API-065/066）。

- `audit_log` 无 RLS：本人查询必须显式 `actor_id` 过滤（设计 §6.2）。
- 聚合按 `Asia/Shanghai` 切桶，但返回 UTC 瞬时；SQL 表达式与设计 §3.5 一致。
- 只读；调用方负责 `audit.admin_read` 留痕与事务提交。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_META_COLUMNS = (
    "id, actor_id, action, target_type, target_id, meta, "
    "request_id, ip_hash, source, at"
)

_BUCKET_EXPR = {
    "day": "date_trunc('day', at AT TIME ZONE 'Asia/Shanghai') AT TIME ZONE 'Asia/Shanghai'",
    "hour": "date_trunc('hour', at AT TIME ZONE 'Asia/Shanghai') AT TIME ZONE 'Asia/Shanghai'",
}


def _where(
    *,
    actor_id: uuid.UUID | None,
    action: str | None,
    target_type: str | None,
    since: datetime | None,
    until: datetime | None,
    source: str | None,
) -> tuple[list[str], dict[str, Any]]:
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if actor_id is not None:
        clauses.append("actor_id = :actor_id")
        params["actor_id"] = actor_id
    if action is not None:
        clauses.append("action = :action")
        params["action"] = action
    if target_type is not None:
        clauses.append("target_type = :target_type")
        params["target_type"] = target_type
    if since is not None:
        clauses.append("at >= :since")
        params["since"] = since
    if until is not None:
        clauses.append("at < :until")
        params["until"] = until
    if source is not None:
        clauses.append("source = :source")
        params["source"] = source
    return clauses, params


class AuditLogRepository:
    """审计读取；写路径仍只走 `stock_platform.audit.record()`。"""

    async def list_for_actor(
        self,
        session: AsyncSession,
        *,
        actor_id: uuid.UUID,
        action: str | None = None,
        target_type: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        cursor_at: datetime | None = None,
        cursor_id: int | None = None,
        limit: int,
    ) -> Sequence[Any]:
        clauses, params = _where(
            actor_id=actor_id,
            action=action,
            target_type=target_type,
            since=since,
            until=until,
            source=None,
        )
        if cursor_at is not None and cursor_id is not None:
            clauses.append("(at < :cursor_at OR (at = :cursor_at AND id < :cursor_id))")
            params["cursor_at"] = cursor_at
            params["cursor_id"] = cursor_id
        where_sql = " AND ".join(clauses)
        params["limit"] = limit
        result = await session.execute(
            text(
                f"SELECT {_META_COLUMNS} FROM platform.audit_log "
                f"WHERE {where_sql} ORDER BY at DESC, id DESC LIMIT :limit"
            ),
            params,
        )
        return result.mappings().all()

    async def aggregate_system(
        self,
        session: AsyncSession,
        *,
        bucket: Literal["day", "hour"],
        action: str | None = None,
        source: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        cursor_bucket: datetime | None = None,
        cursor_action: str | None = None,
        cursor_source: str | None = None,
        limit: int,
    ) -> Sequence[Any]:
        clauses, params = _where(
            actor_id=None,
            action=action,
            target_type=None,
            since=since,
            until=until,
            source=source,
        )
        outer_where = ""
        if cursor_bucket is not None and cursor_action is not None and cursor_source is not None:
            outer_where = (
                "WHERE (bucket_start < :cursor_bucket "
                "OR (bucket_start = :cursor_bucket AND action > :cursor_action) "
                "OR (bucket_start = :cursor_bucket AND action = :cursor_action "
                "AND coalesce(source, '') > :cursor_source))"
            )
            params["cursor_bucket"] = cursor_bucket
            params["cursor_action"] = cursor_action
            params["cursor_source"] = cursor_source
        where_sql = " AND ".join(clauses) if clauses else "TRUE"
        params["limit"] = limit
        result = await session.execute(
            text(
                "SELECT bucket_start, action, source, events, actors, failures, "
                "first_at, last_at FROM ("
                f"  SELECT {_BUCKET_EXPR[bucket]} AS bucket_start, action, source, "
                "  count(*) AS events, count(DISTINCT actor_id) AS actors, "
                "  count(*) FILTER (WHERE action = 'auth.login_failed') AS failures, "
                "  min(at) AS first_at, max(at) AS last_at "
                f"  FROM platform.audit_log WHERE {where_sql} "
                "  GROUP BY 1, 2, 3"
                f") AS buckets {outer_where} "
                "ORDER BY bucket_start DESC, action ASC, coalesce(source, '') ASC "
                "LIMIT :limit"
            ),
            params,
        )
        return result.mappings().all()

    async def summarize_system(
        self,
        session: AsyncSession,
        *,
        action: str | None = None,
        source: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> tuple[int, int]:
        clauses, params = _where(
            actor_id=None,
            action=action,
            target_type=None,
            since=since,
            until=until,
            source=source,
        )
        where_sql = " AND ".join(clauses) if clauses else "TRUE"
        result = await session.execute(
            text(
                "SELECT count(*) AS total_events, "
                "count(DISTINCT actor_id) AS distinct_actors "
                f"FROM platform.audit_log WHERE {where_sql}"
            ),
            params,
        )
        row = result.mappings().one()
        return int(row["total_events"]), int(row["distinct_actors"])

    async def top_actions_system(
        self,
        session: AsyncSession,
        *,
        action: str | None = None,
        source: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 5,
    ) -> Sequence[Any]:
        clauses, params = _where(
            actor_id=None,
            action=action,
            target_type=None,
            since=since,
            until=until,
            source=source,
        )
        where_sql = " AND ".join(clauses) if clauses else "TRUE"
        params["limit"] = limit
        result = await session.execute(
            text(
                "SELECT action, count(*) AS events FROM platform.audit_log "
                f"WHERE {where_sql} GROUP BY action "
                "ORDER BY events DESC, action ASC LIMIT :limit"
            ),
            params,
        )
        return result.mappings().all()
