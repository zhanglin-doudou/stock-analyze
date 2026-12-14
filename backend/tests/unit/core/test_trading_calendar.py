"""交易日历纯函数单测（TR-7.1 / TR-7.2）。"""

from __future__ import annotations

from datetime import date

from stock_core.trading_calendar import (
    last_trading_day_of_month,
    last_trading_day_of_year,
)

_CALENDAR = (
    date(2026, 1, 29),
    date(2026, 1, 30),  # 1/31 是周六，月末非交易日
    date(2026, 2, 2),
)


def test_last_trading_day_of_month_skips_non_trading_month_end() -> None:
    assert last_trading_day_of_month(_CALENDAR, 2026, 1) == date(2026, 1, 30)
    assert last_trading_day_of_month(_CALENDAR, 2026, 2) == date(2026, 2, 2)


def test_last_trading_day_of_month_leap_february() -> None:
    calendar = (date(2024, 2, 28), date(2024, 2, 29), date(2024, 3, 1))
    assert last_trading_day_of_month(calendar, 2024, 2) == date(2024, 2, 29)


def test_last_trading_day_of_year() -> None:
    assert last_trading_day_of_year(_CALENDAR, 2026) == date(2026, 2, 2)


def test_empty_or_missing_period_returns_none() -> None:
    assert last_trading_day_of_month((), 2026, 1) is None
    assert last_trading_day_of_month(_CALENDAR, 2025, 12) is None
    assert last_trading_day_of_year((), 2026) is None
    assert last_trading_day_of_year(_CALENDAR, 2025) is None
