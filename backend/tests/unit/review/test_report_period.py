"""`load_report` 期间解析（纯函数，无 I/O）。"""

from __future__ import annotations

from datetime import date

from stock_review.application.chat.reports import resolve_report_period


def test_monthly_relative_periods() -> None:
    today = date(2026, 12, 13)
    assert resolve_report_period("monthly", "last_month", today) == "2026-11"
    assert resolve_report_period("monthly", "latest", today) == "2026-11"
    assert resolve_report_period("monthly", "2026-03", today) == "2026-03"


def test_monthly_cross_year_boundary() -> None:
    assert resolve_report_period("monthly", "last_month", date(2026, 1, 5)) == "2025-12"


def test_annual_relative_periods() -> None:
    today = date(2026, 12, 13)
    assert resolve_report_period("annual", "prev_year", today) == "2025"
    assert resolve_report_period("annual", "latest", today) == "2025"
    assert resolve_report_period("annual", "2024", today) == "2024"


def test_invalid_or_mismatched_periods() -> None:
    today = date(2026, 12, 13)
    assert resolve_report_period("monthly", "2026-13", today) is None
    assert resolve_report_period("monthly", "not-a-period", today) is None
    assert resolve_report_period("monthly", "prev_year", today) is None
    assert resolve_report_period("annual", "last_month", today) is None
    assert resolve_report_period("annual", "26", today) is None
