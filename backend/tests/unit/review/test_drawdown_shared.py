"""共享回撤模块（`stock_review.application.drawdown`）单测。

口径：区间日收益（已剔除银证转入转出与其他外部资金流）复利成净值后取峰谷；
`ok`/`degraded` 纳入，`blocked`/NULL/缺日断链分段、不跨段拼接。
"""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from stock_review.application.dashboard import (
    MDD_MIN_OBS,
    MISSING_MDD_GAPS,
    MISSING_MDD_INSUFFICIENT,
    MISSING_MDD_UNRELIABLE,
    STATUS_INSUFFICIENT,
    STATUS_OK,
    _max_drawdown,
)
from stock_review.application.drawdown import (
    best_drawdown,
    date_at,
    drawdown_from_rows,
    next_workday,
    previous_workday,
    split_segments,
)

pytestmark = pytest.mark.no_db

# 日收益标度整数：scale=8。
PCT = 1_000_000


def _row(
    day: date,
    *,
    daily_return_units: int | None,
    status: str = "ok",
) -> SimpleNamespace:
    return SimpleNamespace(
        trade_date=day,
        status=status,
        daily_return_units=daily_return_units,
    )


def test_degraded_rows_do_not_break_segments() -> None:
    """degraded 只代表估值降级，日收益仍有效，不得断链。"""
    days = [date(2026, 1, day) for day in (1, 2, 5, 6, 7, 8)]
    rows = [
        _row(days[0], daily_return_units=None),  # 首日锚点
        _row(days[1], daily_return_units=100),
        _row(days[2], daily_return_units=200, status="degraded"),
        _row(days[3], daily_return_units=300, status="degraded"),
        _row(days[4], daily_return_units=400),
        _row(days[5], daily_return_units=500),
    ]

    segments, has_gaps, valid_obs = split_segments(rows)

    assert has_gaps is False
    assert valid_obs == 5
    assert len(segments) == 1
    assert len(segments[0].returns) == 5


def test_blocked_row_breaks_segments() -> None:
    """blocked 行是真实断链，必须切段。"""
    days = [date(2026, 1, day) for day in (1, 2, 5, 6, 7)]
    rows = [
        _row(days[0], daily_return_units=None),
        _row(days[1], daily_return_units=100),
        _row(days[2], daily_return_units=None, status="blocked"),
        _row(days[3], daily_return_units=300),
        _row(days[4], daily_return_units=400),
    ]

    segments, has_gaps, valid_obs = split_segments(rows)

    assert has_gaps is True
    assert valid_obs == 3
    assert [len(segment.returns) for segment in segments] == [1, 2]


def test_missing_calendar_day_breaks_segments() -> None:
    """缺一个工作日（非周末跳过）也要断链，不把两段收益接在一起。"""
    rows = [
        _row(date(2026, 6, 1), daily_return_units=0),
        # 2026-06-02 周二整行缺失
        _row(date(2026, 6, 3), daily_return_units=0),
    ]

    segments, has_gaps, valid_obs = split_segments(rows)

    assert has_gaps is True
    assert valid_obs == 2
    assert [len(segment.returns) for segment in segments] == [1, 1]


def test_mdd_matches_compounded_index() -> None:
    """+1% / −2% / −1%：复利净值 1.01 → 0.9898 → 0.979902，回撤 2.98%。"""
    rows = [
        _row(date(2026, 6, 1), daily_return_units=1 * PCT),
        _row(date(2026, 6, 2), daily_return_units=-2 * PCT),
        _row(date(2026, 6, 3), daily_return_units=-1 * PCT),
    ]

    result = drawdown_from_rows(rows)

    assert result.mdd_units == 2_980_000  # 2.98000000%
    assert result.peak_date == date(2026, 6, 1)
    assert result.trough_date == date(2026, 6, 3)
    assert result.n_obs == 3
    assert result.has_gaps is False
    assert result.unreliable is False


def test_mdd_uses_returns_not_asset_levels() -> None:
    """总资产因银证转出腰斩但日收益为 0：回撤必须是 0，不按资产水平算。"""
    rows = [
        _row(date(2026, 6, 1), daily_return_units=0),
        _row(date(2026, 6, 2), daily_return_units=0),  # 当日转出 50 万
        _row(date(2026, 6, 3), daily_return_units=0),
    ]

    result = drawdown_from_rows(rows)

    assert result.mdd_units == 0
    assert result.peak_date is None
    assert result.trough_date is None


def test_first_day_return_counted_with_previous_workday_peak() -> None:
    """区间首日就下跌：首日收益计入，峰值为区间前一工作日（周一 → 上周五）。"""
    rows = [
        _row(date(2026, 6, 1), daily_return_units=-1 * PCT),
        _row(date(2026, 6, 2), daily_return_units=0),
    ]

    result = drawdown_from_rows(rows)

    assert result.mdd_units == 1 * PCT
    assert result.peak_date == date(2026, 5, 29)  # 周一的前一工作日
    assert result.trough_date == date(2026, 6, 1)


def test_blocked_break_is_not_spliced_across_segments() -> None:
    """两段各 −20%：分段后回撤 20%；若错误拼接会得到 36%。"""
    rows = [
        _row(date(2026, 6, 1), daily_return_units=-20 * PCT),
        _row(date(2026, 6, 2), daily_return_units=0),
        _row(date(2026, 6, 3), daily_return_units=None, status="blocked"),
        _row(date(2026, 6, 4), daily_return_units=-20 * PCT),
        _row(date(2026, 6, 5), daily_return_units=0),
    ]

    result = drawdown_from_rows(rows)

    assert result.has_gaps is True
    assert result.mdd_units == 20 * PCT
    assert result.mdd_units != 36 * PCT


def test_no_drawdown_returns_zero_without_dates() -> None:
    rows = [
        _row(date(2026, 6, 1), daily_return_units=1 * PCT),
        _row(date(2026, 6, 2), daily_return_units=1 * PCT),
        _row(date(2026, 6, 3), daily_return_units=1 * PCT),
    ]

    result = drawdown_from_rows(rows)

    assert result.mdd_units == 0
    assert result.peak_date is None
    assert result.trough_date is None


def test_single_row_is_insufficient() -> None:
    result = drawdown_from_rows([_row(date(2026, 6, 1), daily_return_units=PCT)])

    assert result.mdd_units is None
    assert result.n_obs == 1


def test_empty_series_is_insufficient() -> None:
    result = drawdown_from_rows([])

    assert result.mdd_units is None
    assert result.n_obs == 0
    assert result.has_gaps is False


def test_abnormal_return_flags_unreliable_but_keeps_value() -> None:
    """|日收益| > 100%（典型：首笔入金后极小分母）不阻断，数值照常返回。"""
    rows = [
        _row(date(2026, 6, 1), daily_return_units=200 * PCT),
        _row(date(2026, 6, 2), daily_return_units=-10 * PCT),
    ]

    result = drawdown_from_rows(rows)

    assert result.unreliable is True
    assert result.mdd_units == 10 * PCT


def test_best_drawdown_picks_largest_segment() -> None:
    days = [date(2026, 6, day) for day in (1, 2, 3, 4, 5, 8)]
    rows = [
        _row(days[0], daily_return_units=-5 * PCT),
        _row(days[1], daily_return_units=0),
        _row(days[2], daily_return_units=None, status="blocked"),
        _row(days[3], daily_return_units=-10 * PCT),
        _row(days[4], daily_return_units=0),
        _row(days[5], daily_return_units=0),
    ]

    segments, has_gaps, _ = split_segments(rows)
    best = best_drawdown(segments)

    assert has_gaps is True
    assert best is not None
    assert best.family.mdd_units == 10 * PCT


def test_date_at_maps_index_and_rejects_anchor() -> None:
    dates = (date(2026, 6, 1), date(2026, 6, 2))

    assert date_at(dates, 0) is None  # 段前锚点没有日期
    assert date_at(dates, 1) == date(2026, 6, 1)
    assert date_at(dates, 2) == date(2026, 6, 2)
    assert date_at(dates, 3) is None
    assert date_at(dates, None) is None


def test_workday_helpers_skip_weekend() -> None:
    assert next_workday(date(2026, 6, 5)) == date(2026, 6, 8)  # 周五 → 下周一
    assert previous_workday(date(2026, 6, 8)) == date(2026, 6, 5)  # 周一 → 上周五
    assert previous_workday(date(2026, 6, 9)) == date(2026, 6, 8)


# ── Dashboard `_max_drawdown`：无 DB 复刻 tests/api/test_dashboard.py 的关键断言 ──


def _workdays(count: int, *, start: date = date(2026, 1, 1)) -> list[date]:
    days: list[date] = []
    cursor = start
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _series_rows(
    days: list[date], returns: list[int | None], *, status: str = "ok"
) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(trade_date=day, status=status, daily_return_units=value)
        for day, value in zip(days, returns, strict=True)
    ]


def test_dashboard_full_sample_zero_drawdown_is_ok() -> None:
    days = _workdays(MDD_MIN_OBS + 5)
    rows = _series_rows(days, [0] * len(days))

    drawdown, missing, has_gaps = _max_drawdown(rows)

    assert drawdown.sample_status == STATUS_OK
    assert drawdown.mdd_units == 0
    assert drawdown.n_obs == len(days)
    assert missing == []
    assert has_gaps is False


def test_dashboard_below_min_obs_is_insufficient() -> None:
    days = _workdays(10)
    rows = _series_rows(days, [PCT] * len(days))

    drawdown, missing, _ = _max_drawdown(rows)

    assert drawdown.sample_status == STATUS_INSUFFICIENT
    assert drawdown.mdd_units is None
    assert [item.code for item in missing] == [MISSING_MDD_INSUFFICIENT]


def test_dashboard_leading_anchor_null_is_not_a_gap() -> None:
    """首日锚点行 NULL 是序列起点，不是断链（回归 API-084）。"""
    days = _workdays(MDD_MIN_OBS + 6)
    rows = _series_rows(days, [None, *([0] * (len(days) - 1))])

    drawdown, missing, has_gaps = _max_drawdown(rows)

    assert has_gaps is False
    assert drawdown.mdd_units == 0
    assert missing == []
    assert drawdown.n_obs == len(days) - 1


def test_dashboard_interior_gap_reports_gaps_and_insufficient() -> None:
    """中途整段 NULL（清仓空档）必须断链：有效观测降到门槛下并报 GAPS。"""
    days = _workdays(30 + 11 + 25)
    returns: list[int | None] = [0] * 30 + [None] * 11 + [0] * 25
    rows = _series_rows(days, returns)

    drawdown, missing, has_gaps = _max_drawdown(rows)

    assert has_gaps is True
    assert drawdown.n_obs == 55
    assert drawdown.sample_status == STATUS_INSUFFICIENT
    assert drawdown.mdd_units is None
    codes = [item.code for item in missing]
    assert MISSING_MDD_GAPS in codes
    assert MISSING_MDD_INSUFFICIENT in codes


def test_dashboard_unreliable_keeps_interval_but_nulls_mdd() -> None:
    """|r|>100% 时给出峰谷区间、mdd 置 null 并报 UNRELIABLE（Dashboard 既有语义）。"""
    days = _workdays(MDD_MIN_OBS + 5)
    rows = _series_rows(days, [200 * PCT, *([0] * (len(days) - 1))])

    drawdown, missing, _ = _max_drawdown(rows)

    assert drawdown.sample_status == "unreliable"
    assert drawdown.mdd_units is None
    assert MISSING_MDD_UNRELIABLE in [item.code for item in missing]
