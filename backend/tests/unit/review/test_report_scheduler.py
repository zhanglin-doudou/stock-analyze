"""自动报告调度纯函数（TR-11.1 / TR-11.2 时间窗）单测。

全部使用显式 `now` + 假日历，不依赖数据库/系统时钟。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time

import pytest
from stock_review.application.report_scheduler import (
    ACTION_ENQUEUE,
    ACTION_MISSED,
    AutoReportPlan,
    evaluate_auto_reports,
    parse_trigger_time,
    previous_period,
    upcoming_triggers,
)

pytestmark = [pytest.mark.no_db]

# 2026-05-01 16:31 Asia/Shanghai（UTC+8）。
_NOW_AFTER_TRIGGER = datetime(2026, 5, 1, 8, 31, tzinfo=UTC)


def _monthly(plans: list[AutoReportPlan]) -> AutoReportPlan:
    return next(p for p in plans if p.report_type == "monthly")


def test_previous_period_monthly_and_annual() -> None:
    assert previous_period("monthly", date(2026, 1, 5)).period == "2025-12"
    assert previous_period("monthly", date(2026, 5, 1)).period == "2026-04"
    assert previous_period("annual", date(2026, 1, 1)).period == "2025"
    assert previous_period("annual", date(2026, 12, 31)).period == "2025"


def test_monthly_enqueues_in_grace_window() -> None:
    plan = _monthly(
        evaluate_auto_reports(
            now=_NOW_AFTER_TRIGGER,
            calendar=[date(2026, 4, 30)],
        )
    )
    assert plan.action == ACTION_ENQUEUE
    assert plan.period == "2026-04"
    assert plan.trigger_at.strftime("%Y-%m-%d %H:%M") == "2026-04-30 16:30"


def test_monthly_bars_missing_retries_within_window_then_missed() -> None:
    # 无 4 月日历（bars 未同步）：窗口内不 enqueue 也不记 missed。
    plans = evaluate_auto_reports(now=_NOW_AFTER_TRIGGER, calendar=[])
    assert all(p.report_type != "monthly" for p in plans)

    # 超过宽限（4-30 16:30 + 3 天 = 5-03 16:30）→ missed，reason=bars_not_synced。
    plan = _monthly(
        evaluate_auto_reports(
            now=datetime(2026, 5, 5, 9, 0, tzinfo=UTC),
            calendar=[],
        )
    )
    assert plan.action == ACTION_MISSED
    assert plan.period == "2026-04"
    assert plan.reason == "bars_not_synced"


def test_monthly_missed_when_window_passed_with_bars() -> None:
    plan = _monthly(
        evaluate_auto_reports(
            now=datetime(2026, 5, 5, 9, 0, tzinfo=UTC),
            calendar=[date(2026, 4, 30)],
        )
    )
    assert plan.action == ACTION_MISSED
    assert plan.reason is None


def test_annual_enqueues_after_year_end() -> None:
    plans = evaluate_auto_reports(
        now=datetime(2026, 1, 1, 8, 31, tzinfo=UTC),
        calendar=[date(2025, 12, 31)],
    )
    annual = next(p for p in plans if p.report_type == "annual")
    assert annual.action == ACTION_ENQUEUE
    assert annual.period == "2025"


def test_grace_boundary_is_inclusive() -> None:
    # 4-30 16:30 + 3 天 = 5-03 16:30 SH（08:30 UTC）→ 仍可入队。
    plan = _monthly(
        evaluate_auto_reports(
            now=datetime(2026, 5, 3, 8, 30, tzinfo=UTC),
            calendar=[date(2026, 4, 30)],
        )
    )
    assert plan.action == ACTION_ENQUEUE


def test_upcoming_triggers_prefers_due_previous_period() -> None:
    triggers = upcoming_triggers(
        now=_NOW_AFTER_TRIGGER,
        calendar=[date(2026, 4, 30), date(2025, 12, 31)],
    )
    monthly = next(t for t in triggers if t.report_type == "monthly")
    assert monthly.period == "2026-04"
    assert monthly.trigger_at is not None


def test_parse_trigger_time_falls_back() -> None:
    assert parse_trigger_time("16:30") == time(16, 30)
    assert parse_trigger_time(" 9:05 ") == time(9, 5)
    assert parse_trigger_time("bad") == time(16, 30)
    assert parse_trigger_time("25:00") == time(16, 30)
