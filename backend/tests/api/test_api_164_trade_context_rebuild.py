"""API-164 验收：重建逐笔上下文入队。

覆盖：202 + Location/Retry-After、同参单飞复用（X-Job-Reused）、幂等重放、
无流水 422、缺幂等键 422、admin 403、跨账号互不影响。
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from stock_ledger.models import Trade

pytestmark = pytest.mark.api

_API = "/api/v1"


async def _seed_trade(engine: AsyncEngine, *, user_id: uuid.UUID) -> str:
    trade_id = f"trd_{uuid.uuid4().hex[:12]}"
    async with AsyncSession(engine) as session:
        session.add(
            Trade(
                id=trade_id,
                user_id=user_id,
                batch_id=None,
                trade_date=date(2026, 6, 30),
                security_code="600519",
                security_name="贵州茅台",
                side="buy",
                quantity_units=100_0000,
                price_units=1700_000000,
                amount_units=-170_000_00,
                commission_units=0,
                stamp_tax_units=0,
                other_fee_units=0,
                cash_balance_units=-70_000_00,
                cash_balance_available=True,
                category="buy",
                occurrence_idx=0,
                source="import",
                version=1,
                summary="证券买入",
                dedupe_key=f"600519:{uuid.uuid4().hex[:10]}",
            )
        )
        await session.commit()
    return trade_id


async def test_api_164_rebuild_happy_reuse_and_replay(
    client: httpx.AsyncClient, account_factory: Any, owner_engine: AsyncEngine
) -> None:
    acc = await account_factory()
    await _seed_trade(owner_engine, user_id=acc.user_id)
    key = f"ctx-rebuild-{uuid.uuid4().hex}"

    first = await client.post(
        f"{_API}/trade-contexts/rebuild",
        headers={**acc.headers, "Idempotency-Key": key},
    )
    assert first.status_code == 202, first.text
    body = first.json()
    assert body["type"] == "build_trade_context"
    assert body["status"] == "pending"
    assert first.headers["Location"] == f"{_API}/jobs/{body['job_id']}"
    assert first.headers["Retry-After"] == "1"
    assert "X-Job-Reused" not in first.headers

    job = await client.get(f"{_API}/jobs/{body['job_id']}", headers=acc.headers)
    assert job.status_code == 200, job.text
    assert job.json()["type"] == "build_trade_context"

    # 同参不同幂等键：复用在途任务，不新建 job。
    reuse = await client.post(
        f"{_API}/trade-contexts/rebuild",
        headers={**acc.headers, "Idempotency-Key": f"ctx-reuse-{uuid.uuid4().hex}"},
    )
    assert reuse.status_code == 202, reuse.text
    assert reuse.json()["job_id"] == body["job_id"]
    assert reuse.headers["X-Job-Reused"] == "true"

    # 同键同体重放：直接返回原响应。
    replay = await client.post(
        f"{_API}/trade-contexts/rebuild",
        headers={**acc.headers, "Idempotency-Key": key},
    )
    assert replay.status_code == 202, replay.text
    assert replay.json()["job_id"] == body["job_id"]
    assert replay.headers["Idempotency-Replayed"] == "true"


async def test_api_164_requires_ledger_data(
    client: httpx.AsyncClient, account_factory: Any
) -> None:
    acc = await account_factory()
    resp = await client.post(
        f"{_API}/trade-contexts/rebuild",
        headers={**acc.headers, "Idempotency-Key": f"ctx-empty-{uuid.uuid4().hex}"},
    )
    assert resp.status_code == 422, resp.text
    payload = resp.json()
    assert payload["code"] == "VALIDATION_ERROR"
    assert "账单" in payload["detail"]


async def test_api_164_requires_idempotency_key(
    client: httpx.AsyncClient, account_factory: Any
) -> None:
    acc = await account_factory()
    resp = await client.post(f"{_API}/trade-contexts/rebuild", headers=acc.headers)
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "VALIDATION_ERROR"

    short = await client.post(
        f"{_API}/trade-contexts/rebuild",
        headers={**acc.headers, "Idempotency-Key": "short"},
    )
    assert short.status_code == 422, short.text


async def test_api_164_admin_forbidden(client: httpx.AsyncClient, account_factory: Any) -> None:
    admin = await account_factory(role="admin")
    resp = await client.post(
        f"{_API}/trade-contexts/rebuild",
        headers={**admin.headers, "Idempotency-Key": f"ctx-admin-{uuid.uuid4().hex}"},
    )
    assert resp.status_code == 403
    assert resp.json()["code"] == "ADMIN_CANNOT_READ_TRADES"


async def test_api_164_cross_tenant_isolated(
    client: httpx.AsyncClient, account_factory: Any, owner_engine: AsyncEngine
) -> None:
    owner = await account_factory()
    other = await account_factory()
    await _seed_trade(owner_engine, user_id=owner.user_id)
    await _seed_trade(owner_engine, user_id=other.user_id)
    key = f"ctx-shared-{uuid.uuid4().hex}"

    first = await client.post(
        f"{_API}/trade-contexts/rebuild",
        headers={**owner.headers, "Idempotency-Key": key},
    )
    assert first.status_code == 202, first.text

    second = await client.post(
        f"{_API}/trade-contexts/rebuild",
        headers={**other.headers, "Idempotency-Key": key},
    )
    assert second.status_code == 202, second.text
    assert second.json()["job_id"] != first.json()["job_id"]
    assert "Idempotency-Replayed" not in second.headers
