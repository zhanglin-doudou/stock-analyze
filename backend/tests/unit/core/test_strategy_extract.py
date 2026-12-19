"""core 策略抽取纯函数单测（T-CS-16b）。"""

from __future__ import annotations

import pytest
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
        _payload(clauses=[low, high], ambiguities=[{"span": {"start": 0, "end": 2}, "reason": "口径"}]),
        content_md=TEXT,
    )
    assert len(parsed.clauses) == 1
    assert parsed.clauses[0].threshold_units == 15
    assert parsed.ambiguities and parsed.ambiguities[0].reason == "口径"
    assert parsed.rejected[0].reason == REJECT_DUPLICATE_CLAUSE_KEY
    assert parsed.summary["accepted"] == 1
    assert parsed.summary["rejected"] == 1


def test_parse_extraction_needs_review() -> None:
    parsed = parse_extraction(
        _payload(clauses=[_clause(confidence_ppm=None)]), content_md=TEXT
    )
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
