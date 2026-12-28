"""统一 period token 纯函数与画像期间分类单测（设计 §8.1/§8.2）。"""

from __future__ import annotations

from datetime import date

import pytest
from stock_contracts.errors import ApiError, ErrorCode
from stock_contracts.periods import (
    CUSTOM_MAX_DAYS,
    parse_period_token,
    period_token_for,
)
from stock_contracts.strategy_eval import classify_period as classify_eval_period
from stock_contracts.strategy_persona import classify_persona_period

pytestmark = pytest.mark.no_db

TODAY = date(2026, 12, 28)


def test_parse_year() -> None:
    result = parse_period_token("2026", today=TODAY)
    assert result.kind == "year"
    assert result.label == "2026"
    assert result.start == date(2026, 1, 1)
    assert result.end == date(2026, 12, 31)
    assert parse_period_token(" 2025 ", today=TODAY).label == "2025"


def test_parse_half_year() -> None:
    h1 = parse_period_token("2026-H1", today=TODAY)
    assert (h1.kind, h1.label) == ("half", "2026-H1")
    assert (h1.start, h1.end) == (date(2026, 1, 1), date(2026, 6, 30))
    h2 = parse_period_token("2026-H2", today=TODAY)
    assert (h2.kind, h2.label) == ("half", "2026-H2")
    assert (h2.start, h2.end) == (date(2026, 7, 1), date(2026, 12, 31))


def test_parse_month() -> None:
    result = parse_period_token("2026-02", today=TODAY)
    assert (result.kind, result.label) == ("month", "2026-02")
    assert (result.start, result.end) == (date(2026, 2, 1), date(2026, 2, 28))
    leap = parse_period_token("2024-02", today=date(2025, 1, 1))
    assert leap.end == date(2024, 2, 29)
    dec = parse_period_token("2025-12", today=TODAY)
    assert dec.end == date(2025, 12, 31)


def test_parse_custom_range() -> None:
    result = parse_period_token("2026-01-01..2026-06-30", today=TODAY)
    assert (result.kind, result.label) == ("custom", "2026-01-01..2026-06-30")
    assert (result.start, result.end) == (date(2026, 1, 1), date(2026, 6, 30))
    # 兼容旧行为：两侧空白归一
    spaced = parse_period_token(" 2026-01-01 .. 2026-06-30 ", today=TODAY)
    assert spaced.label == "2026-01-01..2026-06-30"
    # 单日
    one_day = parse_period_token("2026-06-01..2026-06-01", today=TODAY)
    assert one_day.start == one_day.end == date(2026, 6, 1)
    # 恰 366 天允许
    limit = parse_period_token("2025-01-01..2026-01-01", today=TODAY)
    assert (limit.end - limit.start).days + 1 == CUSTOM_MAX_DAYS == 366


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "abc",
        "2026/01",
        "26",
        "2026-13",
        "2026-00",
        "2026-H3",
        "2026-h1",
        "2026-H1-01",
        "2026-1-1..2026-06-30",
        "2026-06-30..2026-01-01",
        "2026-01-01..2026-01-01..2026-01-02",
        "2026-01-01..2027-01-02",  # 367 天
        "2027-01-01..2027-01-02",  # 未来起点
        "1969",
        "1969-01",
        "1969-H1",
        "2027",
        "2027-H1",
        "2027-01",
        "2026-12-29..2026-12-30",
    ],
)
def test_invalid_tokens(raw: str) -> None:
    with pytest.raises(ApiError) as exc:
        parse_period_token(raw, today=TODAY)
    assert exc.value.code is ErrorCode.INVALID_PERIOD


def test_future_half_uses_month_start_boundary() -> None:
    # 今天 2026-03-15：2026-H2 起点 07-01 晚于当月首日 03-01 → 非法
    with pytest.raises(ApiError) as exc:
        parse_period_token("2026-H2", today=date(2026, 3, 15))
    assert exc.value.code is ErrorCode.INVALID_PERIOD
    # 2026-H1 起点 01-01 ≤ 03-01 → 合法
    assert parse_period_token("2026-H1", today=date(2026, 3, 15)).kind == "half"
    # 今天 2026-07-01：2026-H2 起点 07-01 = 当月首日 → 合法
    assert parse_period_token("2026-H2", today=date(2026, 7, 1)).label == "2026-H2"


def test_period_token_for_natural_tokens() -> None:
    assert period_token_for(date(2026, 1, 1), date(2026, 12, 31)) == "2026"
    assert period_token_for(date(2026, 1, 1), date(2026, 6, 30)) == "2026-H1"
    assert period_token_for(date(2026, 7, 1), date(2026, 12, 31)) == "2026-H2"
    assert period_token_for(date(2026, 4, 1), date(2026, 4, 30)) == "2026-04"
    assert period_token_for(date(2024, 2, 1), date(2024, 2, 29)) == "2024-02"
    assert period_token_for(date(2026, 3, 1), date(2026, 6, 30)) == ("2026-03-01..2026-06-30")
    assert period_token_for(date(2025, 12, 15), date(2026, 1, 15)) == ("2025-12-15..2026-01-15")
    assert period_token_for(date(2026, 1, 2), date(2026, 12, 31)) == ("2026-01-02..2026-12-31")
    with pytest.raises(ValueError):
        period_token_for(date(2026, 2, 1), date(2026, 1, 1))


def test_period_token_for_round_trips() -> None:
    for token in ("2026", "2026-H1", "2026-H2", "2026-04"):
        parsed = parse_period_token(token, today=TODAY)
        assert period_token_for(parsed.start, parsed.end) == token


def test_classify_persona_period() -> None:
    assert classify_persona_period(date(2026, 1, 1), date(2026, 12, 31)) == "year"
    assert classify_persona_period(date(2026, 1, 1), date(2026, 6, 30)) == "half"
    assert classify_persona_period(date(2026, 7, 1), date(2026, 12, 31)) == "half"
    # 月/季（遗留）/跨年/非自然端点 → custom
    assert classify_persona_period(date(2026, 1, 1), date(2026, 1, 31)) == "custom"
    assert classify_persona_period(date(2026, 1, 1), date(2026, 3, 31)) == "custom"
    assert classify_persona_period(date(2025, 7, 1), date(2026, 6, 30)) == "custom"
    assert classify_persona_period(date(2026, 1, 2), date(2026, 6, 30)) == "custom"
    with pytest.raises(ValueError):
        classify_persona_period(date(2026, 6, 1), date(2026, 5, 1))


def test_eval_period_classification_unchanged() -> None:
    """评估分类保持 month/quarter/year/custom 语义，不受画像分类影响。"""
    assert classify_eval_period(date(2026, 1, 1), date(2026, 1, 31)) == "month"
    assert classify_eval_period(date(2026, 1, 1), date(2026, 3, 31)) == "quarter"
    assert classify_eval_period(date(2026, 1, 1), date(2026, 6, 30)) == "custom"
    assert classify_eval_period(date(2026, 1, 1), date(2026, 12, 31)) == "year"
