"""API-065/066 审计读取验收（真库）。"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from stock_contracts.errors import ErrorCode
from stock_platform import audit as audit_module

pytestmark = pytest.mark.api


def _dt(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


async def _seed_audit(
    engine: AsyncEngine,
    *,
    actor_id: uuid.UUID | None,
    action: str,
    at: datetime,
    source: str | None = "api",
    target_type: str | None = None,
    target_id: str | None = None,
    meta: dict[str, Any] | None = None,
    request_id: str | None = "req-seed",
) -> int:
    async with engine.begin() as conn:
        return (
            await conn.execute(
                text(
                    "insert into platform.audit_log "
                    "(actor_id, action, target_type, target_id, meta, request_id, "
                    "ip_hash, source, at) values "
                    "(:actor_id, :action, :target_type, :target_id, CAST(:meta AS jsonb), "
                    ":request_id, :ip_hash, :source, :at) returning id"
                ),
                {
                    "actor_id": actor_id,
                    "action": action,
                    "target_type": target_type,
                    "target_id": target_id,
                    "meta": json.dumps(meta or {}),
                    "request_id": request_id,
                    "ip_hash": "iphash",
                    "source": source,
                    "at": at,
                },
            )
        ).scalar_one()


async def _get(client, url: str, headers: dict[str, str], **params: Any):
    return await client.get(url, headers=headers, params=params)


# ══ API-065 本人审计 ═══════════════════════════════════════


async def test_api_065_lists_own_events_utc_and_request_id(
    client, api_prefix, account_factory
) -> None:
    acc = await account_factory(email="audit-065-own@example.com")
    resp = await _get(client, f"{api_prefix}/audit-logs", acc.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["items"]
    assert body["has_more"] in (True, False)
    for item in body["items"]:
        assert item["actor"]["id"] == str(acc.user_id)
        assert item["at"].endswith("Z")
        assert "source" in item
        assert "request_id" in item
        assert "metadata" in item
    assert any(item["action"] == "auth.login" and item["request_id"] for item in body["items"])


async def test_api_065_cross_user_isolated(client, api_prefix, account_factory) -> None:
    owner = await account_factory(email="audit-065-a@example.com")
    intruder = await account_factory(email="audit-065-b@example.com")

    owner_resp = await _get(client, f"{api_prefix}/audit-logs", owner.headers)
    intruder_resp = await _get(client, f"{api_prefix}/audit-logs", intruder.headers)
    assert owner_resp.status_code == 200
    assert intruder_resp.status_code == 200
    owner_ids = {item["actor"]["id"] for item in owner_resp.json()["items"]}
    intruder_ids = {item["actor"]["id"] for item in intruder_resp.json()["items"]}
    assert owner_ids == {str(owner.user_id)}
    assert intruder_ids == {str(intruder.user_id)}
    assert str(owner.user_id) not in intruder_ids


async def test_api_065_action_filter_invalid_422_and_empty_200(
    client, api_prefix, account_factory
) -> None:
    acc = await account_factory(email="audit-065-filter@example.com")
    resp = await _get(
        client, f"{api_prefix}/audit-logs", acc.headers, action="auth.login"
    )
    assert resp.status_code == 200
    assert all(item["action"] == "auth.login" for item in resp.json()["items"])

    bad = await _get(
        client, f"{api_prefix}/audit-logs", acc.headers, action="legacy.unknown"
    )
    assert bad.status_code == 422
    assert bad.json()["code"] == ErrorCode.VALIDATION_ERROR.value

    empty = await _get(
        client, f"{api_prefix}/audit-logs", acc.headers, action="token.revoke"
    )
    assert empty.status_code == 200
    assert empty.json()["items"] == []
    assert empty.json()["next_cursor"] is None
    assert empty.json()["has_more"] is False


async def test_api_065_cursor_pagination_no_dup_no_gap(
    client, api_prefix, account_factory, owner_engine
) -> None:
    acc = await account_factory(email="audit-065-page@example.com")
    base = _dt("2026-06-01T00:00:00Z")
    seeded = []
    for i in range(7):
        seeded.append(
            await _seed_audit(
                owner_engine,
                actor_id=acc.user_id,
                action="trade.update",
                at=base + timedelta(minutes=i),
                source=None if i % 2 else "api",
                target_type="trade",
                target_id=f"trd_{i}",
                meta={"i": i},
            )
        )

    seen: list[int] = []
    cursor = None
    for _ in range(10):
        params: dict[str, Any] = {"action": "trade.update", "limit": 3}
        if cursor:
            params["cursor"] = cursor
        resp = await _get(client, f"{api_prefix}/audit-logs", acc.headers, **params)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        seen.extend(item["event_id"] for item in body["items"])
        if not body["has_more"]:
            assert body["next_cursor"] is None
            break
        cursor = body["next_cursor"]
        assert cursor
    assert len(seen) == len(set(seen)) == 7
    assert set(seen) == set(seeded)


async def test_api_065_read_does_not_write_audit(
    client, api_prefix, account_factory, owner_engine
) -> None:
    acc = await account_factory(email="audit-065-no-trail@example.com")

    async def _count() -> int:
        async with owner_engine.connect() as conn:
            return int(
                (
                    await conn.execute(text("select count(*) from platform.audit_log"))
                ).scalar_one()
            )

    before = await _count()
    resp = await _get(client, f"{api_prefix}/audit-logs", acc.headers)
    assert resp.status_code == 200
    assert await _count() == before


async def test_api_065_cursor_tamper_and_cross_user_400(
    client, api_prefix, account_factory, owner_engine
) -> None:
    owner = await account_factory(email="audit-065-cur-a@example.com")
    intruder = await account_factory(email="audit-065-cur-b@example.com")
    for i in range(3):
        await _seed_audit(
            owner_engine,
            actor_id=owner.user_id,
            action="settings.patch",
            at=_dt("2026-06-02T00:00:00Z") + timedelta(minutes=i),
        )
    first = await _get(
        client, f"{api_prefix}/audit-logs", owner.headers, limit=1
    )
    cursor = first.json()["next_cursor"]
    assert cursor

    tampered = await _get(
        client, f"{api_prefix}/audit-logs", owner.headers, cursor="not-a-cursor"
    )
    assert tampered.status_code == 400
    assert tampered.json()["code"] == ErrorCode.INVALID_CURSOR.value

    other = await _get(
        client, f"{api_prefix}/audit-logs", intruder.headers, cursor=cursor
    )
    assert other.status_code == 400
    assert other.json()["code"] == ErrorCode.INVALID_CURSOR.value


# ══ API-066 admin 聚合 ═════════════════════════════════════


async def test_api_066_non_admin_404_and_anonymous_401(
    client, api_prefix, account_factory
) -> None:
    user = await account_factory(email="audit-066-user@example.com")
    resp = await _get(client, f"{api_prefix}/admin/audit-logs", user.headers)
    assert resp.status_code == 404
    assert resp.json()["code"] == ErrorCode.NOT_FOUND.value

    anon = await client.get(f"{api_prefix}/admin/audit-logs")
    assert anon.status_code == 401


async def test_api_066_downgraded_admin_token_404(
    client, api_prefix, admin, owner_engine
) -> None:
    async with owner_engine.begin() as conn:
        await conn.execute(
            text("update platform.\"user\" set role = 'user' where id = :id"),
            {"id": admin.user_id},
        )
    resp = await _get(client, f"{api_prefix}/admin/audit-logs", admin.headers)
    assert resp.status_code == 404
    assert resp.json()["code"] == ErrorCode.NOT_FOUND.value


async def test_api_066_admin_aggregate_has_no_detail(
    client, api_prefix, admin, account_factory, owner_engine
) -> None:
    user = await account_factory(email="audit-066-actor@example.com")
    at = _dt("2026-05-01T00:00:00Z")
    await _seed_audit(
        owner_engine,
        actor_id=user.user_id,
        action="trade.update",
        at=at,
        target_type="trade",
        target_id="trd_secret",
        meta={"security_code": "600519", "amount": "123.45"},
    )
    resp = await _get(
        client,
        f"{api_prefix}/admin/audit-logs",
        admin.headers,
        **{"from": "2026-04-01T00:00:00Z", "to": "2026-06-01T00:00:00Z"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    forbidden = {
        "target",
        "target_type",
        "target_id",
        "metadata",
        "meta",
        "ip_hash",
        "request_id",
        "actor_id",
        "amount",
        "security_code",
    }

    def _walk(value: Any) -> None:
        if isinstance(value, dict):
            assert not (set(value) & forbidden), value
            for child in value.values():
                _walk(child)
        elif isinstance(value, list):
            for child in value:
                _walk(child)

    _walk(body)
    assert body["summary"]["total_events"] >= 1
    assert any(item["action"] == "trade.update" for item in body["items"])


async def test_api_066_timezone_bucket_and_failures(
    client, api_prefix, admin, account_factory, owner_engine
) -> None:
    actor = await account_factory(email="audit-066-tz@example.com")
    # 上海 2026-06-01 00:30 / 23:30 → 同一 UTC 日桶 2026-05-31T16:00:00Z
    await _seed_audit(
        owner_engine,
        actor_id=actor.user_id,
        action="auth.login",
        at=_dt("2026-05-31T16:30:00Z"),
    )
    await _seed_audit(
        owner_engine,
        actor_id=actor.user_id,
        action="auth.login",
        at=_dt("2026-06-01T15:30:00Z"),
    )
    await _seed_audit(
        owner_engine,
        actor_id=None,
        action="auth.login_failed",
        at=_dt("2026-06-01T15:00:00Z"),
    )
    resp = await _get(
        client,
        f"{api_prefix}/admin/audit-logs",
        admin.headers,
        **{
            "from": "2026-05-31T16:00:00Z",
            "to": "2026-06-01T16:00:00Z",
            "bucket": "day",
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    login = next(item for item in body["items"] if item["action"] == "auth.login")
    failed = next(item for item in body["items"] if item["action"] == "auth.login_failed")
    assert login["bucket_start"] == "2026-05-31T16:00:00Z"
    assert login["events"] == 2
    assert login["actors"] == 1
    assert login["failures"] == 0
    assert failed["failures"] == 1
    assert failed["actors"] == 0


async def test_api_066_cursor_pagination_no_dup_no_gap(
    client, api_prefix, admin, account_factory, owner_engine
) -> None:
    actor = await account_factory(email="audit-066-page@example.com")
    base = _dt("2026-04-01T00:00:00Z")
    expected: set[tuple[str, str, str | None]] = set()
    for i in range(8):
        when = base + timedelta(days=i)
        await _seed_audit(
            owner_engine,
            actor_id=actor.user_id,
            action="settings.patch" if i % 2 else "token.create",
            at=when,
            source=None if i % 3 == 0 else "api",
        )
        shanghai_bucket = (when - timedelta(hours=8)).strftime("%Y-%m-%dT16:00:00Z")
        expected.add(
            (
                shanghai_bucket,
                "settings.patch" if i % 2 else "token.create",
                None if i % 3 == 0 else "api",
            )
        )

    seen: list[tuple[str, str, str | None]] = []
    cursor = None
    for _ in range(20):
        params: dict[str, Any] = {
            "from": "2026-03-31T16:00:00Z",
            "to": "2026-04-10T00:00:00Z",
            "bucket": "day",
            "limit": 3,
        }
        if cursor:
            params["cursor"] = cursor
        resp = await _get(
            client, f"{api_prefix}/admin/audit-logs", admin.headers, **params
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        seen.extend(
            (item["bucket_start"], item["action"], item["source"])
            for item in body["items"]
        )
        if not body["has_more"]:
            assert body["next_cursor"] is None
            break
        cursor = body["next_cursor"]
        assert cursor
    assert len(seen) == len(set(seen))
    assert set(seen) == expected


async def test_api_066_admin_read_written_and_fail_closed(
    client, api_prefix, admin, owner_engine, monkeypatch
) -> None:
    resp = await _get(client, f"{api_prefix}/admin/audit-logs", admin.headers)
    assert resp.status_code == 200

    async with owner_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "select actor_id, meta from platform.audit_log "
                    "where action = 'audit.admin_read' order by id desc limit 1"
                )
            )
        ).mappings().one()
    assert str(row["actor_id"]) == str(admin.user_id)
    assert "filters" in row["meta"]
    assert "items" not in row["meta"]

    async def _boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("audit down")

    monkeypatch.setattr(audit_module, "record", _boom)
    failed = await _get(client, f"{api_prefix}/admin/audit-logs", admin.headers)
    assert failed.status_code == 500


async def test_api_066_empty_range_200(client, api_prefix, admin) -> None:
    resp = await _get(
        client,
        f"{api_prefix}/admin/audit-logs",
        admin.headers,
        **{"from": "2020-01-01T00:00:00Z", "to": "2020-01-02T00:00:00Z"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["items"] == []
    assert body["next_cursor"] is None
    assert body["has_more"] is False
    assert body["summary"]["total_events"] == 0
    assert body["summary"]["distinct_actors"] == 0


async def test_api_066_query_validation(
    client, api_prefix, admin
) -> None:
    bad_action = await _get(
        client, f"{api_prefix}/admin/audit-logs", admin.headers, action="legacy.unknown"
    )
    assert bad_action.status_code == 422

    bad_source = await _get(
        client, f"{api_prefix}/admin/audit-logs", admin.headers, source="web"
    )
    assert bad_source.status_code == 422

    bad_range = await _get(
        client,
        f"{api_prefix}/admin/audit-logs",
        admin.headers,
        bucket="hour",
        **{"from": "2026-01-01T00:00:00Z", "to": "2026-01-09T00:00:00Z"},
    )
    assert bad_range.status_code == 422

    actor_filter = await _get(
        client, f"{api_prefix}/admin/audit-logs", admin.headers, actor_id="x"
    )
    assert actor_filter.status_code == 400
    assert actor_filter.json()["code"] == ErrorCode.UNKNOWN_QUERY_PARAM.value
