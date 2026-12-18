"""纯计算内核（core）：确定性、零 I/O、零全局态、零 wall-clock。

L1 铁律：`core` 不得 import 任何 I/O 库，不得读系统时钟。
"""

from stock_core.clock import Clock, FrozenClock, SystemClock, require_clock
from stock_core.nav import (
    CashflowPoint,
    NavPoint,
    NavSeries,
    back_solve_initial_cash,
    build_nav_series,
    compute_xirr,
)
from stock_core.strategy_extract import (
    ParsedExtraction,
    RejectedClause,
    normalize_nfc,
    parse_extraction,
    parse_scaled,
    validate_rule_params_values,
    validate_rule_threshold,
    validate_sample_min,
)
from stock_core.trading_calendar import (
    last_trading_day_of_month,
    last_trading_day_of_year,
)
from stock_core.values import Money, Price, Qty, Ratio, Scaled

__all__ = [
    "CashflowPoint",
    "Clock",
    "FrozenClock",
    "Money",
    "NavPoint",
    "NavSeries",
    "ParsedExtraction",
    "Price",
    "Qty",
    "Ratio",
    "RejectedClause",
    "Scaled",
    "SystemClock",
    "back_solve_initial_cash",
    "build_nav_series",
    "compute_xirr",
    "last_trading_day_of_month",
    "last_trading_day_of_year",
    "normalize_nfc",
    "parse_extraction",
    "parse_scaled",
    "require_clock",
    "validate_rule_params_values",
    "validate_rule_threshold",
    "validate_sample_min",
]
