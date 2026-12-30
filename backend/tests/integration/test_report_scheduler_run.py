"""自动报告调度编排 + worker 循环冒烟（TR-11.2 / TR-11.4）。

* 开启用户：窗口内只入队一次（第二次 tick 不重复）；
* 超窗：只记一次 `missed`，不补跑；
* worker：`run()` 拉起独立 scheduler 协程，不影响主循环启停。
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from stock_contracts.clock import FrozenClock
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.jobs import JobQueue
from stock_platform.models import Job, UserSetting
from stock_review.application.report_scheduler import run_auto_reports
from stock_review.repositories.report import ReportRepository
from stock_worker.runner import WorkerRunner

pytestmark = [pytest.mark.integration]


@pytest_asyncio.fixture
async def owner_db(settings: Settings) -> AsyncIterator[Database]:
    db = Database(settings, role="owner")
    try:
        yield db
    finally:
        await db.dispose()


async def _enable(
    db: Database, user_id: uuid.UUID, *, monthly: bool = True, annual: bool = False
) -> None:
    prefs = {"monthly_enabled": monthly, "annual_enabled": annual}
    async with db.session(begin=True) as session:
        await session.execute(
            pg_insert(UserSetting)
            .values(
                user_id=user_id,
                benchmark_id="hs300_tr",
                privacy_flags={},
                display_prefs={},
                version=1,
                report_auto_prefs=prefs,
            )
            .on_conflict_do_update(
                index_elements=[UserSetting.user_id],
                set_={"report_auto_prefs": prefs},
            )
        )


def _settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "auto_report_grace_days": 3,
            "auto_report_trigger_time": "16:30",
            "market_mode": "replay",
            "sector_mode": "replay",
        }
    )


async def _calendar(_market_data: object, _today: date) -> tuple[date, ...]:
    return (date(2026, 4, 30),)


async def _run(
    db: Database,
    clock: FrozenClock,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, int]:
    monkeypatch.setattr("stock_review.application.report_scheduler.load_calendar", _calendar)
    async with db.session(begin=True) as session:
        return await run_auto_reports(
            session=session,
            clock=clock,
            market_data=object(),  # type: ignore[arg-type]
            queue=JobQueue(db, clock),
            settings=settings,
        )


async def test_auto_report_enqueues_once_and_dedupes(
    owner_db: Database,
    settings: Settings,
    user: object,
    account_factory: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = user.user_id  # type: ignore[attr-defined]
    other = await account_factory(email="auto-off@example.com")  # type: ignore[operator]
    await _enable(owner_db, user_id, monthly=True)
    await _enable(owner_db, other.user_id, monthly=False)
    clock = FrozenClock(datetime(2026, 5, 1, 8, 31, tzinfo=UTC))
    cfg = _settings(settings)

    first = await _run(owner_db, clock, cfg, monkeypatch)
    assert first["enqueued"] == 1

    async with owner_db.session() as session:
        rows = await ReportRepository(session).list_reports(user_id, "monthly")
    assert len(rows) == 1 and rows[0]["trigger"] == "auto" and rows[0]["period"] == "2026-04"

    async with owner_db.session() as session:
        jobs = list(await session.scalars(select(Job).where(Job.user_id == user_id)))
    assert len(jobs) == 1
    assert jobs[0].kind == "sync_asset_quotes"
    assert jobs[0].scope_key == f"{user_id}:assets"
    assert jobs[0].params["mode"] == "auto"
    assert jobs[0].params["follow_up"] == "rebuild_period"
    assert jobs[0].params["period"] == "2026-04"
    assert jobs[0].params["report_id"] == rows[0]["report_id"]
    assert jobs[0].params["report_type"] == "monthly"
    assert jobs[0].params["trigger"] == "auto"

    second = await _run(owner_db, clock, cfg, monkeypatch)
    assert second["enqueued"] == 0
    async with owner_db.session() as session:
        rows = await ReportRepository(session).list_reports(user_id, "monthly")
    assert len(rows) == 1


async def test_auto_report_missed_recorded_once_without_rerun(
    owner_db: Database,
    settings: Settings,
    account_factory: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    late = await account_factory(email="auto-late@example.com")  # type: ignore[operator]
    late_id = late.user_id
    await _enable(owner_db, late_id, monthly=True)
    clock = FrozenClock(datetime(2026, 5, 5, 9, 0, tzinfo=UTC))
    cfg = _settings(settings)

    first = await _run(owner_db, clock, cfg, monkeypatch)
    assert first["missed"] == 1 and first["enqueued"] == 0

    second = await _run(owner_db, clock, cfg, monkeypatch)
    assert second == {"enqueued": 0, "missed": 0}

    async with owner_db.session() as session:
        rows = await ReportRepository(session).list_reports(late_id, "monthly")
    assert rows == []


async def test_worker_run_starts_scheduler_task(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FrozenClock(datetime(2026, 5, 1, 8, 31, tzinfo=UTC))
    cfg = _settings(settings).model_copy(update={"auto_report_tick_seconds": 60})
    runner = WorkerRunner(settings=cfg, clock=clock, concurrency=1)
    calls: list[int] = []

    async def fake_once() -> dict[str, int]:
        calls.append(1)
        return {"enqueued": 0, "missed": 0}

    async def idle(*_args: object, **_kwargs: object) -> None:
        await asyncio.sleep(3600)

    monkeypatch.setattr(runner, "scheduler_once", fake_once)
    monkeypatch.setattr(runner, "_loop", idle)
    monkeypatch.setattr(runner, "_reaper", idle)

    task = asyncio.create_task(runner.run())
    await asyncio.sleep(0.05)
    await runner.stop()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert calls, "run() 应拉起独立 scheduler 协程"
