"""审计 purge（T-AUD-06）：90 天边界、永久保留、dry-run、分批/幂等、并发与重试。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from stock_api.cli import _delete_audit_batch, _purge_audit

pytestmark = pytest.mark.integration

_NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
_CUTOFF = _NOW - timedelta(days=90)


async def _insert(owner_engine: Any, *, action: str, at: datetime) -> None:
    async with owner_engine.begin() as conn:
        await conn.execute(
            text(
                "insert into platform.audit_log (actor_id, action, meta, at) "
                "values (null, :action, '{}'::jsonb, :at)"
            ),
            {"action": action, "at": at},
        )


async def _count(owner_engine: Any, *, action: str) -> int:
    async with owner_engine.connect() as conn:
        return int(
            (
                await conn.execute(
                    text("select count(*) from platform.audit_log where action = :action"),
                    {"action": action},
                )
            ).scalar_one()
        )


async def test_purge_boundary_dry_run_and_permanent_account_delete(
    owner_engine: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    await _insert(owner_engine, action="auth.login", at=_CUTOFF - timedelta(seconds=1))
    await _insert(owner_engine, action="auth.login", at=_CUTOFF)
    await _insert(owner_engine, action="token.create", at=_CUTOFF + timedelta(seconds=1))
    await _insert(owner_engine, action="account.delete", at=_CUTOFF - timedelta(days=1))

    assert await _purge_audit(now=_NOW, days=90, dry_run=True) == 0
    out = capsys.readouterr().out
    assert "would_delete=1" in out
    assert "skipped_account_delete=1" in out
    assert await _count(owner_engine, action="auth.login") == 2

    assert await _purge_audit(now=_NOW, days=90, batch_size=2, sleep_ms=0) == 0
    # 严格 `< cutoff`：正好 90 天的行保留；account.delete 永久保留。
    assert await _count(owner_engine, action="auth.login") == 1
    assert await _count(owner_engine, action="token.create") == 1
    assert await _count(owner_engine, action="account.delete") == 1

    out = capsys.readouterr().out
    assert "deleted=1" in out
    assert "skipped_account_delete=1" in out
    assert "remaining=0" in out


async def test_purge_batches_and_idempotent(
    owner_engine: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    for i in range(5):
        await _insert(
            owner_engine, action="auth.login", at=_CUTOFF - timedelta(minutes=5 + i)
        )

    assert await _purge_audit(now=_NOW, days=90, batch_size=2, sleep_ms=0) == 0
    assert await _count(owner_engine, action="auth.login") == 0
    out = capsys.readouterr().out
    assert "batch=1" in out and "batch=2" in out and "batch=3" in out

    # 再跑一次：无可删行，幂等。
    assert await _purge_audit(now=_NOW, days=90, batch_size=2, sleep_ms=0) == 0
    out = capsys.readouterr().out
    assert "deleted=0" in out
    assert "batches=0" in out


async def test_purge_concurrent_runs_are_safe(owner_engine: Any) -> None:
    for i in range(10):
        await _insert(
            owner_engine, action="trade.update", at=_CUTOFF - timedelta(minutes=10 + i)
        )

    await asyncio.gather(
        _purge_audit(now=_NOW, days=90, batch_size=1, sleep_ms=0),
        _purge_audit(now=_NOW, days=90, batch_size=1, sleep_ms=0),
    )
    assert await _count(owner_engine, action="trade.update") == 0


async def test_delete_batch_retries_operational_error(monkeypatch: Any) -> None:
    class _Result:
        def fetchall(self) -> list[tuple[int]]:
            return [(1,)]

    class _Session:
        def __init__(self, db: _DB) -> None:
            self.db = db

        async def execute(self, *_args: Any, **_kwargs: Any) -> _Result:
            self.db.calls += 1
            if self.db.calls < 3:
                raise OperationalError("delete", {}, Exception("boom"))
            return _Result()

    class _Ctx:
        def __init__(self, db: _DB) -> None:
            self.db = db

        async def __aenter__(self) -> _Session:
            return _Session(self.db)

        async def __aexit__(self, *_args: Any) -> bool:
            return False

    class _DB:
        calls = 0

        def session(self, *, begin: bool = True) -> _Ctx:
            return _Ctx(self)

    async def _no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("stock_api.cli.asyncio.sleep", _no_sleep)
    db = _DB()
    assert await _delete_audit_batch(db, cutoff=_CUTOFF, batch_size=1) == 1  # type: ignore[arg-type]
    assert db.calls == 3
