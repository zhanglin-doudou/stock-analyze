"""累积收益链式复利与基期=100 归一（core 纯函数，设计 v1.3 §3.3/§3.6）。"""

from __future__ import annotations

from stock_core.benchmark import (
    compound_returns,
    format_index,
    format_pct,
    normalize_to_base,
)


def test_compound_before_base_is_none_and_base_is_zero() -> None:
    out = compound_returns([100_000_000, 200_000_000, 300_000_000], start_index=1)
    assert out == [None, 0, 300_000_000]


def test_compound_geometric_product() -> None:
    # D1 r=-4%, D2 r=-1.980198% → C ≈ -5.9010%（-5.900990 × 1e8）
    out = compound_returns([None, -4_000_000, -1_980_198], start_index=0)
    assert out[0] == 0
    assert out[1] == -4_000_000
    assert out[2] == -5_900_990


def test_compound_empty_and_out_of_range() -> None:
    assert compound_returns([], start_index=0) == []
    assert compound_returns([1, 2], start_index=5) == [None, None]
    assert compound_returns([1_000_000, 2_000_000], start_index=-3) == [0, 2_000_000]


def test_compound_break_on_none_keeps_tail_none() -> None:
    out = compound_returns([0, 10_000_000, None, 10_000_000], start_index=0)
    assert out[0] == 0
    assert out[1] == 10_000_000
    assert out[2] is None
    assert out[3] is None


def test_compound_base_input_none_forced_zero() -> None:
    out = compound_returns([None, 10_000_000], start_index=0)
    assert out[0] == 0
    assert out[1] == 10_000_000


def test_normalize_to_base_rounds_half_up() -> None:
    assert normalize_to_base(101_000, 100_000) == 10_100
    assert normalize_to_base(99_000, 100_000) == 9_900
    assert normalize_to_base(100_000, 100_000) == 10_000
    # 1/3 → 33.33（1e2 标度 = 3333）
    assert normalize_to_base(1, 3) == 3333


def test_normalize_to_base_bad_values() -> None:
    assert normalize_to_base(None, 100) is None
    assert normalize_to_base(100, None) is None
    assert normalize_to_base(0, 100) is None
    assert normalize_to_base(100, 0) is None
    assert normalize_to_base(-1, 100) is None


def test_format_index_and_pct() -> None:
    assert format_index(10_000) == "100.00"
    assert format_index(9_410) == "94.10"
    assert format_index(-50) == "-0.50"
    assert format_index(None) is None

    assert format_pct(0) == "0.00%"
    assert format_pct(1_000_000) == "+1.00%"
    assert format_pct(-1_000_000) == "-1.00%"
    assert format_pct(None) is None
