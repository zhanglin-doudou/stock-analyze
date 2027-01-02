"""大 IN 分批原语单测（规避 asyncpg 32767 绑定参数上限）。"""

from __future__ import annotations

import pytest
from stock_platform.batching import IN_BATCH_SIZE, chunked


def test_chunked_covers_all_values_without_exceeding_limit() -> None:
    values = list(range(10_000))
    batches = list(chunked(values))
    assert len(batches) == 3
    assert all(len(batch) <= IN_BATCH_SIZE for batch in batches)
    assert [item for batch in batches for item in batch] == values


def test_chunked_empty_and_invalid_size() -> None:
    assert list(chunked([])) == []
    with pytest.raises(ValueError):
        list(chunked([1, 2], 0))
