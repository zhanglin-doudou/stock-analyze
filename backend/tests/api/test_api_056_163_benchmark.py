"""基准设置与搜索（API-055 扩展 / API-056 / API-163，设计 v1.3 §5）。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from stock_api.version import API_PREFIX
from stock_platform.market_models import Instrument
from stock_platform.models import UserSetting

pytestmark = pytest.mark.api

_SETTINGS = f"{API_PREFIX}/settings"
_BENCHMARK = f"{API_PREFIX}/settings/benchmark"
_SEARCH = f"{API_PREFIX}/benchmarks/search"
_NAV = f"{API_PREFIX}/nav"


async def _insert_etf(engine: AsyncEngine, code: str = "510300") -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        session.add(
            Instrument(
                instrument_id=f"etf:{code}",
                kind="etf",
                code=code,
                exchange="SH",
                name="沪深300ETF",
                return_basis="price",
                price_precision=3,
                bar_symbol=code,
                vendor_api="eastmoney",
                vendor_symbol=code,
                is_active=True,
                is_searchable=True,
                benchmark_eligible=True,
                last_seen_at=datetime(2026, 12, 19, tzinfo=UTC),
                source="akshare",
                catalog_version="test",
                pulled_at=datetime(2026, 12, 19, tzinfo=UTC),
            )
        )
        await session.commit()


async def _delete_etf(engine: AsyncEngine, code: str = "510300") -> None:
    async with engine.begin() as conn:
        await conn.execute(delete(Instrument).where(Instrument.instrument_id == f"etf:{code}"))


async def test_search_empty_catalog_is_degraded(client: httpx.AsyncClient, user: object) -> None:
    # 测试库未跑 sync-instruments：目录缺失 → 显式 degraded，而不是 500。
    resp = await client.get(_SEARCH, headers=user.headers)  # type: ignore[attr-defined]
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["items"] == []
    assert body["status"] == "catalog_missing"
    assert body["degraded"] is True


async def test_search_finds_inserted_etf(
    client: httpx.AsyncClient, user: object, owner_engine: AsyncEngine
) -> None:
    await _insert_etf(owner_engine)
    try:
        resp = await client.get(
            _SEARCH,
            headers=user.headers,  # type: ignore[attr-defined]
            params={"q": "510300"},
        )
        assert resp.status_code == 200, resp.text
        items = resp.json()["items"]
        assert items and items[0]["instrument_id"] == "etf:510300"
        assert items[0]["kind"] == "etf"
    finally:
        await _delete_etf(owner_engine)


async def test_put_unknown_benchmark_returns_422(client: httpx.AsyncClient, user: object) -> None:
    resp = await client.put(
        _BENCHMARK,
        headers={**user.headers, "If-Match": 'W/"1"'},  # type: ignore[attr-defined]
        json={"benchmark_id": "stock:999999", "window": 200},
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "UNKNOWN_BENCHMARK"


async def test_put_legacy_alias_persists_user_source(
    client: httpx.AsyncClient, user: object
) -> None:
    resp = await client.put(
        _BENCHMARK,
        headers={**user.headers, "If-Match": 'W/"1"'},  # type: ignore[attr-defined]
        json={"benchmark_id": "hs300_tr", "window": 200},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["benchmark"]["benchmark_id"] == "hs300_tr"
    assert body["benchmark"]["source"] == "user"

    read = await client.get(
        f"{_SETTINGS}?benchmark_window=200",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    assert read.status_code == 200, read.text
    assert read.json()["benchmark"]["source"] == "user"


async def test_put_null_restores_default_and_chart_follows(
    client: httpx.AsyncClient, user: object
) -> None:
    """AC-18：设置用户基准 → `benchmark_id=null` 恢复默认（source=default）。"""
    first = await client.put(
        _BENCHMARK,
        headers={**user.headers, "If-Match": 'W/"1"'},  # type: ignore[attr-defined]
        json={"benchmark_id": "hs300_tr", "window": 200},
    )
    assert first.status_code == 200, first.text
    assert first.json()["benchmark"]["source"] == "user"

    restored = await client.put(
        _BENCHMARK,
        headers={**user.headers, "If-Match": 'W/"2"'},  # type: ignore[attr-defined]
        json={"benchmark_id": None, "window": 200},
    )
    assert restored.status_code == 200, restored.text
    body = restored.json()
    assert body["benchmark"]["benchmark_id"] == "hs300_tr"
    assert body["benchmark"]["source"] == "default"

    chart = await client.get(
        f"{API_PREFIX}/assets/chart",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    assert chart.status_code == 200, chart.text
    assert chart.json()["benchmark"]["instrument_id"] == "hs300_tr"
    assert chart.json()["benchmark"]["source"] == "default"


async def test_put_requires_if_match(client: httpx.AsyncClient, user: object) -> None:
    resp = await client.put(
        _BENCHMARK,
        headers=user.headers,  # type: ignore[attr-defined]
        json={"benchmark_id": "hs300_tr", "window": 200},
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "VALIDATION_ERROR"


async def test_put_version_conflict_returns_409(client: httpx.AsyncClient, user: object) -> None:
    first = await client.put(
        _BENCHMARK,
        headers={**user.headers, "If-Match": 'W/"1"'},  # type: ignore[attr-defined]
        json={"benchmark_id": "hs300_tr", "window": 200},
    )
    assert first.status_code == 200, first.text
    stale = await client.put(
        _BENCHMARK,
        headers={**user.headers, "If-Match": 'W/"1"'},  # type: ignore[attr-defined]
        json={"benchmark_id": "hs300_tr", "window": 200},
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["code"] == "VERSION_CONFLICT"


async def test_put_reset_writes_audit(
    client: httpx.AsyncClient, user: object, owner_engine: AsyncEngine
) -> None:
    resp = await client.put(
        _BENCHMARK,
        headers={**user.headers, "If-Match": 'W/"1"'},  # type: ignore[attr-defined]
        json={"benchmark_id": None, "window": 200},
    )
    assert resp.status_code == 200, resp.text
    async with owner_engine.connect() as conn:
        count = (
            await conn.execute(
                text(
                    "select count(*) from platform.audit_log "
                    "where actor_id = :uid and action = 'settings.benchmark.reset'"
                ),
                {"uid": user.user_id},  # type: ignore[attr-defined]
            )
        ).scalar_one()
    assert count >= 1


async def _set_stored_benchmark(
    engine: AsyncEngine, *, user_id: uuid.UUID, benchmark_id: str, source: str = "user"
) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        session.add(
            UserSetting(benchmark_id=benchmark_id, user_id=user_id, benchmark_source=source)
        )
        await session.commit()


async def test_nav_follows_user_benchmark_without_silent_fallback(
    client: httpx.AsyncClient, user: object, owner_engine: AsyncEngine
) -> None:
    """存储的 not_found 基准：/nav 回显该 id 且 status=not_found，绝不静默回退 hs300_tr。"""
    await _set_stored_benchmark(
        owner_engine,
        user_id=user.user_id,
        benchmark_id="stock:999999",  # type: ignore[attr-defined]
    )
    resp = await client.get(
        _NAV,
        headers=user.headers,  # type: ignore[attr-defined]
        params={"period": "2026-06"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["benchmark_id"] == "stock:999999"
    assert body["benchmark_status"] == "not_found"
    assert body["status"] in {"degraded", "blocked"}


async def test_nav_explicit_unknown_benchmark_is_422(
    client: httpx.AsyncClient, user: object
) -> None:
    resp = await client.get(
        _NAV,
        headers=user.headers,  # type: ignore[attr-defined]
        params={"period": "2026-06", "benchmark": "stock:999999"},
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "UNKNOWN_BENCHMARK"
