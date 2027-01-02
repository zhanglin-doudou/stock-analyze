"""大批量 IN 查询的分批原语（规避 asyncpg 32767 绑定参数上限）。

5 万笔级用户的重计算 job（build_trade_context / insights / trade_flags）会按
`dedupe_key` 列表做 `IN (...)`；一次性绑定 5 万个参数会触发 asyncpg
`the number of query arguments cannot exceed 32767` 导致 job INTERNAL_ERROR。
统一按 `IN_BATCH_SIZE` 分批执行，其余绑定参数只占少量余量。
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence

#: 单条 IN 语句的键数量上限（远低于 asyncpg 32767，给同语句的其它绑定参数留余量）。
IN_BATCH_SIZE = 4000


def chunked[T](values: Sequence[T], size: int = IN_BATCH_SIZE) -> Iterator[Sequence[T]]:
    """把序列切成不超过 `size` 的批次（空序列不产出批次）。"""
    if size <= 0:
        raise ValueError("size 必须为正整数")
    for start in range(0, len(values), size):
        yield values[start : start + size]


__all__ = ["IN_BATCH_SIZE", "chunked"]
