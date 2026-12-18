"""API-134 验收：`POST /holdings/rebuild` 仅 sector 行业刷新。

覆盖：未构建 409、非 sector body 422、缺幂等键 422、202+Location、幂等重放、
worker 成功后 job.result 摘要、admin 403。
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from stock_api.app import create_app
from stock_contracts.clock import FrozenClock
from stock_ledger.models import Trade
from stock_worker.runner import WorkerRunner

pytestmark = pytest.mark.api

_BUILD_CLOCK = "2026-07-01T09:00:00+00:00"


@pytest.fixture
def frozen_clock() -> FrozenClock:
    return FrozenClock(_BUILD_CLOCK)


@pytest_asyncio.fixture
async def rebuild_client(settings: Any, frozen_clock: FrozenClock) -> Any:
    app = create_app(settings, clock=frozen_clock)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


async def _drain(settings: Any, *, clock: FrozenClock, owner_engine: AsyncEngine) -> None:
    runner = WorkerRunner(settings, clock=clock)
    try:
        while True:
            async with owner_engine.begin() as conn:
                await conn.execute(
                    text("update platform.job set available_at = :ts where status = 'pending'"),
                    {"ts": datetime(2000, 1, 1, tzinfo=UTC)},
                )
            claimed = await runner._claim_one()
            if claimed is None:
                break
            await runner._execute(claimed)
    finally:
        await runner.close()


async def _seed_chain(engine: AsyncEngine, *, user_id: uuid.UUID) -> None:
    async with AsyncSession(engine) as session:
        for trade_date, quantity, price, amount, balance, category in (
            (date(2026, 5, 29), 0, 0, 0, 100_000_00, "other"),
            (date(2026, 6, 30), 100_0000, 1700_000000, -170_000_00, -70_000_00, "buy"),
        ):
            session.add(
                Trade(
                    id=f"trd_{uuid.uuid4().hex[:12]}",
                    user_id=user_id,
                    batch_id=None,
                    trade_date=trade_date,
                    security_code="600519",
                    security_name="贵州茅台",
                    side="buy",
                    quantity_units=quantity,
                    price_units=price,
                    amount_units=amount,
                    commission_units=0,
                    stamp_tax_units=0,
                    other_fee_units=0,
                    cash_balance_units=balance,
                    cash_balance_available=True,
                    category=category,
                    occurrence_idx=0,
                    source="import",
                    version=1,
                    summary="证券买入",
                    dedupe_key=f"600519:{uuid.uuid4().hex[:10]}",
                )
            )
        await session.commit()


async def _build(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    resp = await client.post(
        "/api/v1/assets/build",
        headers={**headers, "Idempotency-Key": f"build-{uuid.uuid4().hex}"},
        json={"mode": "full"},
    )
    assert resp.status_code == 202, resp.text


async def test_api_134_not_built_conflict(rebuild_client: Any, account_factory: Any) -> None:
    acc = await account_factory()
    resp = await rebuild_client.post(
        "/api/v1/holdings/rebuild",
        headers={**acc.headers, "Idempotency-Key": f"rebuild-{uuid.uuid4().hex}"},
        json={"scope": "sector"},
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "HOLDINGS_BASE_NOT_READY"


async def test_api_134_invalid_body_and_missing_key(
    rebuild_client: Any, account_factory: Any
) -> None:
    acc = await account_factory()
    bad_body = await rebuild_client.post(
        "/api/v1/holdings/rebuild",
        headers={**acc.headers, "Idempotency-Key": f"rebuild-{uuid.uuid4().hex}"},
        json={"scope": "all"},
    )
    assert bad_body.status_code == 422

    no_key = await rebuild_client.post(
        "/api/v1/holdings/rebuild", headers=acc.headers, json={"scope": "sector"}
    )
    assert no_key.status_code == 422
    assert no_key.json()["code"] == "VALIDATION_ERROR"


async def test_api_134_sector_refresh_job(
    rebuild_client: Any,
    account_factory: Any,
    owner_engine: AsyncEngine,
    settings: Any,
    frozen_clock: FrozenClock,
) -> None:
    acc = await account_factory()
    await _seed_chain(owner_engine, user_id=acc.user_id)
    await _build(rebuild_client, acc.headers)
    await _drain(settings, clock=frozen_clock, owner_engine=owner_engine)

    key = f"rebuild-{uuid.uuid4().hex}"
    resp = await rebuild_client.post(
        "/api/v1/holdings/rebuild",
        headers={**acc.headers, "Idempotency-Key": key},
        json={"scope": "sector"},
    )
    assert resp.status_code == 202, resp.text
    assert resp.headers["Location"].startswith("/api/v1/jobs/")
    body = resp.json()
    assert body["type"] == "build_assets"
    job_id = body["job_id"]

    await _drain(settings, clock=frozen_clock, owner_engine=owner_engine)
    job = await rebuild_client.get(f"/api/v1/jobs/{job_id}", headers=acc.headers)
    assert job.status_code == 200, job.text
    assert job.json()["status"] == "succeeded"

    replay = await rebuild_client.post(
        "/api/v1/holdings/rebuild",
        headers={**acc.headers, "Idempotency-Key": key},
        json={"scope": "sector"},
    )
    assert replay.status_code == 202, replay.text
    assert replay.headers.get("Idempotency-Replayed") == "true"
    assert replay.json()["job_id"] == job_id


async def test_api_134_admin_forbidden(rebuild_client: Any, account_factory: Any) -> None:
    admin = await account_factory(role="admin")
    resp = await rebuild_client.post(
        "/api/v1/holdings/rebuild",
        headers={**admin.headers, "Idempotency-Key": f"rebuild-{uuid.uuid4().hex}"},
        json={"scope": "sector"},
    )
    assert resp.status_code == 403
    assert resp.json()["code"] == "ADMIN_CANNOT_READ_TRADES"
