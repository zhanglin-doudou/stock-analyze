"""统一 period token 解析（2026-12-28 人物画像重构设计 §3.1）。

零依赖纯函数（仅 stdlib + `stock_contracts.errors`），全系统唯一口径：

- `YYYY`：整年闭区间；
- `YYYY-H1` / `YYYY-H2`：半年度闭区间（仅大写 H）；
- `YYYY-MM`：自然月闭区间；
- `YYYY-MM-DD..YYYY-MM-DD`：自定义闭区间（跨度 ≤ 366 天）。

所有函数时间由 `today` 注入，不取 wall-clock。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Final, Literal

from stock_contracts.errors import ApiError, ErrorCode

PeriodKind = Literal["half", "year", "month", "custom"]

#: 自定义区间最大跨度（含端点天数，沿用既有口径）。
CUSTOM_MAX_DAYS: Final[int] = 366

PERIOD_FORMATS_HINT: Final[str] = (
    "支持五种格式：YYYY、YYYY-H1、YYYY-H2、YYYY-MM、YYYY-MM-DD..YYYY-MM-DD"
)

_YEAR_RE = re.compile(r"^\d{4}$")
_HALF_RE = re.compile(r"^(\d{4})-H([12])$")
_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CUSTOM_SEP = ".."


@dataclass(frozen=True, slots=True)
class PeriodRange:
    """解析后的闭区间期间。"""

    label: str
    start: date
    end: date
    kind: PeriodKind


def _invalid(detail: str) -> ApiError:
    return ApiError(ErrorCode.INVALID_PERIOD, detail=detail)


def _month_start(value: date) -> date:
    return value.replace(day=1)


def _month_end(year: int, month: int) -> date:
    if month == 12:
        return date(year, 12, 31)
    return date.fromordinal(date(year, month + 1, 1).toordinal() - 1)


def _parse_custom(text: str, *, today: date) -> PeriodRange:
    from_text, to_text = text.split(_CUSTOM_SEP)
    left = from_text.strip()
    right = to_text.strip()
    if not _ISO_DATE_RE.match(left) or not _ISO_DATE_RE.match(right):
        raise _invalid(f"自定义区间两端必须是 YYYY-MM-DD：{text!r}；{PERIOD_FORMATS_HINT}")
    try:
        start = date.fromisoformat(left)
        end = date.fromisoformat(right)
    except ValueError as exc:
        raise _invalid(f"自定义区间日期非法：{text!r}；{PERIOD_FORMATS_HINT}") from exc
    if start > end:
        raise _invalid(f"自定义区间起点晚于终点: {text}")
    if (end - start).days + 1 > CUSTOM_MAX_DAYS:
        raise _invalid(f"自定义区间最多 {CUSTOM_MAX_DAYS} 天: {text}")
    if start > today:
        raise _invalid(f"自定义区间不能在未来: {text}")
    return PeriodRange(
        label=f"{start.isoformat()}{_CUSTOM_SEP}{end.isoformat()}",
        start=start,
        end=end,
        kind="custom",
    )


def parse_period_token(raw: str, *, today: date) -> PeriodRange:
    """解析五种 period token；非法/未来/超 366 天一律 `INVALID_PERIOD`。"""
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        raise _invalid(f"period 不能为空；{PERIOD_FORMATS_HINT}")
    if _CUSTOM_SEP in text:
        if text.count(_CUSTOM_SEP) != 1:
            raise _invalid(f"自定义区间只能包含一个 '..'：{raw!r}；{PERIOD_FORMATS_HINT}")
        return _parse_custom(text, today=today)

    if _YEAR_RE.match(text):
        year = int(text)
        if year < 1970:
            raise _invalid(f"period 年份非法: {text}")
        start = date(year, 1, 1)
        if start > _month_start(today):
            raise _invalid(f"不能查询未来年份: {text}")
        return PeriodRange(label=f"{year:04d}", start=start, end=date(year, 12, 31), kind="year")

    half = _HALF_RE.match(text)
    if half is not None:
        year = int(half.group(1))
        which = half.group(2)
        if year < 1970:
            raise _invalid(f"period 年份非法: {text}")
        if which == "1":
            start, end = date(year, 1, 1), date(year, 6, 30)
        else:
            start, end = date(year, 7, 1), date(year, 12, 31)
        if start > _month_start(today):
            raise _invalid(f"不能查询未来半年度: {text}")
        return PeriodRange(label=f"{year:04d}-H{which}", start=start, end=end, kind="half")

    month = _MONTH_RE.match(text)
    if month is not None:
        year, mon = int(month.group(1)), int(month.group(2))
        if year < 1970 or not 1 <= mon <= 12:
            raise _invalid(f"period 月份非法: {raw!r}；{PERIOD_FORMATS_HINT}")
        start = date(year, mon, 1)
        if start > _month_start(today):
            raise _invalid(f"不能查询未来月份: {text}")
        return PeriodRange(
            label=f"{year:04d}-{mon:02d}",
            start=start,
            end=_month_end(year, mon),
            kind="month",
        )

    raise _invalid(f"period 格式非法: {raw!r}；{PERIOD_FORMATS_HINT}")


def period_token_for(start: date, end: date) -> str:
    """把闭区间反推为规范 token：整年/半年/整月优先，否则 `start..end`。"""
    if start > end:
        raise ValueError("start must not be after end")
    if start.year == end.year:
        year = start.year
        if start == date(year, 1, 1) and end == date(year, 12, 31):
            return f"{year:04d}"
        if start == date(year, 1, 1) and end == date(year, 6, 30):
            return f"{year:04d}-H1"
        if start == date(year, 7, 1) and end == date(year, 12, 31):
            return f"{year:04d}-H2"
        if start.month == end.month and start.day == 1 and end == _month_end(year, start.month):
            return f"{year:04d}-{start.month:02d}"
    return f"{start.isoformat()}{_CUSTOM_SEP}{end.isoformat()}"


__all__ = [
    "CUSTOM_MAX_DAYS",
    "PERIOD_FORMATS_HINT",
    "PeriodKind",
    "PeriodRange",
    "parse_period_token",
    "period_token_for",
]
