"""build_trade_context 前向收益加载分批回归（5 万笔不得触发 asyncpg 32767 参数上限）。"""

from __future__ import annotations

import uuid

from sqlalchemy.dialects import postgresql
from stock_platform.batching import IN_BATCH_SIZE
from stock_review.application.trade_context import _load_forward_returns


class _CapturingSession:
    def __init__(self) -> None:
        self.statements: list[object] = []

    async def scalars(self, stmt: object) -> list[object]:
        self.statements.append(stmt)
        return []


async def test_load_forward_returns_chunks_fifty_thousand_keys() -> None:
    session = _CapturingSession()
    keys = tuple(f"key-{index:06d}" for index in range(50_000))
    result = await _load_forward_returns(session, uuid.uuid4(), keys)  # type: ignore[arg-type]
    assert result == {}
    assert len(session.statements) == -(-len(keys) // IN_BATCH_SIZE)
    total_bound = 0
    for stmt in session.statements:
        compiled = stmt.compile(  # type: ignore[attr-defined]
            dialect=postgresql.dialect(),
            compile_kwargs={"render_postcompile": True},
        )
        params = len(compiled.params)
        assert params <= IN_BATCH_SIZE + 2  # 额外只有 user_id 与 definition_version
        total_bound += params - 2
    assert total_bound == len(keys)
