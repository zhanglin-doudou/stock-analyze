"""资产日收益回撤（MDD）：段切分 + 复利净值峰谷（Dashboard / `nav_summary` 共用）。

输入是 `review.asset_daily` 的逐日行。`daily_return_units`（scale=8）在资产构建期
已按 `total_assets − 外部现金流 − 超卖净卖款 − 上一行总资产` 计算（见
`application.assets`），因此本模块的回撤天然剔除银证转入/转出与其他外部资金流。

分段规则（与 Dashboard 设计 §5.6 一致）：
- `ok` / `degraded` 且 `daily_return_units` 非 NULL 的行可用——degraded 只代表估值
  降级（新股按成本、债券缺行情等），日收益仍然有效；
- `blocked` / NULL 行与「缺日」（不是上一工作日 + 1）都断链，逐段计算、**不跨段拼接**；
- 段内用 `stock_core.stats.drawdown.drawdown_family` 把日收益复利成净值后取峰谷；
- 复利指数第 0 位是首个观测之前的锚点，没有对应日期；`index == 0` 的峰值日由调用方
  按业务口径决定（Dashboard 置 null，`nav_summary` 取区间前一工作日）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Protocol

from stock_core.stats.drawdown import DrawdownFamily, drawdown_family

#: 行状态：只有这两种状态的日收益可用于回撤（blocked 行收益为 NULL）。
USABLE_STATUSES: frozenset[str] = frozenset({"ok", "degraded"})


class AssetReturnRow(Protocol):
    """回撤所需的最小资产行契约（`review.models.AssetDaily` 满足）。"""

    trade_date: date
    status: str
    daily_return_units: int | None


@dataclass(frozen=True, slots=True)
class ReturnSegment:
    """一段连续有效的日收益（日期与收益一一对应，升序）。"""

    dates: tuple[date, ...]
    returns: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class SegmentDrawdown:
    """某一段的回撤族结果（带原始段，供调用方把 index 映射回日期）。"""

    segment: ReturnSegment
    family: DrawdownFamily


@dataclass(frozen=True, slots=True)
class AssetDrawdown:
    """区间回撤摘要（`nav_summary` 口径：区间内取最大回撤段）。"""

    mdd_units: int | None
    peak_date: date | None
    trough_date: date | None
    n_obs: int
    has_gaps: bool
    unreliable: bool


def next_workday(day: date) -> date:
    """下一个应写资产行的日期（跳过周六/周日，与资产表口径一致）。"""
    nxt = day + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt


def previous_workday(day: date) -> date:
    """上一个应写资产行的日期（跳过周六/周日）。"""
    prev = day - timedelta(days=1)
    while prev.weekday() >= 5:
        prev -= timedelta(days=1)
    return prev


def is_usable(row: AssetReturnRow) -> bool:
    """该行日收益是否可用于回撤（degraded 仍有效，blocked/NULL 不可用）。"""
    return row.status in USABLE_STATUSES and row.daily_return_units is not None


def split_segments(series: Sequence[AssetReturnRow]) -> tuple[list[ReturnSegment], bool, int]:
    """把资产序列切成连续有效段：``(segments, has_gaps, valid_obs)``。

    序列**开头**的不可用行不算断链：首日 `prev_total` 缺失时收益在数学上无法定义
    （锚点行），它是回撤序列的起点而非缺口；只有出现过有效观测之后的中途不可用行
    才算 ``has_gaps``，避免把正常锚点误报成断链。
    """
    segments: list[ReturnSegment] = []
    dates: list[date] = []
    returns: list[int] = []
    has_gaps = False
    previous: date | None = None
    valid_obs = 0

    for row in series:
        if not is_usable(row):
            if valid_obs:
                has_gaps = True
                if dates:
                    segments.append(ReturnSegment(tuple(dates), tuple(returns)))
                    dates, returns = [], []
            previous = None
            continue
        if previous is not None and row.trade_date != next_workday(previous):
            has_gaps = True
            if dates:
                segments.append(ReturnSegment(tuple(dates), tuple(returns)))
                dates, returns = [], []
        dates.append(row.trade_date)
        returns.append(int(row.daily_return_units or 0))
        valid_obs += 1
        previous = row.trade_date
    if dates:
        segments.append(ReturnSegment(tuple(dates), tuple(returns)))
    return segments, has_gaps, valid_obs


def best_drawdown(segments: Sequence[ReturnSegment]) -> SegmentDrawdown | None:
    """取各段中 MDD 最大的一段；单点段（<2 个收益）与 MDD 为 None 的段跳过。"""
    best_units: int | None = None
    best: SegmentDrawdown | None = None
    for segment in segments:
        if len(segment.returns) < 2:
            continue
        family = drawdown_family(list(segment.returns), natural_days=len(segment.returns))
        if family.mdd_units is None:
            continue
        if best_units is None or family.mdd_units > best_units:
            best_units = family.mdd_units
            best = SegmentDrawdown(segment=segment, family=family)
    return best


def date_at(dates: Sequence[date], index: int | None) -> date | None:
    """复利指数下标 → 日期；``index <= 0``（段前锚点）与越界都没有对应日期。"""
    if index is None or index <= 0 or index - 1 >= len(dates):
        return None
    return dates[index - 1]


def drawdown_from_rows(series: Sequence[AssetReturnRow], *, min_obs: int = 2) -> AssetDrawdown:
    """区间回撤（`nav_summary` 口径）：取最大回撤段，区间首日收益计入。

    有效观测不足 ``min_obs``、或没有任何「≥2 个收益」的连续段时 ``mdd_units=None``；
    存在阻断/缺日时 ``has_gaps=True``；段内出现 ``|r|>100%`` 时 ``unreliable=True``
    但数值照常返回（由调用方决定是否降级）。
    """
    segments, has_gaps, valid_obs = split_segments(series)
    best = best_drawdown(segments)
    if best is None or valid_obs < min_obs:
        return AssetDrawdown(
            mdd_units=None,
            peak_date=None,
            trough_date=None,
            n_obs=valid_obs,
            has_gaps=has_gaps,
            unreliable=False,
        )
    dates = best.segment.dates
    peak_date = date_at(dates, best.family.peak_index)
    if peak_date is None and best.family.peak_index == 0:
        # 首个观测就下跌：峰值是区间前一工作日（复利指数 I_0 的位置）。
        peak_date = previous_workday(dates[0])
    return AssetDrawdown(
        mdd_units=best.family.mdd_units,
        peak_date=peak_date,
        trough_date=date_at(dates, best.family.trough_index),
        n_obs=valid_obs,
        has_gaps=has_gaps,
        unreliable=best.family.unreliable,
    )


__all__ = [
    "USABLE_STATUSES",
    "AssetDrawdown",
    "AssetReturnRow",
    "ReturnSegment",
    "SegmentDrawdown",
    "best_drawdown",
    "date_at",
    "drawdown_from_rows",
    "is_usable",
    "next_workday",
    "previous_workday",
    "split_segments",
]
