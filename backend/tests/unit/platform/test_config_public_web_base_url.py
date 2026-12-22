"""分享链接基址解析：PUBLIC_WEB_BASE_URL → STOCK_PUBLIC_URL → 本地 dev server。"""

from __future__ import annotations

import pytest
from stock_platform.config import Settings

pytestmark = pytest.mark.no_db

LOCAL_DEV_BASE = "http://localhost:5173"


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {"STOCK_ENV": "local"}
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def test_falls_back_to_stock_public_url() -> None:
    settings = _settings(STOCK_PUBLIC_URL="https://www.xingst.site")
    assert settings.public_web_base_url == "https://www.xingst.site"


def test_explicit_public_web_base_url_wins() -> None:
    settings = _settings(
        PUBLIC_WEB_BASE_URL="https://share.example.com",
        STOCK_PUBLIC_URL="https://www.xingst.site",
    )
    assert settings.public_web_base_url == "https://share.example.com"


def test_trailing_slash_stripped() -> None:
    settings = _settings(STOCK_PUBLIC_URL="https://www.xingst.site/")
    assert settings.public_web_base_url == "https://www.xingst.site"


def test_blank_both_uses_local_dev_server() -> None:
    settings = _settings(PUBLIC_WEB_BASE_URL="", STOCK_PUBLIC_URL="")
    assert settings.public_web_base_url == LOCAL_DEV_BASE
