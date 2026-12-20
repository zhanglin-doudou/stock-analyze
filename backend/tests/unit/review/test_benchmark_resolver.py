"""基准新鲜度锚点：非默认 `data_ready_after` 与周末顺延（r4 第 3 项）。"""

from __future__ import annotations

from datetime import date

from stock_contracts.clock import FrozenClock
from stock_review.application.benchmark import fresh_anchor


def test_default_ready_after_uses_today_after_1630() -> None:
    clock = FrozenClock("2026-12-18T17:00:00+08:00")  # 周五
    assert fresh_anchor(clock) == date(2026, 12, 18)


def test_before_ready_after_rolls_back_one_day() -> None:
    clock = FrozenClock("2026-12-18T16:00:00+08:00")  # 周五盘后未到 16:30
    assert fresh_anchor(clock) == date(2026, 12, 17)


def test_non_default_ready_after_1800_shifts_anchor() -> None:
    clock = FrozenClock("2026-12-18T17:30:00+08:00")
    # 默认 16:30 → 周五；用户改成 18:00 → 仍锚到周四。
    assert fresh_anchor(clock, "16:30") == date(2026, 12, 18)
    assert fresh_anchor(clock, "18:00") == date(2026, 12, 17)


def test_weekend_rolls_back_to_friday() -> None:
    clock = FrozenClock("2026-12-19T17:00:00+08:00")  # 周六
    assert fresh_anchor(clock) == date(2026, 12, 18)


def test_monday_before_ready_rolls_back_to_friday() -> None:
    clock = FrozenClock("2026-12-21T09:00:00+08:00")  # 周一盘中
    assert fresh_anchor(clock) == date(2026, 12, 18)


def test_invalid_ready_after_falls_back_to_default() -> None:
    clock = FrozenClock("2026-12-18T17:00:00+08:00")
    assert fresh_anchor(clock, "not-a-time") == date(2026, 12, 18)
