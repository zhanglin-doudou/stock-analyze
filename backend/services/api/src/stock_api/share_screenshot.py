"""分享页 Playwright 截图（API-172，2026-12-28）。

安全约束：
- 仅允许截图 `PUBLIC_WEB_BASE_URL` 同源的**分享页**（`/s/<token>` 或
  `/s?token=...&type=persona`），防止把接口当任意 URL 的 SSRF / 内网探测器；
  URL 会被规范化为最简形式后再交给浏览器。
- 接口本身要求登录 + write scope（见 `routers/shares.py`），不暴露给匿名访问。

资源约束：
- 进程内懒启动单个 Chromium（只在首次真正截图时 import playwright，避免未装浏览器的
  测试环境导入失败）；`asyncio.Semaphore` 限制并发截图数，排队超过等待上限快速失败
  （429 RATE_LIMITED），避免请求无限挂起。
- 客户端断开/任务取消时，在排队前后与渲染关键节点检查取消，并释放信号量/关闭上下文。
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import re
from collections.abc import Awaitable, Callable
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

from stock_contracts.errors import ApiError, ErrorCode
from stock_platform.obs import get_logger

log = get_logger("stock_api.share_screenshot")

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_REPORT_PATH_RE = re.compile(r"^/s/([A-Za-z0-9_-]{1,64})/?$")
_MAX_URL_LENGTH = 2048
_DESKTOP_VIEWPORT = {"width": 1200, "height": 900}
# 移动端按 440 CSS 像素设备宽度排版（2x 输出 880px 宽）。
_MOBILE_VIEWPORT = {"width": 440, "height": 956}
# 2x 设备像素比（桌面输出 2400px 宽），提升文字/图表清晰度。
_DEVICE_SCALE_FACTOR = 2
_HIDE_SCREENSHOT_CHROME = "[data-screenshot-hide]{display:none!important}"

CancelCheck = Callable[[], Awaitable[bool]]


class ScreenshotCancelledError(Exception):
    """截图请求在排队或渲染前已取消（如客户端断开）；不映射为 API 错误。"""


def _origin(parts: Any) -> tuple[str, str, int]:
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("invalid port") from exc
    if port is None:
        port = 443 if scheme == "https" else 80
    return scheme, host, port


def canonical_share_screenshot_url(url: str, public_web_base_url: str) -> str:
    """校验并规范化截图目标：同源 + 仅分享页；不合法抛 422 VALIDATION_ERROR。"""
    raw = (url or "").strip()
    if not raw or len(raw) > _MAX_URL_LENGTH:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail="url 必须是有效的分享链接")

    base = public_web_base_url.rstrip("/")
    try:
        target = urlsplit(raw)
        base_parts = urlsplit(base)
        if target.scheme.lower() not in ("http", "https"):
            raise ValueError("scheme")
        if not target.hostname or target.username or target.password:
            raise ValueError("authority")
        if _origin(target) != _origin(base_parts):
            raise ValueError("origin")
    except ValueError:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="url 必须是本站分享链接",
        ) from None

    if target.path == "/s":
        pairs = parse_qs(target.query, keep_blank_values=True)
        if set(pairs) != {"token", "type"}:
            raise ApiError(ErrorCode.VALIDATION_ERROR, detail="url 必须是本站分享链接")
        token_values = pairs.get("token") or []
        type_values = pairs.get("type") or []
        if len(token_values) != 1 or len(type_values) != 1 or type_values[0] != "persona":
            raise ApiError(ErrorCode.VALIDATION_ERROR, detail="url 必须是本站分享链接")
        token = token_values[0]
        if not _TOKEN_RE.match(token):
            raise ApiError(ErrorCode.VALIDATION_ERROR, detail="url 必须是本站分享链接")
        return f"{base}/s?token={token}&type=persona"

    matched = _REPORT_PATH_RE.match(target.path)
    if matched is not None and not target.query:
        return f"{base}/s/{matched.group(1)}"

    raise ApiError(ErrorCode.VALIDATION_ERROR, detail="url 必须是本站分享链接")


class ShareScreenshotService:
    """懒启动 Chromium + 信号量限制并发 + 排队超时；失败统一映射 `SCREENSHOT_FAILED`(502)。"""

    def __init__(
        self,
        timeout_seconds: float = 20.0,
        *,
        max_concurrency: int = 1,
        wait_timeout_seconds: float = 10.0,
    ) -> None:
        self._timeout_seconds = max(timeout_seconds, 1.0)
        self._wait_timeout_seconds = max(float(wait_timeout_seconds), 0.1)
        self._semaphore = asyncio.Semaphore(max(int(max_concurrency), 1))
        self._browser_lock = asyncio.Lock()
        self._playwright: Any = None
        self._browser: Any = None

    @staticmethod
    async def _raise_if_cancelled(is_cancelled: CancelCheck | None) -> None:
        if is_cancelled is not None and await is_cancelled():
            raise ScreenshotCancelledError()

    async def capture(
        self,
        url: str,
        *,
        device: Literal["desktop", "mobile"] = "desktop",
        is_cancelled: CancelCheck | None = None,
    ) -> bytes:
        """对已校验的分享页截图（PNG，整页）；移动端按 440 设备宽度生成。"""
        viewport = _MOBILE_VIEWPORT if device == "mobile" else _DESKTOP_VIEWPORT
        await self._raise_if_cancelled(is_cancelled)
        try:
            await asyncio.wait_for(self._semaphore.acquire(), timeout=self._wait_timeout_seconds)
        except TimeoutError:
            log.warning("share_screenshot.busy", wait_timeout_seconds=self._wait_timeout_seconds)
            raise ApiError(
                ErrorCode.RATE_LIMITED,
                detail="截图请求排队过久，请稍后重试",
                headers={"Retry-After": str(max(1, math.ceil(self._wait_timeout_seconds)))},
            ) from None
        try:
            await self._raise_if_cancelled(is_cancelled)
            return await self._render(url, viewport=viewport, is_cancelled=is_cancelled)
        finally:
            self._semaphore.release()

    async def _render(
        self,
        url: str,
        *,
        viewport: dict[str, int],
        is_cancelled: CancelCheck | None,
    ) -> bytes:
        context: Any = None
        try:
            browser = await self._ensure_browser()
            await self._raise_if_cancelled(is_cancelled)
            context = await browser.new_context(
                viewport=dict(viewport),
                device_scale_factor=_DEVICE_SCALE_FACTOR,
            )
            page = await context.new_page()
            timeout_ms = int(self._timeout_seconds * 1000)
            page.set_default_timeout(timeout_ms)
            await page.goto(url, wait_until="networkidle", timeout=timeout_ms)
            # 分享数据由前端异步加载；networkidle 已覆盖首屏接口，这里再等字体就绪。
            with contextlib.suppress(Exception):
                await page.evaluate(
                    "document.fonts && document.fonts.ready"
                    " ? document.fonts.ready.then(() => true) : true"
                )
            await self._raise_if_cancelled(is_cancelled)
            # 隐藏带 data-screenshot-hide 标记的截图控件，避免截图里出现操作入口。
            await page.add_style_tag(content=_HIDE_SCREENSHOT_CHROME)
            png = await page.screenshot(full_page=True, type="png")
            return bytes(png)
        except (ApiError, ScreenshotCancelledError, asyncio.CancelledError):
            raise
        except Exception as exc:
            log.warning("share_screenshot.failed", error=str(exc))
            raise ApiError(ErrorCode.SCREENSHOT_FAILED) from None
        finally:
            if context is not None:
                with contextlib.suppress(Exception):
                    await context.close()

    async def _ensure_browser(self) -> Any:
        async with self._browser_lock:
            if self._browser is not None and self._browser.is_connected():
                return self._browser
            from playwright.async_api import async_playwright

            if self._playwright is None:
                self._playwright = await async_playwright().start()
            try:
                # headless shell 在部分环境走 SwiftShader 截图会挂起，禁用软件光栅化后稳定返回。
                self._browser = await self._playwright.chromium.launch(
                    headless=True,
                    args=[
                        "--no-sandbox",
                        "--disable-dev-shm-usage",
                        "--disable-software-rasterizer",
                    ],
                )
            except Exception:
                with contextlib.suppress(Exception):
                    await self._playwright.stop()
                self._playwright = None
                self._browser = None
                raise
            return self._browser

    async def aclose(self) -> None:
        """优雅关闭浏览器（应用 lifespan 退出时调用）。"""
        async with self._browser_lock:
            if self._browser is not None:
                with contextlib.suppress(Exception):
                    await self._browser.close()
                self._browser = None
            if self._playwright is not None:
                with contextlib.suppress(Exception):
                    await self._playwright.stop()
                self._playwright = None


__all__ = [
    "ScreenshotCancelledError",
    "ShareScreenshotService",
    "canonical_share_screenshot_url",
]
