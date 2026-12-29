"""API-172 分享页截图（Playwright）验收：认证/白名单防 SSRF/PNG 响应/失败映射。"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from stock_api.share_screenshot import ScreenshotCancelledError
from stock_contracts.errors import ApiError, ErrorCode

pytestmark = pytest.mark.api

_API = "/api/v1"
PNG = b"\x89PNG\r\n\x1a\nfake-screenshot-bytes"


class FakeScreenshot:
    def __init__(self, *, png: bytes = PNG, error: BaseException | None = None) -> None:
        self.png = png
        self.error = error
        self.calls: list[tuple[str, str]] = []

    async def capture(
        self, url: str, *, device: str = "desktop", is_cancelled: Any = None
    ) -> bytes:
        self.calls.append((url, device))
        if self.error is not None:
            raise self.error
        return self.png


def _use(app: Any, fake: FakeScreenshot) -> FakeScreenshot:
    app.state.sa.share_screenshot = fake
    return fake


def _post(
    client: httpx.AsyncClient, headers: dict[str, str], url: str, device: str | None = None
) -> Any:
    body: dict[str, str] = {"url": url}
    if device is not None:
        body["device"] = device
    return client.post(f"{_API}/shares/screenshot", json=body, headers=headers)


async def test_screenshot_happy_report_and_persona(
    client: httpx.AsyncClient,
    app: Any,
    user: Any,
    settings: Any,
) -> None:
    fake = _use(app, FakeScreenshot())
    base = settings.public_web_base_url

    report = await _post(client, user.headers, f"{base}/s/shr_report_123/")
    assert report.status_code == 200, report.text
    assert report.headers["content-type"] == "image/png"
    assert report.headers["cache-control"] == "private, no-store"
    assert report.headers["x-content-type-options"] == "nosniff"
    assert report.content == PNG
    assert fake.calls[-1] == (f"{base}/s/shr_report_123", "desktop")

    persona = await _post(client, user.headers, f"{base}/s?token=shr_persona_abc&type=persona")
    assert persona.status_code == 200, persona.text
    assert persona.content == PNG
    assert fake.calls[-1] == (f"{base}/s?token=shr_persona_abc&type=persona", "desktop")

    mobile = await _post(
        client,
        user.headers,
        f"{base}/s?token=shr_persona_abc&type=persona",
        device="mobile",
    )
    assert mobile.status_code == 200, mobile.text
    assert mobile.content == PNG
    assert fake.calls[-1] == (f"{base}/s?token=shr_persona_abc&type=persona", "mobile")


async def test_screenshot_rejects_unknown_device(
    client: httpx.AsyncClient, app: Any, user: Any
) -> None:
    fake = _use(app, FakeScreenshot())
    resp = await _post(
        client,
        user.headers,
        "http://localhost:5173/s?token=shr_persona_abc&type=persona",
        device="tablet",
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "VALIDATION_ERROR"
    assert fake.calls == []


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://evil.example/s/shr_report_123",
        "http://localhost:5173/dashboard",
        "http://localhost:5173/shr_not_share",
        "http://localhost:5173/s/shr_report_123?next=/x",
        "http://localhost:5173/s/shr_report_123/extra",
        "http://localhost:5173/s?token=shr_persona_abc&type=report",
        "http://localhost:5173/s?token=shr_persona_abc&type=persona&extra=1",
        "http://localhost:5173/s?type=persona",
        "http://user:pass@localhost:5173/s/shr_report_123",
        "ftp://localhost:5173/s/shr_report_123",
        "not-a-url",
    ],
)
async def test_screenshot_rejects_non_share_or_cross_origin(
    client: httpx.AsyncClient,
    app: Any,
    user: Any,
    bad_url: str,
) -> None:
    fake = _use(app, FakeScreenshot())
    resp = await _post(client, user.headers, bad_url)
    assert resp.status_code == 422, (bad_url, resp.text)
    assert resp.json()["code"] == "VALIDATION_ERROR"
    assert fake.calls == []


async def test_screenshot_rejects_overlong_url(
    client: httpx.AsyncClient, app: Any, user: Any
) -> None:
    fake = _use(app, FakeScreenshot())
    resp = await _post(client, user.headers, "http://localhost:5173/s/" + "a" * 2100)
    assert resp.status_code == 422
    assert resp.json()["code"] == "VALIDATION_ERROR"
    assert fake.calls == []


async def test_screenshot_failure_maps_to_502(
    client: httpx.AsyncClient, app: Any, user: Any
) -> None:
    _use(app, FakeScreenshot(error=ApiError(ErrorCode.SCREENSHOT_FAILED)))
    failed = await _post(
        client, user.headers, "http://localhost:5173/s?token=shr_persona_abc&type=persona"
    )
    assert failed.status_code == 502
    assert failed.json()["code"] == "SCREENSHOT_FAILED"

    _use(app, FakeScreenshot(error=RuntimeError("boom")))
    crashed = await _post(client, user.headers, "http://localhost:5173/s/shr_report_123")
    assert crashed.status_code == 502
    assert crashed.json()["code"] == "SCREENSHOT_FAILED"


async def test_screenshot_requires_login_and_admin_forbidden(
    client: httpx.AsyncClient, app: Any, admin: Any, user: Any
) -> None:
    fake = _use(app, FakeScreenshot())
    body = {"url": "http://localhost:5173/s?token=shr_persona_abc&type=persona"}

    unauth = await client.post(f"{_API}/shares/screenshot", json=body)
    assert unauth.status_code == 401
    assert unauth.json()["code"] == "TOKEN_EXPIRED"
    assert fake.calls == []

    admin_resp = await client.post(f"{_API}/shares/screenshot", json=body, headers=admin.headers)
    assert admin_resp.status_code == 403
    assert admin_resp.json()["code"] == "ADMIN_CANNOT_READ_TRADES"
    assert fake.calls == []

    # 正常登录用户可访问（回归）
    ok = await client.post(f"{_API}/shares/screenshot", json=body, headers=user.headers)
    assert ok.status_code == 200
    assert fake.calls == [("http://localhost:5173/s?token=shr_persona_abc&type=persona", "desktop")]


async def test_screenshot_user_rate_limited(
    client: httpx.AsyncClient, app: Any, user: Any, settings: Any
) -> None:
    limit = settings.share_screenshot_user_rate_limit
    if limit <= 0:
        pytest.skip("share_screenshot_user_rate_limit disabled")
    fake = _use(app, FakeScreenshot())
    url = f"{settings.public_web_base_url}/s/shr_report_123"
    for _ in range(limit):
        resp = await _post(client, user.headers, url)
        assert resp.status_code == 200, resp.text
    limited = await _post(client, user.headers, url)
    assert limited.status_code == 429
    assert limited.json()["code"] == "RATE_LIMITED"
    assert int(limited.headers["Retry-After"]) >= 1
    assert limited.headers["cache-control"] == "private, no-store"
    assert len(fake.calls) == limit


async def test_screenshot_rate_limit_is_per_user(
    client: httpx.AsyncClient,
    app: Any,
    user: Any,
    settings: Any,
    account_factory: Any,
) -> None:
    limit = settings.share_screenshot_user_rate_limit
    if limit <= 0:
        pytest.skip("share_screenshot_user_rate_limit disabled")
    _use(app, FakeScreenshot())
    url = f"{settings.public_web_base_url}/s?token=shr_persona_abc&type=persona"
    for _ in range(limit):
        assert (await _post(client, user.headers, url)).status_code == 200
    assert (await _post(client, user.headers, url)).status_code == 429

    other = await account_factory()
    resp = await _post(client, other.headers, url)
    assert resp.status_code == 200, resp.text


async def test_screenshot_cancelled_returns_499(
    client: httpx.AsyncClient, app: Any, user: Any, settings: Any
) -> None:
    _use(app, FakeScreenshot(error=ScreenshotCancelledError()))
    resp = await _post(client, user.headers, f"{settings.public_web_base_url}/s/shr_report_123")
    assert resp.status_code == 499
