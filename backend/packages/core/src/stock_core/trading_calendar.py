"""交易日历纯函数（2026-12-13 报告设计 §3.4）：某月/某年最后一个交易日。

零 I/O、零 wall-clock：日历与判定期间由调用方注入（生产取 `hs300_tr` 日线日期集合）。
空日历或该期间无数据返回 `None`，不伪造日期。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date


def last_trading_day_of_month(calendar: Iterable[date], year: int, month: int) -> date | None:
    """该月 ≤ 月末的最大交易日；无数据返回 None。"""
    return max(
        (day for day in calendar if day.year == year and day.month == month),
        default=None,
    )


def last_trading_day_of_year(calendar: Iterable[date], year: int) -> date | None:
    """该年 ≤ 年末的最大交易日；无数据返回 None。"""
    return max(
        (day for day in calendar if day.year == year),
        default=None,
    )


__all__ = ["last_trading_day_of_month", "last_trading_day_of_year"]
