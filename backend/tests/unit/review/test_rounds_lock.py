"""回合重建并发序列化锁单测（round_pkey 冲突回归）。"""

from __future__ import annotations

import uuid

from stock_review.application.rebuild import _acquire_rounds_lock


class _RecordingSession:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str] | None]] = []

    async def execute(self, stmt: object, params: dict[str, str] | None = None) -> None:
        self.calls.append((str(stmt), params))


async def test_rounds_lock_uses_transaction_advisory_lock() -> None:
    session = _RecordingSession()
    user_id = uuid.uuid4()
    await _acquire_rounds_lock(session, user_id)  # type: ignore[arg-type]
    assert len(session.calls) == 1
    sql, params = session.calls[0]
    assert "pg_advisory_xact_lock" in sql
    assert params == {"key": f"{user_id}:rounds"}
