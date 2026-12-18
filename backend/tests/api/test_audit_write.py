"""审计写入补齐（T-AUD-02）：request_id 同源、登录失败留痕、fail-closed。"""

from __future__ import annotations

import hashlib

import pytest
from sqlalchemy import text
from stock_contracts.errors import ErrorCode
from stock_platform import audit as audit_module

pytestmark = pytest.mark.api


async def test_login_audit_uses_middleware_request_id(
    client, api_prefix, account_factory, owner_engine
) -> None:
    acc = await account_factory(email="audit-login@example.com")
    resp = await client.post(
        f"{api_prefix}/auth/login",
        json={"email": acc.email, "password": acc.password},
    )
    assert resp.status_code == 200, resp.text
    request_id = resp.headers["x-request-id"]
    assert request_id

    async with owner_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "select action, actor_id, request_id, source "
                    "from platform.audit_log where action = 'auth.login' "
                    "order by id desc limit 1"
                )
            )
        ).mappings().one()
    assert row["request_id"] == request_id
    assert str(row["actor_id"]) == resp.json()["user"]["id"]
    assert row["source"] == "api"


async def test_login_failed_writes_audit_without_actor(
    client, api_prefix, account_factory, owner_engine
) -> None:
    acc = await account_factory(email="audit-failed@example.com")
    resp = await client.post(
        f"{api_prefix}/auth/login",
        json={"email": acc.email, "password": "wrong-password-x"},
    )
    assert resp.status_code == 401, resp.text
    assert resp.json()["code"] == ErrorCode.INVALID_CREDENTIALS.value

    expected_target = hashlib.sha256(acc.email.strip().lower().encode("utf-8")).hexdigest()
    async with owner_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "select action, actor_id, target_type, target_id, meta, "
                    "request_id, ip_hash, source "
                    "from platform.audit_log where action = 'auth.login_failed' "
                    "order by id desc limit 1"
                )
            )
        ).mappings().one()
    assert row["actor_id"] is None
    assert row["target_type"] == "email"
    assert row["target_id"] == expected_target
    assert row["meta"] == {"reason": "bad_credentials"}
    assert row["request_id"] == resp.headers["x-request-id"]
    assert row["ip_hash"]
    assert row["source"] == "api"


async def test_login_failure_audit_failure_is_fail_closed(
    client, api_prefix, account_factory, monkeypatch
) -> None:
    acc = await account_factory(email="audit-down@example.com")

    async def _boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(audit_module, "record", _boom)
    resp = await client.post(
        f"{api_prefix}/auth/login",
        json={"email": acc.email, "password": "wrong-password-x"},
    )
    assert resp.status_code == 500, resp.text
