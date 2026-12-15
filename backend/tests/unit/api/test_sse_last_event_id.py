"""SSE 续传游标解析（API-063 / API-129 共用，2026-12-15 缺陷修复）。

前端与验收用例按 HTTP header 发送 `Last-Event-ID`；旧实现只读同名 query，
导致续传从 0 重放，且非法值不会在建立流之前被拒绝（流挂住）。
"""

from __future__ import annotations

import pytest
from stock_api.routing import parse_last_event_id
from stock_contracts.errors import ApiError, ErrorCode

pytestmark = pytest.mark.no_db


def test_header_takes_precedence_over_query() -> None:
    assert parse_last_event_id("7", "3") == 7


def test_query_is_compatible_fallback() -> None:
    assert parse_last_event_id(None, "3") == 3
    assert parse_last_event_id("", "3") == 3


def test_missing_or_empty_starts_from_zero() -> None:
    assert parse_last_event_id(None, None) == 0
    assert parse_last_event_id("", "") == 0


@pytest.mark.parametrize("bad", ["abc", "1.5", "-1", "  "])
def test_invalid_value_raises_400_before_stream(bad: str) -> None:
    with pytest.raises(ApiError) as exc:
        parse_last_event_id(bad, None)
    assert exc.value.code is ErrorCode.INVALID_CURSOR
    assert exc.value.http_status == 400
