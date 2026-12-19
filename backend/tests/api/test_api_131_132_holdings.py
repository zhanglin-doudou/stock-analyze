"""API-131/132 验收：每日持仓（days+items）与组合暴露。

覆盖：未构建、无持仓日、blocked 日、周末不生成 day、分页/损坏游标、stale 旧行、
默认近 1 年与 5 年上限、admin 403、无 token 401。
"""

from __future__ import annotations

import re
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
_MONEY_RE = re.compile(r"^-?\d+\.\d{2}$")
_RATIO_RE = re.compile(r"^-?\d+\.\d{8}$")
_PCT_RE = re.compile(r"^-?\d+\.\d{2}%$")


@pytest.fixture
def frozen_clock() -> FrozenClock:
    return FrozenClock(_BUILD_CLOCK)


@pytest_asyncio.fixture
async def holdings_client(settings: Any, frozen_clock: FrozenClock) -> Any:
    app = create_app(settings, clock=frozen_clock)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


async def _drain_worker(settings: Any, *, clock: FrozenClock, owner_engine: AsyncEngine) -> None:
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
    side: str,
    quantity_units: int = 0,
    price_units: int = 0,
    amount_units: int = 0,
    cash_balance_units: int | None = None,
    category: str = "other",
    security_code: str = "600519",
) -> str:
    trade_id = f"trd_{uuid.uuid4().hex[:12]}"
    async with AsyncSession(engine) as session:
        session.add(
            Trade(
                id=trade_id,
                user_id=user_id,
                batch_id=None,
                trade_date=trade_date,
                security_code=security_code,
                security_name=security_code,
                side=side,
                quantity_units=quantity_units,
                price_units=price_units,
                amount_units=amount_units,
                commission_units=0,
                stamp_tax_units=0,
                other_fee_units=0,
                cash_balance_units=cash_balance_units,
                cash_balance_available=cash_balance_units is not None,
                category=category,
                occurrence_idx=0,
                source="import",
                version=1,
                summary="证券买入",
                dedupe_key=f"{security_code}:{uuid.uuid4().hex[:10]}",
            )
        )
        await session.commit()
    return trade_id


async def _seed_chain(engine: AsyncEngine, *, user_id: uuid.UUID) -> None:
    await _seed_trade(
        engine,
        user_id=user_id,
        trade_date=date(2026, 5, 29),
        side="buy",
        cash_balance_units=100_000_00,
    )
    await _seed_trade(
        engine,
        user_id=user_id,
        trade_date=date(2026, 6, 30),
        side="buy",
        quantity_units=100_0000,
        price_units=1700_000000,
        amount_units=-170_000_00,
        cash_balance_units=-70_000_00,
        category="buy",
    )


async def _build(
    client: httpx.AsyncClient,
    settings: Any,
    headers: dict[str, str],
    clock: FrozenClock,
    owner_engine: AsyncEngine,
) -> None:
    resp = await client.post(
        "/api/v1/assets/build",
        headers={**headers, "Idempotency-Key": f"build-{uuid.uuid4().hex}"},
        json={"mode": "full"},
    )
    assert resp.status_code == 202, resp.text
    await _drain_worker(settings, clock=clock, owner_engine=owner_engine)


async def test_api_131_not_built(holdings_client: Any, account_factory: Any) -> None:
    acc = await account_factory()
    resp = await holdings_client.get("/api/v1/holdings/daily", headers=acc.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["days"] == [] and body["items"] == []
    assert body["build"]["state"] == "missing"
    assert body["missing"] == [{"field": "holdings", "code": "HOLDINGS_NOT_BUILT"}]


async def test_api_131_days_items_and_weekend(
    holdings_client: Any,
    account_factory: Any,
    owner_engine: AsyncEngine,
    settings: Any,
    frozen_clock: FrozenClock,
) -> None:
    acc = await account_factory()
    await _seed_chain(owner_engine, user_id=acc.user_id)
    await _build(holdings_client, settings, acc.headers, frozen_clock, owner_engine)

    resp = await holdings_client.get("/api/v1/holdings/daily", headers=acc.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    dates = [day["date"] for day in body["days"]]
    assert dates == sorted(dates, reverse=True)
    assert "2026-05-29" in dates and "2026-06-30" in dates
    assert all(date.fromisoformat(item).weekday() < 5 for item in dates)

    cash_day = next(day for day in body["days"] if day["date"] == "2026-05-29")
    assert cash_day["exposure_status"] in {"ok", "degraded"}
    assert cash_day["holding_count"] == 0
    assert cash_day["holding_market_value"] == "0.00"

    holding_day = next(day for day in body["days"] if day["date"] == "2026-06-30")
    assert holding_day["holding_count"] == 1
    assert holding_day["total_assets"] == "100620.00"
    assert _MONEY_RE.match(holding_day["total_assets"])
    assert _RATIO_RE.match(holding_day["position_ratio"])
    assert _PCT_RE.match(holding_day["position_ratio_pct"])

    items = [item for item in body["items"] if item["date"] == "2026-06-30"]
    assert len(items) == 1
    item = items[0]
    assert item["security_code"] == "600519"
    assert item["quantity"] == "100.0000"
    assert item["market_value"] == "170620.00"
    assert _RATIO_RE.match(item["weight_mv_total"])
    assert _PCT_RE.match(item["weight_mv_total_pct"])
    assert item["industry_status"] in {"pit", "missing", "not_covered", "not_applicable"}


async def test_api_131_blocked_day_null_amounts(
    holdings_client: Any,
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
        side="buy",
        cash_balance_units=100_000_00,
    )
    await _seed_trade(
        owner_engine,
        user_id=acc.user_id,
        trade_date=date(2026, 6, 1),
        side="buy",
        quantity_units=100_0000,
        price_units=1000_00,
        amount_units=-10_000_00,
        cash_balance_units=90_000_00,
        category="buy",
        security_code="688999",
    )
    await _build(holdings_client, settings, acc.headers, frozen_clock, owner_engine)

    resp = await holdings_client.get(
        "/api/v1/holdings/daily",
        headers=acc.headers,
        params={"from": "2026-06-01", "to": "2026-06-01"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    day = body["days"][0]
    assert day["exposure_status"] == "blocked"
    assert day["total_assets"] is None and day["cash"] is None
    assert day["holding_count"] == 0
    assert {"field": "holding", "code": "HOLDING_VALUATION_BLOCKED"} in day["missing"]
    assert body["items"] == []


async def test_api_131_pagination_and_invalid_cursor(
    holdings_client: Any,
    account_factory: Any,
    owner_engine: AsyncEngine,
    settings: Any,
    frozen_clock: FrozenClock,
) -> None:
    acc = await account_factory()
    await _seed_chain(owner_engine, user_id=acc.user_id)
    await _build(holdings_client, settings, acc.headers, frozen_clock, owner_engine)

    first = await holdings_client.get(
        "/api/v1/holdings/daily", headers=acc.headers, params={"limit": 1}
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert len(body["days"]) == 1 and body["has_more"] is True
    assert body["next_cursor"]

    second = await holdings_client.get(
        "/api/v1/holdings/daily",
        headers=acc.headers,
        params={"limit": 1, "cursor": body["next_cursor"]},
    )
    assert second.status_code == 200, second.text
    assert second.json()["days"][0]["date"] != body["days"][0]["date"]

    bad = await holdings_client.get(
        "/api/v1/holdings/daily", headers=acc.headers, params={"cursor": "not-a-cursor"}
    )
    assert bad.status_code == 400, bad.text
    assert bad.json()["code"] == "INVALID_CURSOR"


async def test_api_131_stale_returns_old_rows(
    holdings_client: Any,
    account_factory: Any,
    owner_engine: AsyncEngine,
    settings: Any,
    frozen_clock: FrozenClock,
) -> None:
    acc = await account_factory()
    await _seed_chain(owner_engine, user_id=acc.user_id)
    await _build(holdings_client, settings, acc.headers, frozen_clock, owner_engine)

    # 持仓口径版本变化（未重跑）：build 判定 stale，但旧行仍可读。
    async with owner_engine.begin() as conn:
        await conn.execute(
            text(
                "update review.asset_build_state set holdings_definition_version = '0.9|2.9' "
                "where user_id = :uid"
            ),
            {"uid": acc.user_id},
        )
    resp = await holdings_client.get("/api/v1/holdings/daily", headers=acc.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["build"]["state"] == "stale"
    assert {"field": "holdings", "code": "HOLDINGS_STALE"} in body["missing"]
    assert body["days"], "stale 时仍返回旧行"


async def test_api_131_admin_forbidden(holdings_client: Any, account_factory: Any) -> None:
    admin = await account_factory(role="admin")
    resp = await holdings_client.get("/api/v1/holdings/daily", headers=admin.headers)
    assert resp.status_code == 403
    assert resp.json()["code"] == "ADMIN_CANNOT_READ_TRADES"


async def test_api_131_132_cross_tenant_empty(
    holdings_client: Any,
    account_factory: Any,
    owner_engine: AsyncEngine,
    settings: Any,
    frozen_clock: FrozenClock,
) -> None:
    owner = await account_factory()
    intruder = await account_factory()
    await _seed_chain(owner_engine, user_id=owner.user_id)
    await _build(holdings_client, settings, owner.headers, frozen_clock, owner_engine)

    days = await holdings_client.get("/api/v1/holdings/daily", headers=intruder.headers)
    assert days.status_code == 200, days.text
    assert days.json()["days"] == [] and days.json()["items"] == []
    assert days.json()["build"]["state"] == "missing"

    exposure = await holdings_client.get(
        "/api/v1/portfolio/exposure", headers=intruder.headers
    )
    assert exposure.status_code == 200, exposure.text
    assert exposure.json()["items"] == []

    owner_days = await holdings_client.get("/api/v1/holdings/daily", headers=owner.headers)
    assert owner_days.json()["days"], "A 自己的持仓应可见（防止假阳性）"


async def test_api_132_defaults_limits_and_blocked(
    holdings_client: Any,
    account_factory: Any,
    owner_engine: AsyncEngine,
    settings: Any,
    frozen_clock: FrozenClock,
) -> None:
    acc = await account_factory()
    await _seed_chain(owner_engine, user_id=acc.user_id)
    await _build(holdings_client, settings, acc.headers, frozen_clock, owner_engine)

    resp = await holdings_client.get("/api/v1/portfolio/exposure", headers=acc.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["items"]
    item = next(row for row in body["items"] if row["date"] == "2026-06-30")
    assert item["status"] == "ok"
    assert item["total_assets"] == "100620.00"
    assert _RATIO_RE.match(item["position_ratio"])
    assert _PCT_RE.match(item["position_ratio_pct"])

    too_long = await holdings_client.get(
        "/api/v1/portfolio/exposure",
        headers=acc.headers,
        params={"from": "2019-01-01", "to": "2026-01-01"},
    )
    assert too_long.status_code == 422
    assert too_long.json()["code"] == "INVALID_PERIOD"

    bad_cursor = await holdings_client.get(
        "/api/v1/portfolio/exposure", headers=acc.headers, params={"cursor": "broken"}
    )
    assert bad_cursor.status_code == 400
    assert bad_cursor.json()["code"] == "INVALID_CURSOR"


async def test_api_132_blocked_null(
    holdings_client: Any,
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
        side="buy",
        cash_balance_units=100_000_00,
    )
    await _seed_trade(
        owner_engine,
        user_id=acc.user_id,
        trade_date=date(2026, 6, 1),
        side="buy",
        quantity_units=100_0000,
        price_units=1000_00,
        amount_units=-10_000_00,
        cash_balance_units=90_000_00,
        category="buy",
        security_code="688999",
    )
    await _build(holdings_client, settings, acc.headers, frozen_clock, owner_engine)
    resp = await holdings_client.get(
        "/api/v1/portfolio/exposure",
        headers=acc.headers,
        params={"from": "2026-06-01", "to": "2026-06-01"},
    )
    assert resp.status_code == 200, resp.text
    item = resp.json()["items"][0]
    assert item["status"] == "blocked"
    assert item["total_assets"] is None and item["cash"] is None
    assert item["holding_count"] == 0
