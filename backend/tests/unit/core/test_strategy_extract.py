"""core 策略抽取纯函数单测（T-CS-16b）。"""

from __future__ import annotations

import pytest
from stock_contracts.strategy_rules import RULE_TYPES
from stock_contracts.strategy_templates import TEMPLATE_BY_CODE
from stock_core.strategy_extract import (
    REJECT_DUPLICATE_CLAUSE_KEY,
    REJECT_INVALID_RULE_PARAMS,
    REJECT_INVALID_SAMPLE_MIN,
    REJECT_INVALID_THRESHOLD,
    REJECT_SCHEMA,
    REJECT_SPAN_MISMATCH,
    REJECT_UNKNOWN_RULE_TYPE,
    normalize_nfc,
    parse_extraction,
    parse_scaled,
    validate_explanation,
    validate_rule_params_values,
    validate_rule_threshold,
    validate_sample_min,
)

TEXT = "单票仓位不超过总资产的15%"


def _clause(**overrides: object) -> dict[str, object]:
    clause: dict[str, object] = {
        "clause_key": "c1",
        "span": {"start": 0, "end": 3, "quote": TEXT[0:3]},
        "confidence_ppm": 900000,
        "rule_type": "max_single_position_weight",
        "threshold": {"value": "0.15", "scale": 2},
        "threshold_max": None,
        "sample_min": 10,
        "rule_params": None,
        "explanation": "仓位上限",
    }
    clause.update(overrides)
    return clause


def _payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema_version": "strategy_extract.v1",
        "clauses": [_clause()],
        "ambiguities": [],
    }
    payload.update(overrides)
    return payload


def test_normalize_nfc() -> None:
    assert normalize_nfc("e\u0301") == "\u00e9"


@pytest.mark.parametrize(
    ("value", "scale", "expected"),
    [("15", 2, 1500), ("0.15", 2, 15), ("-8", 0, -8), (20, 0, 20)],
)
def test_parse_scaled_ok(value: object, scale: int, expected: int) -> None:
    assert parse_scaled(value, scale) == expected


@pytest.mark.parametrize(
    ("value", "scale"),
    [
        ("1.234", 2),
        ("", 2),
        ("abc", 2),
        (True, 2),
        (1.5, 2),
        ("NaN", 2),
        ("Infinity", 2),
        ("1", 9),
        ("1", True),
        ("1", "2"),
    ],
)
def test_parse_scaled_rejects(value: object, scale: object) -> None:
    with pytest.raises(ValueError):
        parse_scaled(value, scale)


def test_validate_threshold_rejects_fractional_days() -> None:
    """R08 阈值单位是天：0.08 天这类小数会让评估 rescale 精度失败，必须在抽取期拒绝。"""
    validate_rule_threshold(
        "stop_loss_execution",
        threshold_units=2,
        threshold_scale=0,
        threshold_max_units=None,
        threshold_max_scale=None,
    )
    with pytest.raises(ValueError, match="整数天"):
        validate_rule_threshold(
            "stop_loss_execution",
            threshold_units=8,
            threshold_scale=2,
            threshold_max_units=None,
            threshold_max_scale=None,
        )


def test_validate_threshold_between_and_ranges() -> None:
    validate_rule_threshold(
        "position_ratio_range",
        threshold_units=20,
        threshold_scale=2,
        threshold_max_units=80,
        threshold_max_scale=2,
    )
    with pytest.raises(ValueError):
        validate_rule_threshold(
            "position_ratio_range",
            threshold_units=20,
            threshold_scale=2,
            threshold_max_units=None,
            threshold_max_scale=None,
        )
    with pytest.raises(ValueError):
        validate_rule_threshold(
            "position_ratio_range",
            threshold_units=80,
            threshold_scale=2,
            threshold_max_units=20,
            threshold_max_scale=2,
        )
    with pytest.raises(ValueError):
        validate_rule_threshold(
            "position_ratio_range",
            threshold_units=20,
            threshold_scale=9,
            threshold_max_units=80,
            threshold_max_scale=2,
        )
    with pytest.raises(ValueError):
        validate_rule_threshold(
            "position_ratio_range",
            threshold_units=20,
            threshold_scale=2,
            threshold_max_units=80,
            threshold_max_scale=9,
        )
    with pytest.raises(ValueError):
        validate_rule_threshold(
            "min_cash_ratio",
            threshold_units=20,
            threshold_scale=2,
            threshold_max_units=80,
            threshold_max_scale=2,
        )
    with pytest.raises(ValueError):
        validate_rule_threshold(
            "min_cash_ratio",
            threshold_units=200,
            threshold_scale=2,
            threshold_max_units=None,
            threshold_max_scale=None,
        )
    with pytest.raises(ValueError):
        validate_rule_threshold(
            "min_holding_period",
            threshold_units=-1,
            threshold_scale=0,
            threshold_max_units=None,
            threshold_max_scale=None,
        )


def test_sample_and_explanation() -> None:
    assert validate_sample_min(3) == 3
    with pytest.raises(ValueError):
        validate_sample_min(0)
    with pytest.raises(ValueError):
        validate_sample_min(True)
    assert validate_explanation("  理由 ") == "理由"
    assert validate_explanation("   ") is None
    assert validate_explanation(None) is None
    with pytest.raises(ValueError):
        validate_explanation(123)
    with pytest.raises(ValueError):
        validate_explanation("x" * 1001)


def test_rule_params_values() -> None:
    params = {"stop_pct": "-8", "target_pct": "20", "horizon_bars": "60"}
    assert validate_rule_params_values("stop_loss_execution", params) == {
        "stop_pct": "-8",
        "target_pct": "20",
        "horizon_bars": 60,
    }
    assert validate_rule_params_values("min_cash_ratio", None) is None
    assert validate_rule_params_values(
        "stop_loss_execution", {"stop_pct": -8, "target_pct": 20, "horizon_bars": 60}
    ) == {"stop_pct": "-8", "target_pct": "20", "horizon_bars": 60}
    with pytest.raises(ValueError):
        validate_rule_params_values(
            "stop_loss_execution",
            {"stop_pct": True, "target_pct": "20", "horizon_bars": 60},
        )
    with pytest.raises(ValueError):
        validate_rule_params_values(
            "stop_loss_execution",
            {"stop_pct": "-8", "target_pct": "20", "horizon_bars": 1.5},
        )
    with pytest.raises(ValueError):
        validate_rule_params_values("min_cash_ratio", {"stop_pct": "-1"})
    with pytest.raises(ValueError):
        validate_rule_params_values(
            "stop_loss_execution",
            {"stop_pct": "8", "target_pct": "20", "horizon_bars": 60},
        )
    with pytest.raises(ValueError):
        validate_rule_params_values(
            "stop_loss_execution",
            {"stop_pct": "-8", "target_pct": "-20", "horizon_bars": 60},
        )
    with pytest.raises(ValueError):
        validate_rule_params_values(
            "stop_loss_execution",
            {"stop_pct": "-8", "target_pct": "20", "horizon_bars": 0},
        )
    with pytest.raises(ValueError):
        validate_rule_params_values(
            "stop_loss_execution",
            {"stop_pct": "-8", "target_pct": "20", "horizon_bars": True},
        )
    with pytest.raises(ValueError):
        validate_rule_params_values(
            "stop_loss_execution",
            {"stop_pct": "-8", "target_pct": "20", "horizon_bars": "x"},
        )
    with pytest.raises(ValueError):
        validate_rule_params_values(
            "stop_loss_execution",
            {"stop_pct": "-8.0.0", "target_pct": "20", "horizon_bars": 60},
        )


def test_parse_extraction_happy_path_and_dedupe() -> None:
    high = _clause(confidence_ppm=990000)
    low = _clause(threshold={"value": "0.2", "scale": 2}, confidence_ppm=100)
    parsed = parse_extraction(
        _payload(
            clauses=[low, high], ambiguities=[{"span": {"start": 0, "end": 2}, "reason": "口径"}]
        ),
        content_md=TEXT,
    )
    assert len(parsed.clauses) == 1
    assert parsed.clauses[0].threshold_units == 15
    assert parsed.ambiguities and parsed.ambiguities[0].reason == "口径"
    assert parsed.rejected[0].reason == REJECT_DUPLICATE_CLAUSE_KEY
    assert parsed.summary["accepted"] == 1
    assert parsed.summary["rejected"] == 1


def test_parse_extraction_needs_review() -> None:
    parsed = parse_extraction(_payload(clauses=[_clause(confidence_ppm=None)]), content_md=TEXT)
    assert parsed.summary["needs_review"] == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"schema_version": "strategy_extract.v1", "clauses": [], "extra": 1},
        {"schema_version": "v2", "clauses": []},
        {"schema_version": "strategy_extract.v1", "clauses": {}},
        {"schema_version": "strategy_extract.v1", "clauses": [], "ambiguities": {}},
    ],
)
def test_parse_extraction_top_level_rejected(payload: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        parse_extraction(payload, content_md=TEXT)


def test_parse_extraction_too_many_clauses() -> None:
    with pytest.raises(ValueError):
        parse_extraction(_payload(clauses=[_clause()] * 201), content_md=TEXT)


def test_parse_extraction_clause_rejections() -> None:
    cases = [
        ("not-a-mapping", REJECT_SCHEMA),
        (_clause(extra_field=1), REJECT_SCHEMA),
        (_clause(clause_key="bad key!"), REJECT_SCHEMA),
        (_clause(span={"start": 0, "end": 3}), REJECT_SPAN_MISMATCH),
        (_clause(span={"start": True, "end": 3, "quote": "x"}), REJECT_SPAN_MISMATCH),
        (_clause(span={"start": 0, "end": 3, "quote": "不匹配"}), REJECT_SPAN_MISMATCH),
        (_clause(span={"start": 0, "end": 999, "quote": "x"}), REJECT_SPAN_MISMATCH),
        (_clause(rule_type=123), REJECT_UNKNOWN_RULE_TYPE),
        (_clause(rule_type="unknown_rule"), REJECT_UNKNOWN_RULE_TYPE),
        (_clause(threshold={"value": "1"}), REJECT_INVALID_THRESHOLD),
        (_clause(threshold={"value": "1", "scale": "2"}), REJECT_INVALID_THRESHOLD),
        (_clause(threshold_max={"value": "1", "scale": "2"}), REJECT_INVALID_THRESHOLD),
        (_clause(sample_min=0), REJECT_INVALID_SAMPLE_MIN),
        (
            _clause(
                rule_type="stop_loss_execution",
                threshold={"value": "1", "scale": 0},
                rule_params={"stop_pct": "1", "target_pct": "2", "horizon_bars": 5},
            ),
            REJECT_INVALID_RULE_PARAMS,
        ),
    ]
    for clause, expected in cases:
        parsed = parse_extraction(_payload(clauses=[clause]), content_md=TEXT)
        assert parsed.clauses == ()
        assert parsed.rejected[0].reason == expected, clause


def test_parse_extraction_sample_min_defaults_to_one() -> None:
    """模型省略 `sample_min` 时后端补 1（无样本要求），其余字段仍必须齐全。"""
    clause = _clause()
    del clause["sample_min"]

    parsed = parse_extraction(_payload(clauses=[clause]), content_md=TEXT)

    assert parsed.rejected == ()
    assert parsed.clauses[0].sample_min == 1


@pytest.mark.parametrize(
    "missing",
    [
        "clause_key",
        "span",
        "confidence_ppm",
        "rule_type",
        "threshold",
        "threshold_max",
        "rule_params",
        "explanation",
    ],
)
def test_parse_extraction_other_missing_fields_rejected(missing: str) -> None:
    clause = _clause()
    del clause[missing]

    parsed = parse_extraction(_payload(clauses=[clause]), content_md=TEXT)

    assert parsed.clauses == ()
    assert parsed.rejected[0].reason == REJECT_SCHEMA


def test_parse_extraction_quote_anchor_recovers_wrong_offsets() -> None:
    """模型偏移不可信但 quote 逐字且唯一时，按 quote 真实区间落 span。"""
    for span in (
        {"start": 5, "end": 6, "quote": "仓位"},
        {"start": 0, "end": 999, "quote": "仓位"},
    ):
        parsed = parse_extraction(_payload(clauses=[_clause(span=span)]), content_md=TEXT)
        assert parsed.rejected == (), span
        clause = parsed.clauses[0]
        assert (clause.span.start, clause.span.end) == (2, 4)
        assert TEXT[clause.span.start : clause.span.end] == clause.span.quote


def test_parse_extraction_ambiguous_quote_rejected() -> None:
    """quote 在正文中不唯一时不做猜测，按 SPAN_MISMATCH 拒绝。"""
    text = "仓位不超过15%；仓位不超过15%"
    clause = _clause(span={"start": 3, "end": 5, "quote": "仓位"})

    parsed = parse_extraction(_payload(clauses=[clause]), content_md=text)

    assert parsed.clauses == ()
    assert parsed.rejected[0].reason == REJECT_SPAN_MISMATCH


def test_parse_extraction_confidence_and_explanation_branches() -> None:
    for clause in (
        _clause(confidence_ppm=True),
        _clause(confidence_ppm=1_000_001),
        _clause(explanation=123),
    ):
        parsed = parse_extraction(_payload(clauses=[clause]), content_md=TEXT)
        assert parsed.clauses == ()
        assert parsed.rejected[0].reason == REJECT_SCHEMA


def test_parse_extraction_ambiguity_filtered() -> None:
    payload = _payload(
        clauses=[],
        ambiguities=[
            "bad",
            {"span": {"start": 0, "end": 1}, "reason": "   "},
            {"span": {"start": 0, "end": 1}, "reason": "ok", "extra": 1},
            {"span": {"start": 0, "end": 0}, "reason": "ok"},
            {"span": {"start": 0, "end": 1, "quote": "x"}, "reason": "ok"},
            {"span": "x", "reason": "ok"},
            {"span": {"start": True, "end": 1}, "reason": "ok"},
            {"span": {"start": "0", "end": 1}, "reason": "ok"},
            {"span": {"start": 0, "end": 1}, "reason": "ok"},
            {"span": {"start": 0, "end": 1}, "reason": 1},
            {"span": {"start": 0, "end": 1}, "reason": "x" * 301},
        ],
    )
    parsed = parse_extraction(payload, content_md=TEXT)
    assert len(parsed.ambiguities) == 1


def test_parse_extraction_optional_ambiguities_and_between() -> None:
    between = _clause(
        rule_type="position_ratio_range",
        threshold={"value": "0.2", "scale": 2},
        threshold_max={"value": "0.8", "scale": 2},
    )
    payload = {
        "schema_version": "strategy_extract.v1",
        "clauses": [between],
    }
    parsed = parse_extraction(payload, content_md=TEXT)
    assert parsed.clauses[0].threshold_max_units == 80
    assert parsed.ambiguities == ()

    bad_max = _clause(
        rule_type="position_ratio_range",
        threshold={"value": "0.2", "scale": 2},
        threshold_max={"value": "0.8"},
    )
    parsed = parse_extraction(_payload(clauses=[bad_max]), content_md=TEXT)
    assert parsed.rejected[0].reason == REJECT_INVALID_THRESHOLD

    for clause in (
        _clause(span="x"),
        _clause(span={"start": 0, "end": 3, "quote": TEXT[0:3], "extra": 1}),
        _clause(span={"start": "0", "end": 3, "quote": TEXT[0:3]}),
    ):
        parsed = parse_extraction(_payload(clauses=[clause]), content_md=TEXT)
        assert parsed.rejected[0].reason == REJECT_SPAN_MISMATCH


def test_rule_params_decimal_edge_cases() -> None:
    with pytest.raises(ValueError):
        validate_rule_params_values(
            "stop_loss_execution",
            {"stop_pct": "NaN", "target_pct": "20", "horizon_bars": 60},
        )
    with pytest.raises(ValueError):
        validate_rule_params_values(
            "stop_loss_execution",
            {"stop_pct": 1.5, "target_pct": "20", "horizon_bars": 60},
        )


# (needle, rule_type, value, scale, threshold_max, rule_params)
_TemplateSpec = tuple[str, str, str, int, tuple[str, int] | None, dict[str, object] | None]

_TEMPLATE_SPECS: dict[str, tuple[_TemplateSpec, ...]] = {
    "balanced_v1": (
        ("单票权重", "max_single_position_weight", "0.15", 2, None, None),
        ("行业权重", "max_industry_weight", "0.35", 2, None, None),
        ("现金比例", "min_cash_ratio", "0.10", 2, None, None),
        ("仓位比例", "position_ratio_range", "0.50", 2, ("0.80", 2), None),
        ("买入前 20 日涨幅", "max_pre_entry_return_20d", "0.10", 2, None, None),
        ("连涨天数", "max_consecutive_up_days", "3", 0, None, None),
        ("相对前 20 日最高收盘", "max_distance_from_high_20d", "0.05", 2, None, None),
        ("买入理由完整度", "buy_reason_completeness", "0.80", 2, None, None),
        (
            "止损触达后",
            "stop_loss_execution",
            "1",
            0,
            None,
            {"stop_pct": "-8", "target_pct": "20", "horizon_bars": 60},
        ),
        ("最大 MAE", "max_mae", "-0.10", 2, None, None),
        ("最短持有", "min_holding_period", "5", 0, None, None),
        ("每月买入", "max_trades_per_month", "10", 0, None, None),
    ),
    "trend_following_v1": (
        ("单票权重", "max_single_position_weight", "0.20", 2, None, None),
        ("行业权重", "max_industry_weight", "0.40", 2, None, None),
        ("现金比例", "min_cash_ratio", "0.05", 2, None, None),
        ("仓位比例", "position_ratio_range", "0.60", 2, ("0.90", 2), None),
        ("买入前 20 日涨幅", "max_pre_entry_return_20d", "0.12", 2, None, None),
        ("连涨天数", "max_consecutive_up_days", "4", 0, None, None),
        ("相对前 20 日最高收盘", "max_distance_from_high_20d", "0.08", 2, None, None),
        ("买入理由完整度", "buy_reason_completeness", "0.80", 2, None, None),
        (
            "止损触达后",
            "stop_loss_execution",
            "1",
            0,
            None,
            {"stop_pct": "-8", "target_pct": "20", "horizon_bars": 60},
        ),
        ("最大 MAE", "max_mae", "-0.12", 2, None, None),
        ("最短持有", "min_holding_period", "5", 0, None, None),
        ("每月买入", "max_trades_per_month", "10", 0, None, None),
    ),
    "low_frequency_v1": (
        ("单票权重", "max_single_position_weight", "0.25", 2, None, None),
        ("行业权重", "max_industry_weight", "0.50", 2, None, None),
        ("现金比例", "min_cash_ratio", "0.05", 2, None, None),
        ("仓位比例", "position_ratio_range", "0.40", 2, ("0.80", 2), None),
        ("买入前 20 日涨幅", "max_pre_entry_return_20d", "0.15", 2, None, None),
        ("连涨天数", "max_consecutive_up_days", "5", 0, None, None),
        ("相对前 20 日最高收盘", "max_distance_from_high_20d", "0.10", 2, None, None),
        ("买入理由完整度", "buy_reason_completeness", "0.90", 2, None, None),
        (
            "止损触达后",
            "stop_loss_execution",
            "2",
            0,
            None,
            {"stop_pct": "-10", "target_pct": "30", "horizon_bars": 120},
        ),
        ("最大 MAE", "max_mae", "-0.15", 2, None, None),
        ("最短持有", "min_holding_period", "20", 0, None, None),
        ("每月买入", "max_trades_per_month", "3", 0, None, None),
    ),
}


def _template_payload(code: str) -> tuple[str, dict[str, object]]:
    text = normalize_nfc(TEMPLATE_BY_CODE[code].content_md)
    clauses: list[dict[str, object]] = []
    for index, (needle, rule_type, value, scale, max_value, params) in enumerate(
        _TEMPLATE_SPECS[code], start=1
    ):
        line = next(item for item in text.splitlines() if item.startswith("- ") and needle in item)
        start = text.index(line)
        clauses.append(
            {
                "clause_key": f"c{index:02d}",
                "span": {"start": start, "end": start + len(line), "quote": line},
                "confidence_ppm": 900000,
                "rule_type": rule_type,
                "threshold": {"value": value, "scale": scale},
                "threshold_max": (
                    {"value": max_value[0], "scale": max_value[1]}
                    if max_value is not None
                    else None
                ),
                "sample_min": 6,
                "rule_params": params,
                "explanation": rule_type,
            }
        )
    return text, {
        "schema_version": "strategy_extract.v1",
        "clauses": clauses,
        "ambiguities": [],
    }


@pytest.mark.parametrize("code", sorted(_TEMPLATE_SPECS))
def test_templates_all_12_rule_types_accepted(code: str) -> None:
    """3 份内置模板正文的 12 类规则都能通过 span/阈值/rule_params/去重校验。"""
    text, payload = _template_payload(code)

    parsed = parse_extraction(payload, content_md=text)

    assert parsed.rejected == ()
    assert parsed.summary["accepted"] == 12
    assert {clause.rule_type for clause in parsed.clauses} == {
        spec.rule_type for spec in RULE_TYPES
    }


def test_trend_template_r08_rule_params() -> None:
    text, payload = _template_payload("trend_following_v1")

    parsed = parse_extraction(payload, content_md=text)
    r08 = next(clause for clause in parsed.clauses if clause.rule_type == "stop_loss_execution")

    assert (r08.threshold_units, r08.threshold_scale) == (1, 0)
    assert r08.rule_params == {
        "stop_pct": "-8",
        "target_pct": "20",
        "horizon_bars": 60,
    }
    assert text[r08.span.start : r08.span.end] == r08.span.quote
