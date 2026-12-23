"""策略抽取校验（P1，T-CS-16b，设计 §6.3）：`strategy_extract.v1` 的纯函数实现。

零 I/O、零 wall-clock、零 float：
- `parse_extraction()` 做 schema → span/quote → 规则目录 → 阈值/样本 → 去重 全链路校验；
  非法 clause 逐条拒绝并记录原因，**不伪造**、不自动确认。
- `parse_scaled()` / `validate_rule_threshold()` / `validate_rule_params_values()` 同时被
  API-148/149/162 复用，保证「抽取得到的规则」和「用户手工规则」走同一套校验。
- span 基于 NFC 规范化文本的 Unicode code point 偏移；`quote` 必须精确切片。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from unicodedata import normalize

from stock_contracts.strategy import (
    EXTRACTION_MAX_CLAUSES,
    EXTRACTION_REVIEW_CONFIDENCE_PPM,
    EXTRACTION_SCHEMA_VERSION,
    ExtractedClause,
    ExtractionAmbiguity,
    ExtractionSpan,
)
from stock_contracts.strategy_rules import (
    STOP_LOSS_RULE_TYPE,
    RuleTypeSpec,
    get_rule_type,
    validate_rule_params,
)

MAX_THRESHOLD_SCALE: Final[int] = 8
MAX_SAMPLE_MIN: Final[int] = 1000
MAX_EXPLANATION_CHARS: Final[int] = 1000
MAX_AMBIGUITY_REASON_CHARS: Final[int] = 300

#: 拒绝码（写入 `extraction_summary.rejected_reasons`，是响应字段不是 ErrorCode）。
REJECT_SCHEMA: Final[str] = "INVALID_SCHEMA"
REJECT_SPAN_MISMATCH: Final[str] = "SPAN_MISMATCH"
REJECT_UNKNOWN_RULE_TYPE: Final[str] = "UNKNOWN_RULE_TYPE"
REJECT_INVALID_THRESHOLD: Final[str] = "INVALID_THRESHOLD"
REJECT_INVALID_SAMPLE_MIN: Final[str] = "INVALID_SAMPLE_MIN"
REJECT_INVALID_RULE_PARAMS: Final[str] = "INVALID_RULE_PARAMS"
REJECT_DUPLICATE_CLAUSE_KEY: Final[str] = "DUPLICATE_CLAUSE_KEY"

_CLAUSE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "clause_key",
        "span",
        "confidence_ppm",
        "rule_type",
        "threshold",
        "threshold_max",
        "sample_min",
        "rule_params",
        "explanation",
    }
)
_TOP_KEYS: Final[frozenset[str]] = frozenset({"schema_version", "clauses", "ambiguities"})
_SCALED_KEYS: Final[frozenset[str]] = frozenset({"value", "scale"})
_SPAN_KEYS: Final[frozenset[str]] = frozenset({"start", "end", "quote"})
_CLAUSE_KEY_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


@dataclass(frozen=True, slots=True)
class RejectedClause:
    clause_key: str
    reason: str


@dataclass(frozen=True, slots=True)
class ParsedExtraction:
    """抽取校验结果；`summary` 可直接写入 `extraction_summary`。"""

    clauses: tuple[ExtractedClause, ...]
    ambiguities: tuple[ExtractionAmbiguity, ...]
    rejected: tuple[RejectedClause, ...]
    summary: Mapping[str, Any] = field(default_factory=dict)


def normalize_nfc(text: str) -> str:
    """NFC 规范化（span 的唯一基准；存储仍用原文，校验用本函数输出）。"""
    return normalize("NFC", text)


def parse_scaled(value: object, scale: object) -> int:
    """`{value, scale}` → 标度整数；只接受十进制字符串/整数，拒绝 float/科学计数法。

    `value="15", scale=2` → `1500`（0.15）。任何精度溢出/非数字都 raise ValueError。
    """
    if isinstance(scale, bool) or not isinstance(scale, int):
        raise ValueError("scale 必须是整数")
    if not 0 <= scale <= MAX_THRESHOLD_SCALE:
        raise ValueError(f"scale 必须在 0~{MAX_THRESHOLD_SCALE}")
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("value 必须是十进制字符串或整数")
    raw = str(value).strip()
    if not raw:
        raise ValueError("value 不能为空")
    try:
        number = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f"value 不是十进制数: {value!r}") from exc
    if not number.is_finite():
        raise ValueError("value 必须是有限数")
    scaled = number.scaleb(scale)
    if scaled != scaled.to_integral_value():
        raise ValueError(f"value 的小数位超过 scale={scale}")
    return int(scaled)


def validate_rule_threshold(
    rule_type: str,
    *,
    threshold_units: int,
    threshold_scale: int,
    threshold_max_units: int | None,
    threshold_max_scale: int | None,
) -> None:
    """阈值域校验：`between` 必须有上下限且不倒置；比例 |v|≤1、计数/天数为非负。"""
    spec = get_rule_type(rule_type)
    if not 0 <= threshold_scale <= MAX_THRESHOLD_SCALE:
        raise ValueError("threshold.scale 必须在 0~8")
    if spec.operator == "between":
        if threshold_max_units is None or threshold_max_scale is None:
            raise ValueError(f"{rule_type} 是 between，必须提供 threshold_max")
        if not 0 <= threshold_max_scale <= MAX_THRESHOLD_SCALE:
            raise ValueError("threshold_max.scale 必须在 0~8")
        lower = Decimal(threshold_units).scaleb(-threshold_scale)
        upper = Decimal(threshold_max_units).scaleb(-threshold_max_scale)
        if lower > upper:
            raise ValueError(f"{rule_type} 上下限倒置")
        _reject_fractional_unit(spec, "上限", upper)
    elif threshold_max_units is not None or threshold_max_scale is not None:
        raise ValueError(f"{rule_type} 不接受 threshold_max")

    value = Decimal(threshold_units).scaleb(-threshold_scale)
    _validate_unit_range(spec, value)
    _reject_fractional_unit(spec, "阈值", value)


def _reject_fractional_unit(spec: RuleTypeSpec, label: str, raw: Decimal) -> None:
    """计数/天数特征（scale=0）只接受整数，否则评估 rescale 会因精度不足失败。"""
    if spec.unit in {"count", "days"} and raw != raw.to_integral_value():
        unit_text = "天" if spec.unit == "days" else "次"
        raise ValueError(f"{spec.rule_type} 的{label}必须是整数{unit_text}")


def _validate_unit_range(spec: RuleTypeSpec, value: Decimal) -> None:
    if spec.unit == "ratio":
        if abs(value) > 1:
            raise ValueError(f"{spec.rule_type} 比例阈值必须在 -1~1")
    elif value < 0:
        raise ValueError(f"{spec.rule_type} 的 {spec.unit} 阈值不能为负")


def validate_sample_min(sample_min: object) -> int:
    """样本门槛：1~1000 的整数（bool 拒绝）。"""
    if isinstance(sample_min, bool) or not isinstance(sample_min, int):
        raise ValueError("sample_min 必须是整数")
    if not 1 <= sample_min <= MAX_SAMPLE_MIN:
        raise ValueError(f"sample_min 必须在 1~{MAX_SAMPLE_MIN}")
    return sample_min


def validate_explanation(explanation: object) -> str | None:
    """解释文本 ≤1000 code points；空串按 None 处理。"""
    if explanation is None:
        return None
    if not isinstance(explanation, str):
        raise ValueError("explanation 必须是字符串")
    text = explanation.strip()
    if not text:
        return None
    if len(text) > MAX_EXPLANATION_CHARS:
        raise ValueError(f"explanation 不得超过 {MAX_EXPLANATION_CHARS} 个字符")
    return text


def _decimal_of(value: object, field_name: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"rule_params.{field_name} 非法")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        try:
            number = Decimal(value.strip())
        except InvalidOperation as exc:
            raise ValueError(f"rule_params.{field_name} 不是十进制数") from exc
        if not number.is_finite():
            raise ValueError(f"rule_params.{field_name} 必须是有限数")
        return number
    raise ValueError(f"rule_params.{field_name} 必须是字符串或整数")


def validate_rule_params_values(
    rule_type: str, rule_params: Mapping[str, object] | None
) -> dict[str, Any] | None:
    """R08 三字段的值域校验：`stop_pct<0`、`target_pct>0`、`horizon_bars>0`。

    结构（谁能带、必须带哪些键）由 `stock_contracts.strategy_rules.validate_rule_params`
    守；本函数只做值域，并把 `horizon_bars` 归一为 int。
    """
    validate_rule_params(rule_type, rule_params)
    if not rule_params:
        return None
    if rule_type != STOP_LOSS_RULE_TYPE:  # pragma: no cover - validate_rule_params 已拦截
        raise ValueError(f"{rule_type} 不允许携带 rule_params")
    stop = _decimal_of(rule_params["stop_pct"], "stop_pct")
    target = _decimal_of(rule_params["target_pct"], "target_pct")
    horizon_raw = rule_params["horizon_bars"]
    if isinstance(horizon_raw, bool) or not isinstance(horizon_raw, (int, str)):
        raise ValueError("rule_params.horizon_bars 必须是整数")
    try:
        horizon = int(str(horizon_raw))
    except ValueError as exc:
        raise ValueError("rule_params.horizon_bars 必须是整数") from exc
    if stop >= 0:
        raise ValueError("rule_params.stop_pct 必须为负数")
    if target <= 0:
        raise ValueError("rule_params.target_pct 必须为正数")
    if horizon <= 0:
        raise ValueError("rule_params.horizon_bars 必须大于 0")
    return {
        "stop_pct": str(rule_params["stop_pct"]),
        "target_pct": str(rule_params["target_pct"]),
        "horizon_bars": horizon,
    }


def _clause_reject(clause_key: str, reason: str) -> RejectedClause:
    return RejectedClause(clause_key=clause_key, reason=reason)


def _parse_int_span(raw: object, *, text_length: int) -> tuple[int, int]:
    if not isinstance(raw, Mapping) or set(raw) - _SPAN_KEYS:
        raise ValueError("span 结构非法")
    start = raw.get("start")
    end = raw.get("end")
    if isinstance(start, bool) or isinstance(end, bool):
        raise ValueError("span 必须是整数偏移")
    if not isinstance(start, int) or not isinstance(end, int):
        raise ValueError("span 必须是整数偏移")
    if start < 0 or end <= start or end > text_length:
        raise ValueError("span 越界")
    return start, end


def _parse_ambiguity_span(raw: object, *, text_length: int) -> ExtractionSpan:
    start, end = _parse_int_span(raw, text_length=text_length)
    if isinstance(raw, Mapping) and raw.get("quote") not in (None, ""):
        raise ValueError("ambiguity span 不接受 quote")
    return ExtractionSpan(start=start, end=end, quote="")


def _parse_clause_span(raw: object, *, text: str) -> ExtractionSpan:
    """clause 的 span：偏移正确即用偏移；否则以 `quote` 原文锚点重新定位。

    模型（尤其小模型）经常给出与原文档无关的占位偏移，却能把 quote 逐字抄对。
    这里把 **quote 当作唯一可信定位**：`text[start:end] == quote` 直接采纳；
    不相等时要求 quote 在正文中唯一出现，用其真实区间替代；找不到/不唯一仍拒绝。
    """
    if not isinstance(raw, Mapping) or set(raw) - _SPAN_KEYS:
        raise ValueError("span 结构非法")
    quote = raw.get("quote")
    if not isinstance(quote, str) or not quote:
        raise ValueError("span.quote 不能为空")
    start = raw.get("start")
    end = raw.get("end")
    if isinstance(start, bool) or isinstance(end, bool):
        raise ValueError("span 必须是整数偏移")
    if not isinstance(start, int) or not isinstance(end, int):
        raise ValueError("span 必须是整数偏移")
    if 0 <= start < end <= len(text) and text[start:end] == quote:
        return ExtractionSpan(start=start, end=end, quote=quote)
    found = text.find(quote)
    if found < 0 or text.find(quote, found + 1) >= 0:
        raise ValueError("span.quote 与原文不一致")
    return ExtractionSpan(start=found, end=found + len(quote), quote=quote)


def _parse_clause(raw: Mapping[str, Any], *, text: str) -> ExtractedClause:
    # `sample_min` 允许缺省（模型常省略无样本要求的条款），由后端补 1；其余 8 个字段必须齐全。
    keys = set(raw)
    if keys - _CLAUSE_KEYS:
        raise ValueError("clause 含未定义字段")
    if _CLAUSE_KEYS - keys - {"sample_min"}:
        raise ValueError("clause 缺少必备字段")
    clause_key = raw.get("clause_key")
    if not isinstance(clause_key, str) or not _CLAUSE_KEY_RE.match(clause_key):
        raise ValueError("clause_key 非法")
    span = _parse_clause_span(raw.get("span"), text=text)

    rule_type = raw.get("rule_type")
    if not isinstance(rule_type, str):
        raise ValueError("rule_type 必须是字符串")
    spec = _get_spec(rule_type)

    threshold = raw.get("threshold")
    if not isinstance(threshold, Mapping) or set(threshold) != _SCALED_KEYS:
        raise ValueError("threshold 结构非法")
    threshold_units = parse_scaled(threshold.get("value"), threshold.get("scale"))
    threshold_scale = int(threshold.get("scale", 0))
    threshold_max_units: int | None = None
    threshold_max_scale: int | None = None
    threshold_max = raw.get("threshold_max")
    if threshold_max is not None:
        if not isinstance(threshold_max, Mapping) or set(threshold_max) != _SCALED_KEYS:
            raise ValueError("threshold_max 结构非法")
        threshold_max_units = parse_scaled(threshold_max.get("value"), threshold_max.get("scale"))
        threshold_max_scale = int(threshold_max.get("scale", 0))
    validate_rule_threshold(
        spec.rule_type,
        threshold_units=threshold_units,
        threshold_scale=threshold_scale,
        threshold_max_units=threshold_max_units,
        threshold_max_scale=threshold_max_scale,
    )

    sample_min = validate_sample_min(raw.get("sample_min", 1))
    rule_params = validate_rule_params_values(spec.rule_type, raw.get("rule_params"))
    explanation = validate_explanation(raw.get("explanation"))

    confidence = raw.get("confidence_ppm")
    if confidence is not None:
        if isinstance(confidence, bool) or not isinstance(confidence, int):
            raise ValueError("confidence_ppm 必须是整数")
        if not 0 <= confidence <= 1_000_000:
            raise ValueError("confidence_ppm 必须在 0~1000000")

    return ExtractedClause(
        clause_key=clause_key,
        span=span,
        confidence_ppm=confidence,
        rule_type=spec.rule_type,
        threshold_units=threshold_units,
        threshold_scale=threshold_scale,
        threshold_max_units=threshold_max_units,
        threshold_max_scale=threshold_max_scale,
        sample_min=sample_min,
        rule_params=rule_params,
        explanation=explanation,
    )


def _get_spec(rule_type: str) -> RuleTypeSpec:
    try:
        return get_rule_type(rule_type)
    except KeyError as exc:
        raise ValueError(f"未注册的 rule_type: {rule_type}") from exc


def _parse_ambiguity(raw: object, *, text_length: int) -> ExtractionAmbiguity | None:
    if not isinstance(raw, Mapping) or set(raw) - {"span", "reason"}:
        return None
    reason = raw.get("reason")
    if not isinstance(reason, str):
        return None
    reason = reason.strip()
    if not reason or len(reason) > MAX_AMBIGUITY_REASON_CHARS:
        return None
    try:
        span = _parse_ambiguity_span(raw.get("span"), text_length=text_length)
    except ValueError:
        return None
    return ExtractionAmbiguity(span=span, reason=reason)


def parse_extraction(payload: Mapping[str, Any], *, content_md: str) -> ParsedExtraction:
    """严格解析 `strategy_extract.v1`；顶层不合法 raise ValueError（整批失败）。"""
    text = normalize_nfc(content_md)
    if not isinstance(payload, Mapping) or set(payload) - _TOP_KEYS:
        raise ValueError("抽取 payload 含未定义字段")
    if payload.get("schema_version") != EXTRACTION_SCHEMA_VERSION:
        raise ValueError("schema_version 必须是 strategy_extract.v1")
    raw_clauses = payload.get("clauses")
    if not isinstance(raw_clauses, list):
        raise ValueError("clauses 必须是数组")
    if len(raw_clauses) > EXTRACTION_MAX_CLAUSES:
        raise ValueError(f"clauses 不得超过 {EXTRACTION_MAX_CLAUSES} 条")
    raw_ambiguities = payload.get("ambiguities")
    if raw_ambiguities is None:
        raw_ambiguities = []
    if not isinstance(raw_ambiguities, list):
        raise ValueError("ambiguities 必须是数组")

    accepted: list[ExtractedClause] = []
    rejected: list[RejectedClause] = []
    for item in raw_clauses:
        if not isinstance(item, Mapping):
            rejected.append(_clause_reject("", REJECT_SCHEMA))
            continue
        clause_key = item.get("clause_key")
        key_text = clause_key if isinstance(clause_key, str) else ""
        try:
            accepted.append(_parse_clause(item, text=text))
        except ValueError as exc:
            rejected.append(_clause_reject(key_text, _reject_reason(str(exc))))

    deduped, duplicates = _dedupe(accepted)
    rejected.extend(duplicates)

    ambiguities = [
        parsed
        for raw in raw_ambiguities
        if (parsed := _parse_ambiguity(raw, text_length=len(text))) is not None
    ]
    needs_review = sum(
        1
        for clause in deduped
        if clause.confidence_ppm is None or clause.confidence_ppm < EXTRACTION_REVIEW_CONFIDENCE_PPM
    )
    return ParsedExtraction(
        clauses=tuple(deduped),
        ambiguities=tuple(ambiguities),
        rejected=tuple(rejected),
        summary=_summary(len(raw_clauses), deduped, rejected, needs_review),
    )


def _dedupe(
    clauses: list[ExtractedClause],
) -> tuple[list[ExtractedClause], list[RejectedClause]]:
    """同 `clause_key` 取置信度高者；其余进拒绝清单（设计 §6.3 第 5 步）。"""
    best: dict[str, ExtractedClause] = {}
    rejected: list[RejectedClause] = []
    order: list[str] = []
    for clause in clauses:
        current = best.get(clause.clause_key)
        if current is None:
            best[clause.clause_key] = clause
            order.append(clause.clause_key)
            continue
        rejected.append(_clause_reject(clause.clause_key, REJECT_DUPLICATE_CLAUSE_KEY))
        if (clause.confidence_ppm or 0) > (current.confidence_ppm or 0):
            best[clause.clause_key] = clause
    return [best[key] for key in order], rejected


def _reject_reason(message: str) -> str:
    if "span" in message:
        return REJECT_SPAN_MISMATCH
    if "rule_type" in message:
        return REJECT_UNKNOWN_RULE_TYPE
    if "sample_min" in message:
        return REJECT_INVALID_SAMPLE_MIN
    if "rule_params" in message:
        return REJECT_INVALID_RULE_PARAMS
    if "threshold" in message or "比例" in message or "阈值" in message or "上下限" in message:
        return REJECT_INVALID_THRESHOLD
    if "scale" in message or "十进制" in message:
        return REJECT_INVALID_THRESHOLD
    return REJECT_SCHEMA


def _summary(
    total: int,
    accepted: list[ExtractedClause],
    rejected: list[RejectedClause],
    needs_review: int,
) -> dict[str, Any]:
    reasons: dict[str, int] = {}
    for item in rejected:
        reasons[item.reason] = reasons.get(item.reason, 0) + 1
    return {
        "clauses_total": total,
        "accepted": len(accepted),
        "rejected": len(rejected),
        "needs_review": needs_review,
        "rejected_reasons": reasons,
    }


__all__ = [
    "MAX_AMBIGUITY_REASON_CHARS",
    "MAX_EXPLANATION_CHARS",
    "MAX_SAMPLE_MIN",
    "MAX_THRESHOLD_SCALE",
    "REJECT_DUPLICATE_CLAUSE_KEY",
    "REJECT_INVALID_RULE_PARAMS",
    "REJECT_INVALID_SAMPLE_MIN",
    "REJECT_INVALID_THRESHOLD",
    "REJECT_SCHEMA",
    "REJECT_SPAN_MISMATCH",
    "REJECT_UNKNOWN_RULE_TYPE",
    "ParsedExtraction",
    "RejectedClause",
    "normalize_nfc",
    "parse_extraction",
    "parse_scaled",
    "validate_explanation",
    "validate_rule_params_values",
    "validate_rule_threshold",
    "validate_sample_min",
]
