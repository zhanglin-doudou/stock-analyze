"""JobQueue 语义单测（G2）：单飞 / 心跳续租 / 取消终态 / 租约回收原子性。

连真实 PostgreSQL：部分唯一索引、`FOR UPDATE SKIP LOCKED`、条件 UPDATE 必须真库验证。
时间用 `FrozenClock` 推进，租约过期不依赖 sleep。
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select, text
from stock_contracts.clock import FrozenClock
from stock_contracts.enums import JobStatus
from stock_contracts.errors import ApiError, ErrorCode
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.jobs import LEASE_SECONDS, JobQueue
from stock_platform.models import Job, JobEvent


async def _enqueue(
    db: Database,
    queue: JobQueue,
    user_id: uuid.UUID,
    *,
    kind: str = "import_commit",
    scope: str | None = None,
    params: dict[str, Any] | None = None,
    **kwargs: Any,
) -> tuple[str, bool]:
    async with db.session(begin=True) as session:
        return await queue.enqueue(
            session,
            kind=kind,
            user_id=user_id,
            scope_key=scope or f"{user_id}:{uuid.uuid4().hex[:8]}",
            params=params if params is not None else {},
            **kwargs,
        )


async def _claim_one(db: Database, queue: JobQueue) -> Job | None:
    async with db.session(begin=True) as session:
        return await queue.claim(session)


async def _load(db: Database, queue: JobQueue, job_id: str) -> Job:
    async with db.session(begin=True) as session:
        job = await queue.get(session, job_id)
    assert job is not None
    return job


async def _events(db: Database, job_id: str) -> list[JobEvent]:
    async with db.session(begin=True) as session:
        rows = await session.scalars(
            select(JobEvent).where(JobEvent.job_id == job_id).order_by(JobEvent.seq)
        )
        return list(rows)


async def test_progress_committed_visible_before_business_tx_commits(
    db: Database, settings: Settings, user_id: uuid.UUID, clock: FrozenClock
) -> None:
    """进度用独立短事务提交：handler 主事务未提交时，SSE 侧（另开连接）已能读到。"""
    app_db = Database(settings, role="app")
    queue = JobQueue(app_db, clock)
    try:
        job_id, _reused = await _enqueue(db, queue, user_id)
        async with app_db.tenant_tx(user_id) as business:
            await business.execute(text("select 1"))  # 主事务保持打开（模拟长任务）
            await queue.progress_committed(
                user_id, job_id, percent=10, stage="recomputing", message=None
            )
            # 事件与进度立刻可见，不依赖 business 提交。
            events = await _events(db, job_id)
            assert [event.type for event in events][-1] == "progress"
            assert events[-1].seq == events[-2].seq + 1
            job = await _load(db, queue, job_id)
            assert job.progress == 10
            assert job.stage == "recomputing"
    finally:
        await app_db.dispose()


async def test_progress_committed_skips_job_enqueued_in_open_tx(
    db: Database, settings: Settings, user_id: uuid.UUID, clock: FrozenClock
) -> None:
    """回归（seed 自等待）：job 与 queued 事件未提交时，独立连接上报进度不得等待。

    现场：CLI 在同一未提交事务里 enqueue → commit_batch → progress_committed
    另开连接读不到 job（也读不到 seq=1 的 queued 事件），旧实现会用 seq=1 插入，
    撞 `uq_job_event_seq` 后等待主事务，而主事务正在等这条插入 → 永久挂起。
    修复后应先确认 job 可见，0 行则跳过（不写事件、不等待）。
    """
    app_db = Database(settings, role="app")
    queue = JobQueue(app_db, clock)
    try:
        async with app_db.tenant_tx(user_id) as business:
            job_id, _reused = await queue.enqueue(
                business,
                kind="import_commit",
                user_id=user_id,
                scope_key=f"{user_id}:seed-open-tx",
                params={"preview_id": "pv-open", "mode": "full"},
            )
            # 未提交：必须快速返回（修复前会阻塞在 uq_job_event_seq 上直到超时）。
            assert (
                await asyncio.wait_for(
                    queue.progress_committed(
                        user_id, job_id, percent=5, stage="parsing", message=None
                    ),
                    timeout=3,
                )
                is False
            )
        # 主事务提交后：queued 事件在，跳过的进度没有写任何事件、也没改 job 进度。
        assert [event.type for event in await _events(db, job_id)] == ["queued"]
        pending = await _load(db, queue, job_id)
        assert pending.progress == 0
        assert pending.stage == "queued"

        # 已提交 job 的进度上报恢复正常，seq 接在 queued 之后。
        assert await queue.progress_committed(
            user_id, job_id, percent=35, stage="writing", message=None
        )
        events = await _events(db, job_id)
        assert [(event.type, event.seq) for event in events] == [("queued", 1), ("progress", 2)]
        job = await _load(db, queue, job_id)
        assert (job.progress, job.stage) == (35, "writing")
    finally:
        await app_db.dispose()


async def test_progress_committed_concurrent_seq_is_serialized(
    db: Database, settings: Settings, user_id: uuid.UUID, clock: FrozenClock
) -> None:
    """同一 job 的并发进度写入按 job 串行取号：不撞 uq_job_event_seq。"""
    app_db = Database(settings, role="app")
    queue = JobQueue(app_db, clock)
    try:
        job_id, _reused = await _enqueue(db, queue, user_id, scope=f"{user_id}:seq-race")
        await asyncio.gather(
            queue.progress_committed(user_id, job_id, percent=10, stage="a", message=None),
            queue.progress_committed(user_id, job_id, percent=20, stage="b", message=None),
        )
        events = await _events(db, job_id)
        assert [event.seq for event in events] == [1, 2, 3]
        assert [event.type for event in events] == ["queued", "progress", "progress"]
    finally:
        await app_db.dispose()


# ── 单飞：同参复用 / 异参 409 ───────────────────────────────


async def test_enqueue_same_params_reuses_existing(
    db: Database, queue: JobQueue, user_id: uuid.UUID
) -> None:
    scope = f"{user_id}:preview-1"
    first, reused = await _enqueue(
        db,
        queue,
        user_id,
        scope=scope,
        params={"preview_id": "p1", "mode": "full", "request_id": "r1"},
    )
    assert reused is False
    # request_id 是易变字段，不参与 digest → 仍应复用同一任务（不能重复跑）。
    second, reused_again = await _enqueue(
        db,
        queue,
        user_id,
        scope=scope,
        params={"preview_id": "p1", "mode": "full", "request_id": "r2"},
    )
    assert (second, reused_again) == (first, True)


async def test_enqueue_ignores_internal_batch_id_in_digest(
    db: Database, queue: JobQueue, user_id: uuid.UUID
) -> None:
    """batch_id 是服务端每次请求新生成的内部参数，不能导致同业务请求被误判为异参。"""
    scope = f"{user_id}:preview-internal"
    first, _ = await _enqueue(
        db,
        queue,
        user_id,
        scope=scope,
        params={"preview_id": "p1", "mode": "full", "batch_id": "bat_a"},
    )
    second, reused = await _enqueue(
        db,
        queue,
        user_id,
        scope=scope,
        params={"preview_id": "p1", "mode": "full", "batch_id": "bat_b"},
    )
    assert (second, reused) == (first, True)


async def test_enqueue_different_params_raises_job_already_running(
    db: Database, queue: JobQueue, user_id: uuid.UUID
) -> None:
    scope = f"{user_id}:preview-2"
    first, _ = await _enqueue(db, queue, user_id, scope=scope, params={"mode": "full"})
    with pytest.raises(ApiError) as excinfo:
        await _enqueue(db, queue, user_id, scope=scope, params={"mode": "replace_range"})
    assert excinfo.value.code is ErrorCode.JOB_ALREADY_RUNNING
    assert excinfo.value.http_status == 409
    assert first in (excinfo.value.detail or "")


# ── 心跳续租 / progress 顺带续租 ────────────────────────────


async def test_heartbeat_renews_lease(
    db: Database, queue: JobQueue, clock: FrozenClock, user_id: uuid.UUID
) -> None:
    job_id, _ = await _enqueue(db, queue, user_id)
    claimed = await _claim_one(db, queue)
    assert claimed is not None and claimed.id == job_id
    original_lease = claimed.lease_until
    assert original_lease is not None

    clock.advance(seconds=LEASE_SECONDS - 5)
    async with db.session(begin=True) as session:
        await queue.heartbeat(session, job_id)

    job = await _load(db, queue, job_id)
    assert job.heartbeat_at == clock.now()
    assert job.lease_until == clock.now() + timedelta(seconds=LEASE_SECONDS)
    assert job.lease_until > original_lease


async def test_progress_also_renews_lease(
    db: Database, queue: JobQueue, clock: FrozenClock, user_id: uuid.UUID
) -> None:
    job_id, _ = await _enqueue(db, queue, user_id)
    claimed = await _claim_one(db, queue)
    assert claimed is not None
    original_lease = claimed.lease_until
    assert original_lease is not None

    clock.advance(seconds=LEASE_SECONDS - 5)
    async with db.session(begin=True) as session:
        await queue.progress(session, job_id, percent=35, stage="writing", message=None)

    job = await _load(db, queue, job_id)
    assert job.lease_until == clock.now() + timedelta(seconds=LEASE_SECONDS)
    assert job.lease_until > original_lease
    assert job.progress == 35
    assert [event.type for event in await _events(db, job_id)][-1] == "progress"


# ── 取消语义 ───────────────────────────────────────────────


async def test_cancel_pending_is_terminal_immediately(
    db: Database, queue: JobQueue, clock: FrozenClock, user_id: uuid.UUID
) -> None:
    job_id, _ = await _enqueue(db, queue, user_id)

    async with db.session(begin=True) as session:
        status = await queue.request_cancel(session, job_id)
    assert status is JobStatus.CANCELLED

    job = await _load(db, queue, job_id)
    assert job.status == JobStatus.CANCELLED.value
    assert job.cancel_requested is True
    assert job.finished_at == clock.now()
    assert job.lease_until is None
    events = await _events(db, job_id)
    assert events[-1].type == JobStatus.CANCELLED.value

    # 重复取消幂等：不再重复发 cancelled 事件。
    async with db.session(begin=True) as session:
        again = await queue.request_cancel(session, job_id)
    assert again is JobStatus.CANCELLED
    assert len(await _events(db, job_id)) == len(events)


async def test_cancel_running_only_flags_until_worker_checkpoint(
    db: Database, queue: JobQueue, user_id: uuid.UUID
) -> None:
    job_id, _ = await _enqueue(db, queue, user_id)
    claimed = await _claim_one(db, queue)
    assert claimed is not None and claimed.id == job_id

    async with db.session(begin=True) as session:
        status = await queue.request_cancel(session, job_id)
    assert status is JobStatus.RUNNING

    job = await _load(db, queue, job_id)
    assert job.status == JobStatus.RUNNING.value
    assert job.cancel_requested is True
    assert job.finished_at is None
    assert JobStatus.CANCELLED.value not in [event.type for event in await _events(db, job_id)]

    # worker 在检查点收口：succeeded 会被改写成 cancelled（不会出现"取消后还成功"）。
    async with db.session(begin=True) as session:
        await queue.finish(session, job_id, status=JobStatus.SUCCEEDED, result={"ok": True})
    job = await _load(db, queue, job_id)
    assert job.status == JobStatus.CANCELLED.value
    assert job.finished_at is not None


# ── 租约回收（reaper）──────────────────────────────────────


async def test_reap_expired_retries_and_is_idempotent(
    db: Database, queue: JobQueue, clock: FrozenClock, user_id: uuid.UUID
) -> None:
    job_id, _ = await _enqueue(db, queue, user_id)
    claimed = await _claim_one(db, queue)
    assert claimed is not None and claimed.attempt == 1

    clock.advance(seconds=LEASE_SECONDS + 1)
    async with db.session(begin=True) as session:
        assert await queue.reap_expired_leases(session) == 1

    job = await _load(db, queue, job_id)
    assert job.status == JobStatus.PENDING.value
    assert job.attempt == 1  # attempt 不因回收而涨
    assert job.lease_until is None
    assert [event.type for event in await _events(db, job_id)][-1] == "retrying"

    # 已重投的任务不会在同一时钟下被重复回收。
    async with db.session(begin=True) as session:
        assert await queue.reap_expired_leases(session) == 0


async def test_reap_expired_after_max_attempts_fails_with_lease_expired(
    db: Database, queue: JobQueue, clock: FrozenClock, user_id: uuid.UUID
) -> None:
    job_id, _ = await _enqueue(db, queue, user_id, max_attempts=1)
    claimed = await _claim_one(db, queue)
    assert claimed is not None and claimed.attempt == 1

    clock.advance(seconds=LEASE_SECONDS + 1)
    async with db.session(begin=True) as session:
        assert await queue.reap_expired_leases(session) == 1

    job = await _load(db, queue, job_id)
    assert job.status == JobStatus.FAILED.value
    assert job.error_code == ErrorCode.JOB_LEASE_EXPIRED.value
    assert job.finished_at is not None
    assert [event.type for event in await _events(db, job_id)][-1] == "failed"


async def test_reap_ignores_running_job_with_valid_lease(
    db: Database, queue: JobQueue, user_id: uuid.UUID
) -> None:
    await _enqueue(db, queue, user_id)
    claimed = await _claim_one(db, queue)
    assert claimed is not None

    async with db.session(begin=True) as session:
        assert await queue.reap_expired_leases(session) == 0
    job = await _load(db, queue, claimed.id)
    assert job.status == JobStatus.RUNNING.value


async def test_reap_skips_rows_locked_by_another_session(
    db: Database, queue: JobQueue, clock: FrozenClock, user_id: uuid.UUID
) -> None:
    """原子性：另一个事务锁住过期行时，reaper 的 SKIP LOCKED 必须跳过而不是重复回收。"""
    job_id, _ = await _enqueue(db, queue, user_id)
    claimed = await _claim_one(db, queue)
    assert claimed is not None
    clock.advance(seconds=LEASE_SECONDS + 1)

    async with db.session(begin=True) as holder:
        locked = await holder.scalar(select(Job.id).where(Job.id == job_id).with_for_update())
        assert locked == job_id
        # 并发 reaper（另一连接）：行被锁 → 一个都回收不到。
        async with db.session(begin=True) as other:
            assert await queue.reap_expired_leases(other) == 0
        job = await _load(db, queue, job_id)
        assert job.status == JobStatus.RUNNING.value

    # 锁释放后条件 UPDATE 才生效。
    async with db.session(begin=True) as session:
        assert await queue.reap_expired_leases(session) == 1
    job = await _load(db, queue, job_id)
    assert job.status == JobStatus.PENDING.value


# ── 失败收口不覆盖终态 ─────────────────────────────────────


async def test_fail_or_retry_does_not_overwrite_terminal_job(
    db: Database, queue: JobQueue, user_id: uuid.UUID
) -> None:
    job_id, _ = await _enqueue(db, queue, user_id)
    claimed = await _claim_one(db, queue)
    assert claimed is not None
    async with db.session(begin=True) as session:
        await queue.finish(session, job_id, status=JobStatus.SUCCEEDED, result={"ok": True})

    async with db.session(begin=True) as session:
        status = await queue.fail_or_retry(
            session, job_id, error_code="INTERNAL_ERROR", error={"detail": "late"}
        )
    assert status is JobStatus.SUCCEEDED
    job = await _load(db, queue, job_id)
    assert job.status == JobStatus.SUCCEEDED.value
    assert job.error_code is None


# ── 链式入队：配额排除自身 / 内部参数不入 digest ────────────


async def test_enqueue_exclude_job_id_skips_self_in_quota(
    db: Database, queue: JobQueue, user_id: uuid.UUID
) -> None:
    first_id, _ = await _enqueue(db, queue, user_id)
    with pytest.raises(ApiError) as excinfo:
        await _enqueue(db, queue, user_id, concurrent_limit=1)
    assert excinfo.value.code is ErrorCode.QUOTA_EXCEEDED

    second_id, reused = await _enqueue(
        db, queue, user_id, concurrent_limit=1, exclude_job_id=first_id
    )
    assert reused is False
    assert second_id != first_id
    assert await _load(db, queue, second_id) is not None


async def test_internal_param_quotes_pull_attempted_not_in_digest(
    db: Database, queue: JobQueue, user_id: uuid.UUID
) -> None:
    scope = f"{user_id}:assets"
    first_id, reused = await _enqueue(
        db,
        queue,
        user_id,
        kind="build_assets",
        scope=scope,
        params={"mode": "auto", "quotes_pull_attempted": False},
    )
    assert reused is False
    same_id, reused = await _enqueue(
        db,
        queue,
        user_id,
        kind="build_assets",
        scope=scope,
        params={"mode": "auto", "quotes_pull_attempted": True},
    )
    assert reused is True
    assert same_id == first_id


# ── 车道过滤：claim(kinds/exclude_kinds) ────────────────────


async def test_claim_supports_kinds_and_exclude_kinds(
    db: Database, queue: JobQueue, user_id: uuid.UUID
) -> None:
    assets_id, _ = await _enqueue(
        db, queue, user_id, kind="build_assets", scope=f"{user_id}:assets"
    )
    general_id, _ = await _enqueue(
        db, queue, user_id, kind="import_commit", scope=f"{user_id}:general"
    )
    async with db.session(begin=True) as session:
        claimed_assets = await queue.claim(session, kinds=("build_assets", "rebuild_period"))
    assert claimed_assets is not None and claimed_assets.id == assets_id
    async with db.session(begin=True) as session:
        claimed_general = await queue.claim(
            session, exclude_kinds=("build_assets", "rebuild_period")
        )
    assert claimed_general is not None and claimed_general.id == general_id
