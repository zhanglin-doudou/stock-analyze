"""回答校验：数字白名单、引用覆盖、禁建议词、HTML 清洗。"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from stock_contracts.chat.dto import Citation

_NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?%?")
_HTML = re.compile(r"<[^>]+>")
_URL = re.compile(r"https?://\S+|www\.\S+")
_MARKER = re.compile(r"\[\[(c\d+(?:_\d+)?|\d+)\]\]")
#: Markdown 行首/列表项/标题前缀（「1. 」「- 2) 」「## 3、」的序号不是财务数字）。
_LIST_LINE_PREFIX = re.compile(r"\s*(?:[-*+]\s+|#{1,6}\s+)?")
_LIST_ORDINAL = re.compile(r"\d{1,2}(?:[.)](?:\s|$)|、)")
_BANNED = (
    "建议买入",
    "建议卖出",
    "目标价",
    "必涨",
    "必跌",
    "稳赚",
    "保证收益",
    "全仓",
)


@dataclass(slots=True)
class ValidationResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def sanitize(text: str) -> str:
    text = _HTML.sub("", text)
    text = _URL.sub("[外链已移除]", text)
    return text.strip()


def normalize_number(value: str) -> str:
    """把后端定点字符串与模型自然表述归一为同一数字。

    后端常给 ``215.300000`` / ``78000.00``，模型会写 ``215.30`` / ``78000``；
    如果按原字符串比较会被误判为 unknown_number。
    """
    cleaned = value.replace(",", "").replace("元", "").removesuffix("%").strip()
    try:
        number = Decimal(cleaned)
    except InvalidOperation:
        return cleaned
    if number == number.to_integral_value():
        return str(int(number))
    return format(number.normalize(), "f")


def _is_nonfinancial_number(text: str, match: re.Match[str]) -> bool:
    """日期/序号/计数不是财务数字，不应让整条回答 fallback。"""
    start, end = match.span()
    prefix = text[max(0, start - 4) : start]
    suffix = text[end : end + 4]
    if "第" in prefix:
        return True
    window = text[max(0, start - 10) : min(len(text), end + 10)]
    if re.search(r"\d{4}-\d{1,2}-\d{1,2}", window):
        return True
    # Markdown 有序列表/小标题序号：「1. 」「- 2) 」「## 3、」不是业务数字。
    line_start = text.rfind("\n", 0, start) + 1
    if _LIST_LINE_PREFIX.fullmatch(text[line_start:start]) and _LIST_ORDINAL.match(
        text[start:]
    ):
        return True
    return any(char in suffix for char in "年月日号条笔个次只项名家位张份")


#: 允许的相对误差上限：覆盖模型的四舍五入（如 0.16164708 → 16.16% / 16%），
#: 但 0.16 被写成 0 这类量级错误仍会被拒。
_ROUND_TOLERANCE = Decimal("0.05")
_MAX_DECIMALS = 8


def _as_decimal(text: str) -> Decimal | None:
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _rounds_to(candidate: Decimal, actual: Decimal) -> bool:
    """candidate 是否是 actual 在自身精度上的四舍五入结果，且量级不偏离。"""
    exponent = candidate.as_tuple().exponent
    if not isinstance(exponent, int):
        return False
    digits = max(0, -exponent)
    if digits > _MAX_DECIMALS:
        return False
    if actual.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP) != candidate:
        return False
    if actual == 0:
        return candidate == 0
    return abs(actual - candidate) <= abs(actual) * _ROUND_TOLERANCE


def _rounding_match(value: Decimal, allowed: Sequence[Decimal]) -> str | None:
    """四舍五入 / ratio↔百分比命中白名单时返回告警码，否则 None。

    只放宽「同一个真实数字的不同写法」，不会让凭空编造的数字通过。
    """
    direct = (value, abs(value))
    if any(_rounds_to(candidate, actual) for candidate in direct for actual in allowed):
        return "rounded_number"
    scaled = tuple(
        factor * coefficient
        for factor in (Decimal(100), Decimal("0.01"))
        for coefficient in (value, abs(value))
    )
    if any(_rounds_to(candidate, actual) for candidate in scaled for actual in allowed):
        return "unit_converted_number"
    return None


def validate(
    *,
    answer: str,
    claims: Sequence[Any],
    citations: Sequence[Citation],
    allow_tokens: Iterable[str] = (),
    check_numbers: bool = True,
    check_citations: bool = True,
    check_advice: bool = True,
) -> ValidationResult:
    """校验数字白名单、引用覆盖、禁建议词与 HTML 清洗。

    仅调用帮助文档检索（RAG）的轮次由调用方传 ``check_numbers=False`` /
    ``check_citations=False`` / ``check_advice=False``：此时正文引用的是文档原话，
    不对资产/交易证据包负责；业务口径上这些项降为 warning（禁建议词命中同样记
    warning），空答案仍然报错。
    """
    errors: list[str] = []
    warnings: list[str] = []
    clean = sanitize(answer)
    if not clean:
        errors.append("empty_answer")
    numeric_text = _MARKER.sub(" ", clean)
    if check_numbers:
        allowed = {normalize_number(item.value_display) for item in citations}
        allowed |= {normalize_number(item) for item in allow_tokens}
        allowed_abs: set[str] = set()
        for item in allowed:
            try:
                allowed_abs.add(normalize_number(str(abs(Decimal(item)))))
            except InvalidOperation:
                continue
        allowed_values = [
            value for item in allowed if (value := _as_decimal(item)) is not None
        ]
        for match in _NUMBER.finditer(numeric_text):
            token = match.group(0)
            normalized = normalize_number(token)
            if normalized in allowed:
                continue
            try:
                absolute = normalize_number(str(abs(Decimal(normalized))))
            except InvalidOperation:
                absolute = normalized
            if absolute in allowed_abs:
                warnings.append(f"sign_relaxed:{token}")
                continue
            numeric = _as_decimal(normalized)
            if numeric is not None:
                rounded = _rounding_match(numeric, allowed_values)
                if rounded is not None:
                    warnings.append(f"{rounded}:{token}")
                    continue
            if _is_nonfinancial_number(numeric_text, match):
                warnings.append(f"nonfinancial_number:{token}")
                continue
            errors.append(f"unknown_number:{token}")
    banned_hits = [word for word in _BANNED if word in clean]
    if banned_hits:
        # 帮助文档常出现「不提供目标价/不构成买卖建议」这类否认句，RAG 轮次只记 warning。
        if check_advice:
            errors.append("banned_advice")
        else:
            warnings.extend(f"banned_advice_word:{word}" for word in banned_hits)
    if check_citations:
        markers = set(_MARKER.findall(clean))
        if _NUMBER.search(numeric_text) and not markers:
            warnings.append("missing_inline_citations")
        citation_ids = {item.citation_id for item in citations}
        citation_numbers = {str(item.number) for item in citations if item.number is not None}
        for marker in markers:
            if (
                marker not in citation_ids
                and marker not in citation_numbers
                and f"c{marker}" not in citation_ids
            ):
                errors.append(f"unknown_citation:{marker}")
        for claim in claims:
            if isinstance(claim, dict):
                text = str(claim.get("text") or "")
                ids = claim.get("citation_ids") or ()
                claim_id = claim.get("claim_id") or "?"
            else:
                text = getattr(claim, "text", "")
                ids = getattr(claim, "citation_ids", ())
                claim_id = getattr(claim, "claim_id", "?")
            if _NUMBER.search(text) and not ids:
                warnings.append(f"claim_without_citation:{claim_id}")
    # 结果不做截断：调用方（事件/日志）自行截断展示，重试时要把全部结果交给模型。
    return ValidationResult(ok=not errors, errors=errors, warnings=warnings)
