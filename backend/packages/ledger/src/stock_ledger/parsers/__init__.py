"""解析器包：对账单解析（纯函数）+ 文本归一 + 去重键。

对外只暴露纯函数入口，方便预览/提交两阶段复用与属性测试。
"""

from __future__ import annotations

from stock_ledger.parsers.columns import DATE_FORMATS, detect_date_format, parse_date_text
from stock_ledger.parsers.dedupe import dedupe_key
from stock_ledger.parsers.huatai import (
    ParsedBill,
    ParsedRow,
    QuarantineCandidate,
    parse_bill_with_plan,
)

__all__ = [
    "DATE_FORMATS",
    "ParsedBill",
    "ParsedRow",
    "QuarantineCandidate",
    "dedupe_key",
    "detect_date_format",
    "parse_bill_with_plan",
    "parse_date_text",
]
