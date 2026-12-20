"""基准/累积收益的纯计算内核（设计 v1.3 §3.3/§3.6）。

* **零 I/O、零 wall-clock**：只吃标度整数与已排序序列；
* 金额/价格/数量/比率禁止 float；`Ratio` 标度 = 8（1e8）；
* 基期指数 = 100，两位小数（int 标度 1e2）。

累积收益 ``C_t`` 的链式复利直接复用 `asset_daily.daily_return_units`
（scale=8，后端已剔除外部现金流与超卖）：本模块只做几何累乘，不复制份额法。
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal

_RATIO_SCALE = 8
_INDEX_SCALE = 2  # 指数两位小数


def compound_returns(returns: Sequence[int | None], start_index: int) -> list[int | None]:
    """把逐日收益率（scale=8）链式复利成累积收益率（scale=8）。

    规则（与设计 §3.3.5 一致，fail-closed）：

    * `i < start_index` → `None`（基期前不计算）；
    * `i == start_index` → `0`（基期为 0，无论输入是否为 None）；
    * `i > start_index` 且 `returns[i] is None` → 断链：该点及之后全部 `None`；
    * 断链后的恢复日**不**尝试反推，保持 `None`（本期不复算 ledger）。

    `start_index` 越界（< 0 视为 0；≥ 长度则全部 `None`）按防御处理。
    """
    length = len(returns)
    if length == 0:
        return []
    if start_index < 0:
        start_index = 0
    if start_index >= length:
        return [None] * length

    out: list[int | None] = [None] * length
    out[start_index] = 0
    product = Decimal(1)
    broken = False
    for i in range(start_index + 1, length):
        if broken:
            out[i] = None
            continue
        rate = returns[i]
        if rate is None:
            broken = True
            out[i] = None
            continue
        product *= Decimal(1) + Decimal(rate).scaleb(-_RATIO_SCALE)
        cumulative = (product - Decimal(1)).scaleb(_RATIO_SCALE)
        out[i] = int(cumulative.to_integral_value(rounding=ROUND_HALF_UP))
    return out


def normalize_to_base(value_units: int | None, base_units: int | None) -> int | None:
    """``100 × value / base``，返回两位小数的指数整数（1e2 标度）。

    坏数据防御：`base <= 0` 或 `value <= 0` 或任一为 ``None`` → ``None``；
    不做除零、不用 0 冒充。整数运算 + 四舍五入：
    ``bp = (value * 10000 + base // 2) // base``。
    """
    if value_units is None or base_units is None:
        return None
    if value_units <= 0 or base_units <= 0:
        return None
    return (value_units * 10**4 + base_units // 2) // base_units


def format_index(index_bp: int | None) -> str | None:
    """1e2 标度指数整数 → ``"100.00"``；``None`` 原样返回。"""
    if index_bp is None:
        return None
    sign = "-" if index_bp < 0 else ""
    magnitude = abs(index_bp)
    whole, frac = divmod(magnitude, 10**_INDEX_SCALE)
    return f"{sign}{whole}.{frac:0{_INDEX_SCALE}d}"


def format_pct(ratio_units: int | None) -> str | None:
    """scale=8 比率 → 两位小数百分比串（``+1.00%`` / ``0.00%`` / ``-1.00%``）。"""
    if ratio_units is None:
        return None
    pct = (Decimal(ratio_units).scaleb(-_RATIO_SCALE) * Decimal(100)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    if pct == 0:
        return "0.00%"
    sign = "+" if pct > 0 else ""
    return f"{sign}{pct:f}%"


__all__ = [
    "compound_returns",
    "format_index",
    "format_pct",
    "normalize_to_base",
]
