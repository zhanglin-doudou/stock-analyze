"""API-128 自动报告状态 + `report_auto` 偏好（TR-11.3）。"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.models import UserSetting

pytestmark = [pytest.mark.api]


@pytest_asyncio.fixture
async def app_db(settings: Settings) -> AsyncIterator[Database]:
    db = Database(settings, role="app")
    try:
        yield db
    finally:
        await db.dispose()


async def test_report_auto_status_defaults(
    client: httpx.AsyncClient, api_prefix: str, user: object
) -> None:
    resp = await client.get(f"{api_prefix}/reports/auto/status", headers=user.headers)  # type: ignore[attr-defined]
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["enabled"] == {"monthly_enabled": False, "annual_enabled": False}
    assert len(body["next_triggers"]) == 2
    assert {item["type"] for item in body["next_triggers"]} == {"monthly", "annual"}
    assert body["last_missed"] is None


async def test_report_auto_preference_roundtrip(
    client: httpx.AsyncClient,
    api_prefix: str,
    user: object,
    app_db: Database,
) -> None:
    current = await client.get(f"{api_prefix}/settings", headers=user.headers)  # type: ignore[attr-defined]
    assert current.status_code == 200
    etag = current.headers["ETag"]

    patched = await client.patch(
        f"{api_prefix}/settings",
        json={"report_auto": {"monthly_enabled": True}},
        headers={**user.headers, "If-Match": etag},  # type: ignore[attr-defined]
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["report_auto"] == {
        "monthly_enabled": True,
        "annual_enabled": False,
    }

    status = await client.get(f"{api_prefix}/reports/auto/status", headers=user.headers)  # type: ignore[attr-defined]
    assert status.status_code == 200
    assert status.json()["enabled"]["monthly_enabled"] is True

    async with app_db.tenant_tx(user.user_id) as session:  # type: ignore[attr-defined]
        stored = await session.scalar(
            select(UserSetting.report_auto_prefs).where(
                UserSetting.user_id == user.user_id  # type: ignore[attr-defined]
            )
        )
    assert stored == {"monthly_enabled": True}


async def test_report_auto_status_admin_forbidden(
    client: httpx.AsyncClient, api_prefix: str, admin: object
) -> None:
    resp = await client.get(f"{api_prefix}/reports/auto/status", headers=admin.headers)  # type: ignore[attr-defined]
    assert resp.status_code == 403
    assert resp.json()["code"] == "ADMIN_CANNOT_READ_TRADES"


async def test_report_auto_preference_rejects_non_bool(
    client: httpx.AsyncClient, api_prefix: str, user: object
) -> None:
    current = await client.get(f"{api_prefix}/settings", headers=user.headers)  # type: ignore[attr-defined]
    patched = await client.patch(
        f"{api_prefix}/settings",
        json={"report_auto": {"monthly_enabled": "maybe"}},
        headers={**user.headers, "If-Match": current.headers["ETag"]},  # type: ignore[attr-defined]
    )
    assert patched.status_code == 422
