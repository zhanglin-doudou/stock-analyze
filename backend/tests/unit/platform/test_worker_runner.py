"""WorkerRunner 异常收口 / 心跳续租单测（G2）。

覆盖检查单 G2 的第 1、5 条：
  * 执行期间独立事务心跳续租 → 长 handler 不被 reaper 回收、attempt 不涨；
  * handler 抛未知异常 → 终态 failed + INTERNAL_ERROR，消费循环继续；
  * handler 抛 ApiError → fail_or_retry 回 pending（带业务错误码）。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest_asyncio
from sqlalchemy import select
from stock_contracts.clock import Clock, FrozenClock, SystemClock
from stock_contracts.enums import JobStatus
from stock_contracts.errors import ApiError, ErrorCode
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.jobs import JobQueue
from stock_platform.models import Job, JobEvent
from stock_platform.repositories.chat import ChatRepository
from stock_review.repositories.report import ReportRepository
from stock_worker.handlers import (
    HANDLERS,
    STATELESS_HANDLERS,
    _build_assets,
    _enqueue_trade_flags,
    _rebuild_period,
)
from stock_worker.runner import (
    ASSETS_JOB_KINDS,
    BUILD_ASSETS_JOB_KINDS,
    REBUILD_PERIOD_JOB_KINDS,
    WorkerRunner,
)

JobPayload = dict[str, Any]


@pytest_asyncio.fixture
async def runner(settings: Settings) -> AsyncIterator[WorkerRunner]:
    worker = WorkerRunner(settings, concurrency=1)
    try:
        yield worker
    finally:
        await worker.close()


async def _enqueue(
    runner: WorkerRunner,
    user_id: uuid.UUID,
    *,
    kind: str,
    max_attempts: int = 3,
) -> str:
    # 入队是跨租户控制面动作（G7 后 job 行受 RLS；测试用 owner 控制面 Database）。
    async with runner.queue_db.session(begin=True) as session:
        job_id, _ = await runner.queue.enqueue(
            session,
            kind=kind,
            user_id=user_id,
            scope_key=f"{user_id}:{uuid.uuid4().hex[:8]}",
            params={},
            max_attempts=max_attempts,
        )
    return job_id


async def _load(db: Database, queue: JobQueue, job_id: str) -> Job:
    async with db.session(begin=True) as session:
        job = await queue.get(session, job_id)
    assert job is not None
    return job


async def _event_types(db: Database, job_id: str) -> list[str]:
    async with db.session(begin=True) as session:
        rows = await session.scalars(
            select(JobEvent).where(JobEvent.job_id == job_id).order_by(JobEvent.seq)
        )
        return [row.type for row in rows]


# ── 心跳：长 handler 不被回收 ───────────────────────────────


async def test_heartbeat_keeps_long_handler_alive(
    runner: WorkerRunner,
    db: Database,
    user_id: uuid.UUID,
    monkeypatch: Any,
) -> None:
    # 把租约压到 0.5s、心跳 0.1s：不续租的话 0.7s 处的 reaper 必然回收。
    monkeypatch.setattr("stock_platform.jobs.LEASE_SECONDS", 0.5)
    monkeypatch.setattr("stock_platform.jobs.HEARTBEAT_SECONDS", 0.1)
    job_id = await _enqueue(runner, user_id, kind="slow_test")

    async def slow_handler(
        queue: JobQueue,
        session: Any,
        job: JobPayload,
        clock: Clock,
        services: Any,
    ) -> dict[str, Any]:
        await asyncio.sleep(1.0)
        await queue.finish(session, job["id"], status=JobStatus.SUCCEEDED, result={"ok": True})
        return {"ok": True}

    monkeypatch.setitem(HANDLERS, "slow_test", slow_handler)
    claimed = await runner._claim_one()
    assert claimed is not None and claimed["id"] == job_id

    real_queue = JobQueue(db, SystemClock())  # reaper 侧用真实时钟
    task = asyncio.create_task(runner._execute(claimed))
    try:
        await asyncio.sleep(0.7)
        async with db.session(begin=True) as session:
            assert await real_queue.reap_expired_leases(session) == 0
        async with db.session(begin=True) as session:
            current = await real_queue.get(session, job_id)
            assert current is not None
            assert current.status == JobStatus.RUNNING.value
            assert current.attempt == 1  # 未被回收重投
    finally:
        await task

    job = await _load(db, real_queue, job_id)
    assert job.status == JobStatus.SUCCEEDED.value
    assert job.finished_at is not None


# ── 异常收口：不让消费循环退出 ─────────────────────────────


async def test_unknown_exception_marks_failed_and_loop_continues(
    runner: WorkerRunner,
    db: Database,
    user_id: uuid.UUID,
    monkeypatch: Any,
) -> None:
    boom_id = await _enqueue(runner, user_id, kind="boom")
    ok_id = await _enqueue(runner, user_id, kind="ok")

    async def boom_handler(
        queue: JobQueue,
        session: Any,
        job: JobPayload,
        clock: Clock,
        services: Any,
    ) -> dict[str, Any]:
        raise RuntimeError("handler 内部炸了")

    async def ok_handler(
        queue: JobQueue,
        session: Any,
        job: JobPayload,
        clock: Clock,
        services: Any,
    ) -> dict[str, Any]:
        await queue.finish(session, job["id"], status=JobStatus.SUCCEEDED, result={"ok": True})
        return {"ok": True}

    monkeypatch.setitem(HANDLERS, "boom", boom_handler)
    monkeypatch.setitem(HANDLERS, "ok", ok_handler)

    claimed = [await runner._claim_one(), await runner._claim_one()]
    assert all(job is not None for job in claimed)
    pending: list[JobPayload] = [job for job in claimed if job is not None]

    async def fake_claim() -> JobPayload | None:
        if pending:
            return pending.pop(0)
        runner._stopping = True
        return None

    monkeypatch.setattr(runner, "_claim_one", fake_claim)
    await runner._loop()  # 不能抛：坏任务之后仍要消费下一个

    boom_job = await _load(db, runner.queue, boom_id)
    assert boom_job.status == JobStatus.FAILED.value
    assert boom_job.error_code == ErrorCode.INTERNAL_ERROR.value
    assert boom_job.finished_at is not None

    ok_job = await _load(db, runner.queue, ok_id)
    assert ok_job.status == JobStatus.SUCCEEDED.value


async def test_api_error_retries_via_fail_or_retry(
    runner: WorkerRunner,
    db: Database,
    user_id: uuid.UUID,
    monkeypatch: Any,
) -> None:
    job_id = await _enqueue(runner, user_id, kind="bad_api", max_attempts=3)

    async def bad_api_handler(
        queue: JobQueue,
        session: Any,
        job: JobPayload,
        clock: Clock,
        services: Any,
    ) -> dict[str, Any]:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail="参数不合法")

    monkeypatch.setitem(HANDLERS, "bad_api", bad_api_handler)
    claimed = await runner._claim_one()
    assert claimed is not None
    await runner._execute(claimed)  # 不抛异常

    job = await _load(db, runner.queue, job_id)
    assert job.status == JobStatus.PENDING.value
    assert job.error_code == ErrorCode.VALIDATION_ERROR.value
    assert job.lease_until is None
    assert "retrying" in await _event_types(db, job_id)


async def test_handler_crashing_after_finish_does_not_duplicate_finish(
    runner: WorkerRunner,
    db: Database,
    user_id: uuid.UUID,
    monkeypatch: Any,
) -> None:
    """handler 已收口但事务随异常回滚时，外层兜底只记录一次 failed（终态一致）。"""
    job_id = await _enqueue(runner, user_id, kind="boom_after_finish")

    async def boom_after_finish(
        queue: JobQueue,
        session: Any,
        job: JobPayload,
        clock: Clock,
        services: Any,
    ) -> dict[str, Any]:
        await queue.finish(session, job["id"], status=JobStatus.SUCCEEDED, result={"ok": True})
        raise RuntimeError("收口后炸")

    monkeypatch.setitem(HANDLERS, "boom_after_finish", boom_after_finish)
    claimed = await runner._claim_one()
    assert claimed is not None
    await runner._execute(claimed)

    job = await _load(db, runner.queue, job_id)
    # handler 事务已回滚，收口必须由外层补一次；不能停在 running。
    assert job.status == JobStatus.FAILED.value
    assert job.error_code == ErrorCode.INTERNAL_ERROR.value
    terminal_events = [
        event for event in await _event_types(db, job_id) if event in ("failed", "succeeded")
    ]
    assert terminal_events == ["failed"]


async def test_report_terminal_failure_marks_pending_report_failed(
    runner: WorkerRunner,
    db: Database,
    user_id: uuid.UUID,
    monkeypatch: Any,
) -> None:
    """报告任务终态失败 → 报告行必须从 pending 收口为 failed（不随 handler 事务回滚）。"""
    report_id = f"rpt_{uuid.uuid4().hex[:12]}"
    async with db.tenant_tx(user_id) as session:
        conversation, _ = await ChatRepository(session).get_or_create_conversation(
            user_id, kind="report"
        )
        await ReportRepository(session).create_pending(
            user_id=user_id,
            report_id=report_id,
            conversation_id=str(conversation["id"]),
            report_type="annual",
            period="2026",
            trigger="manual",
        )
    async with runner.queue_db.session(begin=True) as session:
        job_id, _ = await runner.queue.enqueue(
            session,
            kind="report_generate",
            user_id=user_id,
            scope_key=f"{user_id}:report:annual:2026:manual",
            params={
                "report_id": report_id,
                "type": "annual",
                "period": "2026",
                "trigger": "manual",
            },
            max_attempts=1,
        )

    async def failing_report_handler(
        queue: JobQueue,
        session: Any,
        job: JobPayload,
        clock: Clock,
        services: Any,
    ) -> dict[str, Any]:
        raise ApiError(ErrorCode.INTERNAL_ERROR, detail="本期没有账单数据：账单止于 2025-12-31")

    monkeypatch.setitem(HANDLERS, "report_generate", failing_report_handler)
    claimed = await runner._claim_one()
    assert claimed is not None and claimed["id"] == job_id
    await runner._execute(claimed)

    job = await _load(db, runner.queue, job_id)
    assert job.status == JobStatus.FAILED.value
    async with db.tenant_tx(user_id) as session:
        row = await ReportRepository(session).get_for_user(user_id, report_id)
    assert row is not None
    assert row["status"] == "failed"
    assert "本期没有账单数据" in str(row["error"])
    assert row["finished_at"] is not None


async def test_job_timeout_marks_failed_without_retry(
    runner: WorkerRunner,
    db: Database,
    user_id: uuid.UUID,
    monkeypatch: Any,
) -> None:
    """统一 300s 超时语义：超时终态 failed + JOB_TIMEOUT、不重试。"""
    job_id = await _enqueue(runner, user_id, kind="slow_timeout", max_attempts=3)

    async def slow_handler(
        queue: JobQueue,
        session: Any,
        job: JobPayload,
        clock: Clock,
        services: Any,
    ) -> dict[str, Any]:
        await asyncio.sleep(1.0)
        return {"ok": True}

    monkeypatch.setattr(runner, "job_timeout_seconds", 0.05)
    monkeypatch.setitem(HANDLERS, "slow_timeout", slow_handler)
    claimed = await runner._claim_one()
    assert claimed is not None and claimed["id"] == job_id
    await runner._execute(claimed)

    job = await _load(db, runner.queue, job_id)
    assert job.status == JobStatus.FAILED.value
    assert job.error_code == ErrorCode.JOB_TIMEOUT.value
    assert job.finished_at is not None
    events = await _event_types(db, job_id)
    assert "failed" in events
    assert "retrying" not in events


async def test_stateless_handler_runs_without_outer_tenant_tx(
    runner: WorkerRunner,
    db: Database,
    user_id: uuid.UUID,
    monkeypatch: Any,
) -> None:
    job_id = await _enqueue(runner, user_id, kind="stateless_test")
    seen: dict[str, Any] = {}

    async def stateless_handler(
        queue: JobQueue,
        tenant_db: Database,
        job: JobPayload,
        clock: Clock,
        services: Any,
    ) -> dict[str, Any]:
        seen["db"] = tenant_db
        async with tenant_db.tenant_tx(user_id) as session:
            await queue.finish(session, job["id"], status=JobStatus.SUCCEEDED, result={"ok": True})
        return {"ok": True}

    monkeypatch.setitem(STATELESS_HANDLERS, "stateless_test", stateless_handler)
    claimed = await runner._claim_one()
    assert claimed is not None and claimed["id"] == job_id
    await runner._execute(claimed)

    assert seen["db"] is runner.db
    job = await _load(db, runner.queue, job_id)
    assert job.status == JobStatus.SUCCEEDED.value


async def test_claim_respects_lane_kind_filters(
    runner: WorkerRunner,
    user_id: uuid.UUID,
) -> None:
    build_id = await _enqueue(runner, user_id, kind="build_assets")
    rebuild_id = await _enqueue(runner, user_id, kind="rebuild_period")
    general_id = await _enqueue(runner, user_id, kind="general_test")

    build_job = await runner._claim_one(kinds=BUILD_ASSETS_JOB_KINDS)
    assert build_job is not None and build_job["id"] == build_id
    rebuild_job = await runner._claim_one(kinds=REBUILD_PERIOD_JOB_KINDS)
    assert rebuild_job is not None and rebuild_job["id"] == rebuild_id
    general_job = await runner._claim_one(exclude_kinds=ASSETS_JOB_KINDS)
    assert general_job is not None and general_job["id"] == general_id


def test_worker_heavy_quota_defaults_to_2_plus_2() -> None:
    fields = Settings.model_fields
    assert fields["worker_build_assets_concurrency"].default == 2
    assert fields["worker_rebuild_period_concurrency"].default == 2


async def test_run_wires_lane_kind_filters_and_reaper(settings: Settings, monkeypatch: Any) -> None:
    cfg = settings.model_copy(update={"auto_report_scheduler_enabled": False})
    calls: list[tuple[Any, Any]] = []

    async def fake_loop(*, kinds: Any = None, exclude_kinds: Any = None) -> None:
        calls.append((kinds, exclude_kinds))

    async def fake_reaper() -> None:
        calls.append(("reaper", None))

    async def fake_heartbeat() -> None:
        calls.append(("heartbeat", None))

    assets_runner = WorkerRunner(
        cfg,
        lane="assets",
        build_assets_concurrency=2,
        rebuild_period_concurrency=2,
        clock=FrozenClock("2026-07-01T00:00:00+00:00"),
    )
    monkeypatch.setattr(assets_runner, "_loop", fake_loop)
    monkeypatch.setattr(assets_runner, "_reaper", fake_reaper)
    monkeypatch.setattr(assets_runner, "_health_heartbeat", fake_heartbeat)
    await assets_runner.run()
    assert calls == [
        (BUILD_ASSETS_JOB_KINDS, None),
        (BUILD_ASSETS_JOB_KINDS, None),
        (REBUILD_PERIOD_JOB_KINDS, None),
        (REBUILD_PERIOD_JOB_KINDS, None),
        ("heartbeat", None),
    ]

    calls.clear()
    general_runner = WorkerRunner(
        cfg, lane="general", general_concurrency=2, clock=FrozenClock("2026-07-01T00:00:00+00:00")
    )
    monkeypatch.setattr(general_runner, "_loop", fake_loop)
    monkeypatch.setattr(general_runner, "_reaper", fake_reaper)
    monkeypatch.setattr(general_runner, "_health_heartbeat", fake_heartbeat)
    await general_runner.run()
    assert calls == [
        (None, ASSETS_JOB_KINDS),
        (None, ASSETS_JOB_KINDS),
        ("reaper", None),
        ("heartbeat", None),
    ]


async def test_health_heartbeat_touches_file_until_stop(
    tmp_path: Any, monkeypatch: Any, settings: Settings
) -> None:
    """事件循环存活心跳：启动即写文件、周期刷新 mtime，stop() 后尽快退出。"""
    import stock_worker.runner as runner_module

    heartbeat = tmp_path / "worker-heartbeat"
    monkeypatch.setattr(runner_module, "HEALTH_HEARTBEAT_FILE", heartbeat)
    monkeypatch.setattr(runner_module, "HEALTH_HEARTBEAT_INTERVAL_SECONDS", 0.05)
    worker = WorkerRunner(settings, concurrency=1)
    try:
        task = asyncio.create_task(worker._health_heartbeat())
        await asyncio.sleep(0.02)
        assert heartbeat.exists()
        first_mtime = heartbeat.stat().st_mtime_ns
        await asyncio.sleep(0.09)
        assert heartbeat.stat().st_mtime_ns > first_mtime
        await worker.stop()
        await asyncio.wait_for(task, timeout=1.0)
    finally:
        await worker.close()


async def test_frozen_clock_type_is_clock() -> None:
    """防止 conftest 时钟夹具与端口脱节（Clock Protocol 需 runtime_checkable）。"""
    assert isinstance(FrozenClock("2026-06-30T09:00:00+00:00"), Clock)


async def test_stop_wakes_long_sleep_immediately(runner: WorkerRunner) -> None:
    """Ctrl+C 后不得等 tick 睡满：stop() 立即唤醒 900s 级别的等待。"""
    waiter = asyncio.create_task(runner._sleep(900))
    await asyncio.sleep(0.05)
    await runner.stop()
    await asyncio.wait_for(waiter, timeout=1.0)
    assert runner._stopping is True


class _RecordingQueue:
    """捕获链式入队参数；不触库。"""

    def __init__(self, *, error: ApiError | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.error = error

    async def enqueue(self, session: object, **kwargs: Any) -> tuple[str, bool]:
        if self.error is not None:
            raise self.error
        self.calls.append(kwargs)
        return f"job_next_{len(self.calls)}", False


async def test_enqueue_trade_flags_uses_lazy_auto_params() -> None:
    """链式旗标构建固定 scope=all/auto、与 API-097 同单飞 key 且排除当前 job。"""
    uid = uuid.uuid4()
    queue = _RecordingQueue()
    await _enqueue_trade_flags(
        queue,  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        {"id": "job_main", "user_id": str(uid)},
    )
    assert queue.calls == [
        {
            "kind": "rebuild_trade_flags",
            "user_id": uid,
            "scope_key": f"{uid}:trade_flags",
            "params": {"scope": "all", "months": [], "mode": "auto"},
            "priority": 120,
            "exclude_job_id": "job_main",
        }
    ]


async def test_enqueue_trade_flags_skips_on_conflict() -> None:
    """单飞/配额冲突只丢弃链式投递，不影响主任务。"""
    uid = uuid.uuid4()
    queue = _RecordingQueue(error=ApiError(ErrorCode.JOB_ALREADY_RUNNING))
    await _enqueue_trade_flags(
        queue,  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        {"id": "job_main", "user_id": str(uid)},
    )
    assert queue.calls == []


async def test_asset_and_period_handlers_chain_trade_flags(monkeypatch: Any) -> None:
    """build_assets / rebuild_period 成功后都链式投递逐笔上下文 + 惰性旗标构建。"""
    uid = uuid.uuid4()
    services = type("Svc", (), {"market_data": object()})()

    async def fake_assets(
        queue: object, session: object, job: object, clock: object, market_data: object
    ) -> dict[str, Any]:
        return {"job_id": job["id"], "rows": 1}  # type: ignore[index]

    async def fake_period(
        queue: object, session: object, job: object, clock: object, market_data: object
    ) -> dict[str, Any]:
        return {"job_id": job["id"]}  # type: ignore[index]

    monkeypatch.setattr("stock_review.application.assets.build_assets_job", fake_assets)
    monkeypatch.setattr("stock_review.application.rebuild_period.rebuild_period_job", fake_period)

    for handler, job_id in ((_build_assets, "job_assets"), (_rebuild_period, "job_period")):
        queue = _RecordingQueue()
        job = {"id": job_id, "user_id": str(uid), "params": {"mode": "auto"}}
        await handler(queue, object(), job, SystemClock(), services)  # type: ignore[arg-type]
        assert [call["kind"] for call in queue.calls] == [
            "build_trade_context",
            "rebuild_trade_flags",
        ]
        flags_call = queue.calls[-1]
        assert flags_call["params"] == {"scope": "all", "months": [], "mode": "auto"}
        assert flags_call["exclude_job_id"] == job_id


async def test_cancelled_asset_and_period_handlers_do_not_chain_trade_flags(
    monkeypatch: Any,
) -> None:
    """取消态不投递逐笔上下文与旗标构建。"""
    uid = uuid.uuid4()
    services = type("Svc", (), {"market_data": object()})()

    async def fake_job(
        queue: object, session: object, job: object, clock: object, market_data: object
    ) -> dict[str, Any]:
        return {"job_id": job["id"], "cancelled": True}  # type: ignore[index]

    monkeypatch.setattr("stock_review.application.assets.build_assets_job", fake_job)
    monkeypatch.setattr("stock_review.application.rebuild_period.rebuild_period_job", fake_job)

    for handler in (_build_assets, _rebuild_period):
        queue = _RecordingQueue()
        job = {"id": "job_main", "user_id": str(uid), "params": {}}
        await handler(queue, object(), job, SystemClock(), services)  # type: ignore[arg-type]
        assert queue.calls == []
