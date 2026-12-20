"""目录完整性守卫（纯函数，设计 v1.3 §4.2）。"""

from __future__ import annotations

from stock_platform.benchmark_catalog import evaluate_guard


def test_first_sync_passes() -> None:
    passed, status, _ = evaluate_guard(
        new_entity_count=100, previous_entity_count=0, tombstone_candidates=0
    )
    assert passed is True
    assert status == "first_sync"


def test_entity_drop_below_80pct_fails() -> None:
    passed, status, _ = evaluate_guard(
        new_entity_count=79, previous_entity_count=100, tombstone_candidates=0
    )
    assert passed is False
    assert status == "failed_entity_drop"


def test_entity_drop_at_80pct_passes() -> None:
    passed, status, _ = evaluate_guard(
        new_entity_count=80, previous_entity_count=100, tombstone_candidates=0
    )
    assert passed is True
    assert status == "ok"


def test_tombstone_spike_above_20pct_fails() -> None:
    passed, status, _ = evaluate_guard(
        new_entity_count=100, previous_entity_count=100, tombstone_candidates=21
    )
    assert passed is False
    assert status == "failed_tombstone_spike"


def test_tombstone_spike_at_20pct_passes() -> None:
    passed, _status, _ = evaluate_guard(
        new_entity_count=100, previous_entity_count=100, tombstone_candidates=20
    )
    assert passed is True


def test_guard_override_passes_and_marks_reason() -> None:
    passed, status, reason = evaluate_guard(
        new_entity_count=1,
        previous_entity_count=100,
        tombstone_candidates=90,
        guard_override=True,
    )
    assert passed is True
    assert status == "override"
    assert "guard_override" in reason
