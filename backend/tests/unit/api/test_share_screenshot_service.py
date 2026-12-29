"""ShareScreenshotService 资源约束单元测试（API-172，2026-12-29）。"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from stock_api.share_screenshot import ScreenshotCancelledError, ShareScreenshotService
from stock_contracts.errors import ApiError, ErrorCode

pytestmark = pytest.mark.no_db


def _service(
    *,
    max_concurrency: int = 1,
    wait_timeout_seconds: float = 0.05,
) -> ShareScreenshotService:
    return ShareScreenshotService(
        timeout_seconds=5.0,
        max_concurrency=max_concurrency,
        wait_timeout_seconds=wait_timeout_seconds,
    )


class _FakePage:
    def __init__(self) -> None:
        self.screenshot_called = False

    def set_default_timeout(self, timeout_ms: int) -> None:
        pass

    async def goto(self, url: str, *, wait_until: str, timeout: int) -> None:
        pass

    async def evaluate(self, script: str) -> Any:
        return True

    async def add_style_tag(self, *, content: str) -> None:
        pass

    async def screenshot(self, *, full_page: bool, **kwargs: Any) -> bytes:
        self.screenshot_called = True
        return b"png"


class _FailingPage(_FakePage):
    async def goto(self, url: str, *, wait_until: str, timeout: int) -> None:
        raise RuntimeError("boom")


class _FakeContext:
    def __init__(self) -> None:
        self.page: _FakePage = _FakePage()
        self.closed = False

    async def new_page(self) -> _FakePage:
        return self.page

    async def close(self) -> None:
        self.closed = True


class _FakeBrowser:
    def __init__(self, context: _FakeContext) -> None:
        self.context = context

    async def new_context(self, **kwargs: Any) -> _FakeContext:
        return self.context


async def test_capture_fails_fast_when_semaphore_wait_times_out() -> None:
    service = _service(max_concurrency=1, wait_timeout_seconds=0.05)
    gate = asyncio.Event()
    entered = asyncio.Event()
    calls: list[str] = []

    async def fake_render(url: str, *, viewport: dict[str, int], is_cancelled: Any) -> bytes:
        calls.append(url)
        entered.set()
        await gate.wait()
        return b"png"

    service._render = fake_render  # type: ignore[method-assign]
    first = asyncio.create_task(service.capture("https://web.example/s/shr_a"))
    await entered.wait()
    with pytest.raises(ApiError) as exc_info:
        await service.capture("https://web.example/s/shr_b")
    assert exc_info.value.code == ErrorCode.RATE_LIMITED
    assert int(exc_info.value.headers["Retry-After"]) >= 1
    assert calls == ["https://web.example/s/shr_a"]

    gate.set()
    assert await first == b"png"
    assert await service.capture("https://web.example/s/shr_c") == b"png"


async def test_capture_limits_concurrency_by_semaphore() -> None:
    service = _service(max_concurrency=2, wait_timeout_seconds=1.0)
    gate = asyncio.Event()
    two_running = asyncio.Event()
    active = 0
    peak = 0

    async def fake_render(url: str, *, viewport: dict[str, int], is_cancelled: Any) -> bytes:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        if active == 2:
            two_running.set()
        try:
            await gate.wait()
            return b"png"
        finally:
            active -= 1

    service._render = fake_render  # type: ignore[method-assign]
    tasks = [
        asyncio.create_task(service.capture(f"https://web.example/s/shr_{i}")) for i in range(3)
    ]
    await asyncio.wait_for(two_running.wait(), timeout=1)
    await asyncio.sleep(0)
    assert peak == 2
    assert active == 2

    gate.set()
    assert await asyncio.gather(*tasks) == [b"png", b"png", b"png"]
    assert peak == 2


async def test_capture_cancel_check_releases_semaphore() -> None:
    service = _service(max_concurrency=1, wait_timeout_seconds=0.05)
    calls: list[str] = []

    async def fake_render(url: str, *, viewport: dict[str, int], is_cancelled: Any) -> bytes:
        calls.append(url)
        return b"png"

    service._render = fake_render  # type: ignore[method-assign]

    async def always_cancelled() -> bool:
        return True

    with pytest.raises(ScreenshotCancelledError):
        await service.capture("https://web.example/s/shr_a", is_cancelled=always_cancelled)
    assert calls == []

    checks = 0

    async def cancelled_after_acquire() -> bool:
        nonlocal checks
        checks += 1
        return checks > 1

    with pytest.raises(ScreenshotCancelledError):
        await service.capture("https://web.example/s/shr_b", is_cancelled=cancelled_after_acquire)
    assert calls == []
    assert checks == 2

    assert await service.capture("https://web.example/s/shr_c") == b"png"
    assert calls == ["https://web.example/s/shr_c"]


async def test_render_checks_cancel_before_screenshot_and_closes_context() -> None:
    service = _service()
    context = _FakeContext()
    browser = _FakeBrowser(context)

    async def fake_ensure_browser() -> _FakeBrowser:
        return browser

    service._ensure_browser = fake_ensure_browser  # type: ignore[method-assign]
    checks = 0

    async def cancel_before_screenshot() -> bool:
        nonlocal checks
        checks += 1
        return checks >= 4

    with pytest.raises(ScreenshotCancelledError):
        await service.capture("https://web.example/s/shr_a", is_cancelled=cancel_before_screenshot)
    assert checks == 4
    assert context.page.screenshot_called is False
    assert context.closed is True


async def test_render_failure_maps_to_502_and_releases_semaphore() -> None:
    service = _service(max_concurrency=1, wait_timeout_seconds=0.05)
    failing_context = _FakeContext()
    failing_context.page = _FailingPage()
    browser = _FakeBrowser(failing_context)

    async def fake_ensure_browser() -> _FakeBrowser:
        return browser

    service._ensure_browser = fake_ensure_browser  # type: ignore[method-assign]
    with pytest.raises(ApiError) as exc_info:
        await service.capture("https://web.example/s/shr_a")
    assert exc_info.value.code == ErrorCode.SCREENSHOT_FAILED
    assert failing_context.closed is True

    ok_context = _FakeContext()
    browser.context = ok_context
    assert await service.capture("https://web.example/s/shr_b") == b"png"
    assert ok_context.page.screenshot_called is True
