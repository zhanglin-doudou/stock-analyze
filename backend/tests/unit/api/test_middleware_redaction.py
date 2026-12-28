"""分享 token 日志脱敏（NFR-1，2026-12-18）：路径里的 token 不进日志/指标。"""

from __future__ import annotations

import pytest
from stock_api.middlewares import _log_route

pytestmark = pytest.mark.no_db


def test_share_token_path_is_redacted() -> None:
    token = "shr_" + "A" * 43
    scope = {"path": f"/api/v1/shares/{token}"}
    route = _log_route(scope)
    assert token not in route
    assert route == "/api/v1/shares/<redacted>"


def test_persona_share_token_path_is_redacted() -> None:
    token = "shr_" + "B" * 43
    scope = {"path": f"/api/v1/persona-shares/{token}"}
    route = _log_route(scope)
    assert token not in route
    assert route == "/api/v1/persona-shares/<redacted>"


def test_matched_route_template_wins() -> None:
    class _Route:
        path = "/api/v1/shares/{share_token}"

    scope = {"path": "/api/v1/shares/shr_secret", "route": _Route()}
    assert _log_route(scope) == "/api/v1/shares/{share_token}"


def test_other_paths_unchanged() -> None:
    assert _log_route({"path": "/api/v1/reports/rpt_1/share"}) == "/api/v1/reports/rpt_1/share"
