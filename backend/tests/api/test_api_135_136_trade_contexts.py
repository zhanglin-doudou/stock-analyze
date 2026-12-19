"""API-135/136 验收：逐笔上下文详情与列表。

覆盖：构建后可读、未构建 200+status=missing、跨账号 404、默认排除 orphan、
过滤器/损坏游标、admin 403。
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
async def ctx_client(settings: Any, frozen_clock: FrozenClock) -> Any:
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


async def _seed_trade(
    engine: AsyncEngine,
    *,
    user_id: uuid.UUID,
    trade_date: date,
    quantity_units: int,
    price_units: int,
    amount_units: int,
    cash_balance_units: int,
    category: str,
) -> str:
    trade_id = f"trd_{uuid.uuid4().hex[:12]}"
    async with AsyncSession(engine) as session:
        session.add(
            Trade(
                id=trade_id,
                user_id=user_id,
                batch_id=None,
                trade_date=trade_date,
                security_code="600519",
                security_name="贵州茅台",
                side="buy",
                quantity_units=quantity_units,
                price_units=price_units,
                amount_units=amount_units,
                commission_units=0,
                stamp_tax_units=0,
                other_fee_units=0,
                cash_balance_units=cash_balance_units,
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
    return trade_id


async def _build_and_ctx(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    settings: Any,
    clock: FrozenClock,
    owner_engine: AsyncEngine,
) -> None:
    resp = await client.post(
        "/api/v1/assets/build",
        headers={**headers, "Idempotency-Key": f"build-{uuid.uuid4().hex}"},
        json={"mode": "full"},
    )
    assert resp.status_code == 202, resp.text
    await _drain(settings, clock=clock, owner_engine=owner_engine)


async def test_api_135_detail_and_136_list(
    ctx_client: Any,
    account_factory: Any,
    owner_engine: AsyncEngine,
    settings: Any,
    frozen_clock: FrozenClock,
) -> None:
    acc = await account_factory()
    await _seed_trade(
        owner_engine,
        user_id=acc.user_id,
        trade_date=date(2026, 5, 29),
        quantity_units=0,
        price_units=0,
        amount_units=0,
        cash_balance_units=100_000_00,
        category="other",
    )
    buy_id = await _seed_trade(
        owner_engine,
        user_id=acc.user_id,
        trade_date=date(2026, 6, 30),
        quantity_units=100_0000,
        price_units=1700_000000,
        amount_units=-170_000_00,
        cash_balance_units=-70_000_00,
        category="buy",
    )
    await _build_and_ctx(ctx_client, acc.headers, settings, frozen_clock, owner_engine)

    detail = await ctx_client.get(
        f"/api/v1/trades/{buy_id}/context", headers=acc.headers
    )
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["trade_id"] == buy_id
    assert body["scenario"]["code"] == "reference_v1"
    assert body["status"] in {"ok", "degraded", "insufficient", "blocked"}
    assert isinstance(body["feature_status"], dict)

    listing = await ctx_client.get(
        "/api/v1/trade-contexts", headers=acc.headers, params={"side": "buy"}
    )
    assert listing.status_code == 200, listing.text
    page = listing.json()
    assert any(item["trade_id"] == buy_id for item in page["items"])

    bad_side = await ctx_client.get(
        "/api/v1/trade-contexts", headers=acc.headers, params={"side": "hold"}
    )
    assert bad_side.status_code == 422

    bad_cursor = await ctx_client.get(
        "/api/v1/trade-contexts", headers=acc.headers, params={"cursor": "broken"}
    )
    assert bad_cursor.status_code == 400
    assert bad_cursor.json()["code"] == "INVALID_CURSOR"


async def test_api_135_orphan_excluded_from_list_but_readable(
    ctx_client: Any,
    account_factory: Any,
    owner_engine: AsyncEngine,
    settings: Any,
    frozen_clock: FrozenClock,
) -> None:
    acc = await account_factory()
    await _seed_trade(
        owner_engine,
        user_id=acc.user_id,
        trade_date=date(2026, 5, 29),
        quantity_units=0,
        price_units=0,
        amount_units=0,
        cash_balance_units=100_000_00,
        category="other",
    )
    buy_id = await _seed_trade(
        owner_engine,
        user_id=acc.user_id,
        trade_date=date(2026, 6, 30),
        quantity_units=100_0000,
        price_units=1700_000000,
        amount_units=-170_000_00,
        cash_balance_units=-70_000_00,
        category="buy",
    )
    await _build_and_ctx(ctx_client, acc.headers, settings, frozen_clock, owner_engine)

    async with owner_engine.begin() as conn:
        await conn.execute(
            text(
                "update review.trade_context set status = 'orphan' "
                "where user_id = :uid and trade_id = :tid"
            ),
            {"uid": acc.user_id, "tid": buy_id},
        )

    listing = await ctx_client.get("/api/v1/trade-contexts", headers=acc.headers)
    assert listing.status_code == 200, listing.text
    assert all(item["trade_id"] != buy_id for item in listing.json()["items"])

    detail = await ctx_client.get(f"/api/v1/trades/{buy_id}/context", headers=acc.headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["status"] == "orphan"


async def test_api_135_missing_context_and_cross_tenant(
    ctx_client: Any,
    account_factory: Any,
    owner_engine: AsyncEngine,
    settings: Any,
    frozen_clock: FrozenClock,
) -> None:
    acc = await account_factory()
    other = await account_factory()
    await _seed_trade(
        owner_engine,
        user_id=acc.user_id,
        trade_date=date(2026, 5, 29),
        quantity_units=0,
        price_units=0,
        amount_units=0,
        cash_balance_units=100_000_00,
        category="other",
    )
    await _build_and_ctx(ctx_client, acc.headers, settings, frozen_clock, owner_engine)

    # 构建后新增流水：流水存在但尚未生成上下文 → 200 + status=missing。
    late_id = await _seed_trade(
        owner_engine,
        user_id=acc.user_id,
        trade_date=date(2026, 7, 1),
        quantity_units=100_0000,
        price_units=1700_000000,
        amount_units=-170_000_00,
        cash_balance_units=-240_000_00,
        category="buy",
    )
    resp = await ctx_client.get(f"/api/v1/trades/{late_id}/context", headers=acc.headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "missing"

    cross = await ctx_client.get(f"/api/v1/trades/{late_id}/context", headers=other.headers)
    assert cross.status_code == 404
    assert cross.json()["code"] == "NOT_FOUND"

    other_list = await ctx_client.get("/api/v1/trade-contexts", headers=other.headers)
    assert other_list.status_code == 200, other_list.text
    assert other_list.json()["items"] == []


async def test_api_135_admin_forbidden(ctx_client: Any, account_factory: Any) -> None:
    admin = await account_factory(role="admin")
    resp = await ctx_client.get("/api/v1/trade-contexts", headers=admin.headers)
    assert resp.status_code == 403
    assert resp.json()["code"] == "ADMIN_CANNOT_READ_TRADES"
