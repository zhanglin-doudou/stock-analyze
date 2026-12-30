"""worker `report_generate` 集成验收（TR-9.1~9.3）。

覆盖：
- 前置 `rebuild_period` 链式投递 `report_generate`（result_ref 指向后续 job）；
  取消前置重建不投递；
- `report_generate` 本身不再调用 `build_period`，最终报告 succeeded 且正文/回合落库；
- 同 scope 单飞（同参复用、异参 409）与取消 → failed；
- 失败重试上限 3；
- `GET /jobs/{id}`（API-062）`result_ref=report_id` 且终态正确。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime

import pytest
import pytest_asyncio
from sqlalchemy import select, update
from stock_contracts.chat.enums import DegradeReason
from stock_contracts.clock import FrozenClock
from stock_contracts.enums import JobStatus
from stock_contracts.errors import ApiError, ErrorCode
from stock_delivery.chat.provider import FakeProvider, LlmError
from stock_ledger.market import create_market_source
from stock_ledger.models import ImportBatch
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.jobs import JobQueue
from stock_platform.models import Job
from stock_platform.repositories.chat import ChatRepository
from stock_platform.sector_source import create_sector_source
from stock_review.application.rebuild_period import rebuild_period_job
from stock_review.repositories.report import ReportRepository
from stock_worker.handlers import WorkerServices, _report_generate

pytestmark = [pytest.mark.integration]

_PLAN = '{"steps": [], "insufficient": false}'
_MARKDOWN = "## 本月概览\n本期账户运行平稳，详见工具数据。"


class _FailingProvider:
    provider = "fake"
    model = "fake-chat"

    async def complete_messages(self, **_kwargs: object) -> object:
        raise LlmError(DegradeReason.LLM_UNAVAILABLE, "boom")


@pytest_asyncio.fixture
async def app_db(settings: Settings) -> AsyncIterator[Database]:
    db = Database(settings, role="app")
    try:
        yield db
    finally:
        await db.dispose()


@pytest.fixture
def clock() -> FrozenClock:
    return FrozenClock(datetime(2026, 6, 16, 12, 0, tzinfo=UTC))


@pytest.fixture
def worker_settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "llm_provider": "auto",
            "market_mode": "replay",
            "sector_mode": "replay",
        }
    )


@pytest.fixture
def services(worker_settings: Settings, app_db: Database, clock: FrozenClock) -> WorkerServices:
    return WorkerServices(
        settings=worker_settings,
        market_data=create_market_source(
            worker_settings, session_factory=app_db.session, clock=clock
        ),
        sector_data=create_sector_source(
            worker_settings, session_factory=app_db.session, clock=clock
        ),
        llm=FakeProvider([]),
    )


async def _seed_report(
    db: Database,
    user_id: uuid.UUID,
    *,
    report_type: str = "monthly",
    period: str = "2026-05",
    trigger: str = "manual",
) -> str:
    report_id = f"rpt_{uuid.uuid4().hex[:12]}"
    async with db.tenant_tx(user_id) as session:
        conversation, _ = await ChatRepository(session).get_or_create_conversation(
            user_id, kind="report"
        )
        await ReportRepository(session).create_pending(
            user_id=user_id,
            report_id=report_id,
            conversation_id=str(conversation["id"]),
            report_type=report_type,
            period=period,
            trigger=trigger,
            skill_content="默认月报模板（测试）",
            skill_hash="sha256:test",
        )
    return report_id


async def _seed_bill_range(
    db: Database,
    user_id: uuid.UUID,
    *,
    start: date = date(2026, 1, 1),
    end: date = date(2026, 5, 31),
) -> str:
    """写入一条成功导入批次，声明账单覆盖 `start..end`（覆盖闸门读取 ranges）。"""
    batch_id = f"bat_{uuid.uuid4().hex[:12]}"
    async with db.tenant_tx(user_id) as session:
        session.add(
            ImportBatch(
                id=batch_id,
                user_id=user_id,
                preview_id=None,
                status="succeeded",
                mode="full",
                broker="huatai",
                file_name="bill.csv",
                file_sha256=uuid.uuid4().hex * 2,
                file_bytes=128,
                parsed_count=0,
                inserted_count=0,
                skipped_count=0,
                quarantined_count=0,
                columns={},
                warnings=[],
                assumptions={},
                ranges={"from": start.isoformat(), "to": end.isoformat()},
            )
        )
    return batch_id


async def _enqueue_report(
    db: Database,
    clock: FrozenClock,
    user_id: uuid.UUID,
    report_id: str,
    *,
    report_type: str = "monthly",
    period: str = "2026-05",
    trigger: str = "manual",
) -> str:
    params = {
        "report_id": report_id,
        "type": report_type,
        "period": period,
        "trigger": trigger,
    }
    queue = JobQueue(db, clock)
    async with db.tenant_tx(user_id) as session:
        job_id, _ = await queue.enqueue(
            session,
            kind="report_generate",
            user_id=user_id,
            scope_key=f"{user_id}:report:{report_type}:{period}:{trigger}",
            params=params,
        )
    return job_id


def _job_payload(job_id: str, user_id: uuid.UUID, report_id: str) -> dict[str, object]:
    return {
        "id": job_id,
        "user_id": str(user_id),
        "params": {
            "report_id": report_id,
            "type": "monthly",
            "period": "2026-05",
            "trigger": "manual",
        },
    }


# ── TR-9.1 / TR-9.3：前置 rebuild_period 链式投递 + 成功落库 + job.result_ref ──


async def test_rebuild_period_chains_report_generate(
    app_db: Database,
    clock: FrozenClock,
    user: object,
    services: WorkerServices,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """前置重建成功 → 投递 report_generate（result_ref 指向后续），参数与 scope 正确。"""
    user_id = user.user_id  # type: ignore[attr-defined]
    report_id = await _seed_report(app_db, user_id)
    queue = JobQueue(app_db, clock)
    params = {
        "period": "2026-05",
        "include_exploratory": False,
        "rf_annual": "0.015",
        "follow_up": "report_generate",
        "report_id": report_id,
        "report_type": "monthly",
        "trigger": "manual",
    }
    async with app_db.tenant_tx(user_id) as session:
        entry_id, _ = await queue.enqueue(
            session,
            kind="rebuild_period",
            user_id=user_id,
            scope_key=f"{user_id}:period:2026-05",
            params=params,
        )

    async def fake_build(session: object, **kwargs: object) -> dict[str, object]:
        return {"period": kwargs["period"], "rounds": {}, "assets": {}, "nav": {}, "metrics": {}}

    monkeypatch.setattr("stock_review.application.rebuild_period.build_period", fake_build)
    payload = {"id": entry_id, "user_id": str(user_id), "params": params}
    async with app_db.tenant_tx(user_id) as session:
        result = await rebuild_period_job(queue, session, payload, clock, services.market_data)  # type: ignore[arg-type]

    next_job_id = result["next_job_id"]
    async with app_db.tenant_tx(user_id) as session:
        entry = await queue.get(session, entry_id)
        next_job = await queue.get(session, next_job_id)
    assert entry is not None and entry.status == JobStatus.SUCCEEDED.value
    assert entry.result_ref == f"/api/v1/jobs/{next_job_id}"
    assert entry.result["next_job_id"] == next_job_id
    assert next_job is not None and next_job.kind == "report_generate"
    assert next_job.scope_key == f"{user_id}:report:monthly:2026-05:manual"
    assert next_job.params["report_id"] == report_id
    assert next_job.params["type"] == "monthly"


async def test_rebuild_period_cancelled_does_not_chain_report(
    app_db: Database,
    clock: FrozenClock,
    user: object,
    services: WorkerServices,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """前置重建取消 → 终态 cancelled 且不投递 report_generate。"""
    user_id = user.user_id  # type: ignore[attr-defined]
    report_id = await _seed_report(app_db, user_id)
    queue = JobQueue(app_db, clock)
    params = {
        "period": "2026-05",
        "include_exploratory": False,
        "rf_annual": "0.015",
        "follow_up": "report_generate",
        "report_id": report_id,
        "report_type": "monthly",
        "trigger": "manual",
    }
    async with app_db.tenant_tx(user_id) as session:
        entry_id, _ = await queue.enqueue(
            session,
            kind="rebuild_period",
            user_id=user_id,
            scope_key=f"{user_id}:period:2026-05",
            params=params,
        )
    async with app_db.tenant_tx(user_id) as session:
        await session.execute(
            update(Job).where(Job.id == entry_id).values(status=JobStatus.RUNNING.value)
        )
        await queue.request_cancel(session, entry_id)

    async def fake_build(session: object, **kwargs: object) -> dict[str, object]:
        checkpoint = kwargs["checkpoint"]
        if await checkpoint(10, "rounds"):  # type: ignore[operator]
            return {"cancelled": True}
        return {"period": kwargs["period"]}

    monkeypatch.setattr("stock_review.application.rebuild_period.build_period", fake_build)
    payload = {"id": entry_id, "user_id": str(user_id), "params": params}
    async with app_db.tenant_tx(user_id) as session:
        await rebuild_period_job(queue, session, payload, clock, services.market_data)  # type: ignore[arg-type]

    async with app_db.tenant_tx(user_id) as session:
        entry = await queue.get(session, entry_id)
        chained = await queue.get_latest_for_report(session, user_id, report_id)
    assert entry is not None and entry.status == JobStatus.CANCELLED.value
    assert chained is not None and chained.id == entry_id  # 没有后续 report_generate


async def test_report_generate_succeeds_without_calling_build_period(
    client: object,
    api_prefix: str,
    user: object,
    app_db: Database,
    clock: FrozenClock,
    settings: Settings,
    services: WorkerServices,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = user.user_id  # type: ignore[attr-defined]
    report_id = await _seed_report(app_db, user_id)
    await _seed_bill_range(app_db, user_id)
    job_id = await _enqueue_report(app_db, clock, user_id, report_id)
    queue = JobQueue(app_db, clock)

    calls: list[str] = []

    async def fake_build(session: object, **kwargs: object) -> dict[str, object]:
        calls.append(str(kwargs["period"]))
        return {"period": kwargs["period"], "cancelled": False}

    monkeypatch.setattr("stock_review.application.report_build.build_period", fake_build)
    services = replace(services, llm=FakeProvider([_PLAN, _MARKDOWN]))

    from stock_worker.handlers import _report_generate as handler

    async with app_db.tenant_tx(user_id) as session:
        result = await handler(
            queue, session, _job_payload(job_id, user_id, report_id), clock, services
        )  # type: ignore[arg-type]

    assert result is not None and result["status"] == "succeeded"
    assert calls == []  # report_generate 不再内嵌 build_period

    async with app_db.tenant_tx(user_id) as session:
        row = await ReportRepository(session).get_for_user(user_id, report_id)
        assert row is not None and row["status"] == "succeeded"
        assert row["turn_id"]
        message = await ChatRepository(session).assistant_message_for_turn(
            user_id, str(row["turn_id"])
        )
    assert message is not None and message["content"] == _MARKDOWN

    resp = await client.get(f"{api_prefix}/jobs/{job_id}", headers=user.headers)  # type: ignore[attr-defined]
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == JobStatus.SUCCEEDED.value
    assert body["result_ref"] == report_id


# ── TR-9.2：单飞 / 取消 / 重试上限 ──────────────────────────────


async def test_report_generate_single_flight(
    app_db: Database, clock: FrozenClock, user: object
) -> None:
    user_id = user.user_id  # type: ignore[attr-defined]
    report_id = await _seed_report(app_db, user_id)
    queue = JobQueue(app_db, clock)
    scope = f"{user_id}:report:monthly:2026-05:manual"
    params = {"report_id": report_id, "type": "monthly", "period": "2026-05", "trigger": "manual"}

    async with app_db.tenant_tx(user_id) as session:
        first, _ = await queue.enqueue(
            session, kind="report_generate", user_id=user_id, scope_key=scope, params=params
        )
    async with app_db.tenant_tx(user_id) as session:
        second, reused = await queue.enqueue(
            session, kind="report_generate", user_id=user_id, scope_key=scope, params=params
        )
    assert second == first and reused is True

    async with app_db.tenant_tx(user_id) as session:
        with pytest.raises(ApiError) as exc:
            await queue.enqueue(
                session,
                kind="report_generate",
                user_id=user_id,
                scope_key=scope,
                params={**params, "period": "2026-04"},
            )
    assert exc.value.code is ErrorCode.JOB_ALREADY_RUNNING


async def test_report_generate_cancelled_marks_failed(
    app_db: Database,
    clock: FrozenClock,
    user: object,
    services: WorkerServices,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = user.user_id  # type: ignore[attr-defined]
    report_id = await _seed_report(app_db, user_id)
    job_id = await _enqueue_report(app_db, clock, user_id, report_id)
    queue = JobQueue(app_db, clock)

    async with app_db.tenant_tx(user_id) as session:
        await session.execute(
            update(Job).where(Job.id == job_id).values(status=JobStatus.RUNNING.value)
        )
        await queue.request_cancel(session, job_id)

    async def fake_build(session: object, **kwargs: object) -> dict[str, object]:
        return {"period": kwargs["period"], "cancelled": False}

    monkeypatch.setattr("stock_review.application.report_build.build_period", fake_build)
    services = replace(services, llm=FakeProvider([_PLAN, _MARKDOWN]))

    async with app_db.tenant_tx(user_id) as session:
        result = await _report_generate(  # type: ignore[arg-type]
            queue, session, _job_payload(job_id, user_id, report_id), clock, services
        )

    assert result is not None and result["status"] == "failed"
    async with app_db.tenant_tx(user_id) as session:
        row = await ReportRepository(session).get_for_user(user_id, report_id)
        job = await queue.get(session, job_id)
    assert row is not None and row["status"] == "failed" and row["turn_id"] is None
    assert job is not None and job.status == JobStatus.FAILED.value


async def test_report_generate_llm_failure_is_retryable_up_to_three(
    app_db: Database,
    clock: FrozenClock,
    user: object,
    services: WorkerServices,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = user.user_id  # type: ignore[attr-defined]
    report_id = await _seed_report(app_db, user_id)
    await _seed_bill_range(app_db, user_id)
    job_id = await _enqueue_report(app_db, clock, user_id, report_id)
    queue = JobQueue(app_db, clock)

    async def fake_build(session: object, **kwargs: object) -> dict[str, object]:
        return {"period": kwargs["period"], "cancelled": False}

    monkeypatch.setattr("stock_review.application.report_build.build_period", fake_build)
    services = replace(services, llm=_FailingProvider())  # type: ignore[arg-type]

    # 先独立事务置 running：handler 内 `progress_committed` 会用另一条连接更新同一
    # job 行，若与本事务的 UPDATE 同事务会自锁。
    async with app_db.tenant_tx(user_id) as session:
        await session.execute(
            update(Job).where(Job.id == job_id).values(status=JobStatus.RUNNING.value)
        )

    async with app_db.tenant_tx(user_id) as session:
        with pytest.raises(ApiError):
            await _report_generate(  # type: ignore[arg-type]
                queue, session, _job_payload(job_id, user_id, report_id), clock, services
            )

    async with app_db.tenant_tx(user_id) as session:
        job = await queue.get(session, job_id)
        assert job is not None and job.max_attempts == 3
        retry = await queue.fail_or_retry(
            session, job_id, error_code=ErrorCode.INTERNAL_ERROR.value, error={}
        )
        assert retry is JobStatus.PENDING

    async with app_db.tenant_tx(user_id) as session:
        await session.execute(
            update(Job).where(Job.id == job_id).values(status=JobStatus.RUNNING.value, attempt=3)
        )
        terminal = await queue.fail_or_retry(
            session, job_id, error_code=ErrorCode.INTERNAL_ERROR.value, error={}
        )
    assert terminal is JobStatus.FAILED
    async with app_db.tenant_tx(user_id) as session:
        row = await session.scalar(select(Job.status).where(Job.id == job_id))
    assert row == JobStatus.FAILED.value
