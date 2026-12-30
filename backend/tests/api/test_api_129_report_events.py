"""API-129 报告生成进度 SSE 验收（2026-12-15）。

- happy：终态任务订阅 → `meta` + `progress`(queued) + `done`，帧带 `report_id/period`。
- 越权：跨租户 / 不存在的 report_id → 404 且不建立事件流；admin → 403。
- 续传：`Last-Event-ID` 头生效（优先于同名 query），只补发更大 seq。
- 参数：非法 `Last-Event-ID` → 400 INVALID_CURSOR（建立流之前拒绝，不挂起）。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import update
from stock_contracts.clock import FrozenClock
from stock_contracts.enums import JobStatus
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.jobs import JobQueue
from stock_platform.models import Job

pytestmark = [pytest.mark.api]


@pytest_asyncio.fixture
async def app_db(settings: Settings) -> AsyncIterator[Database]:
    db = Database(settings, role="app")
    try:
        yield db
    finally:
        await db.dispose()


async def _create_report(
    client: httpx.AsyncClient,
    api_prefix: str,
    headers: dict[str, str],
    *,
    period: str = "2026-05",
) -> dict[str, object]:
    resp = await client.post(
        f"{api_prefix}/reports",
        json={"type": "monthly", "period": period},
        headers={**headers, "Idempotency-Key": uuid.uuid4().hex},
    )
    assert resp.status_code == 202, resp.text
    return resp.json()


async def _read_stream(resp: httpx.Response) -> str:
    async def _collect() -> str:
        return "".join([chunk async for chunk in resp.aiter_text()])

    async with asyncio.timeout(10):
        return await _collect()


async def test_report_events_streams_meta_progress_done(
    client: httpx.AsyncClient,
    api_prefix: str,
    user: object,
    app_db: Database,
) -> None:
    headers = user.headers  # type: ignore[attr-defined]
    created = await _create_report(client, api_prefix, headers)
    report_id = str(created["report_id"])
    job_id = str(created["job_id"])

    queue = JobQueue(app_db, FrozenClock(datetime(2026, 5, 31, 8, 0, tzinfo=UTC)))
    async with app_db.tenant_tx(user.user_id) as session:  # type: ignore[attr-defined]
        await queue.finish(
            session,
            job_id,
            status=JobStatus.SUCCEEDED,
            result={"turn_id": "trn_129", "data_as_of": "2026-05-31"},
            result_ref=f"/api/v1/reports/{report_id}",
        )

    async with client.stream(
        "GET", f"{api_prefix}/reports/{report_id}/events", headers=headers
    ) as resp:
        assert resp.status_code == 200, resp.text
        assert resp.headers["content-type"].startswith("text/event-stream")
        text = await _read_stream(resp)

    assert "event: meta" in text
    frames = [
        json.loads(line[len("data: ") :]) for line in text.splitlines() if line.startswith("data: ")
    ]
    meta_frame = next(item for item in frames if "report_id" in item)
    assert meta_frame["report_id"] == report_id
    assert meta_frame["period"] == "2026-05"
    assert "event: progress" in text  # queued 状态重放
    assert "event: done" in text
    done_frame = next(item for item in frames if item.get("turn_id") == "trn_129")
    assert done_frame["data_as_of"] == "2026-05-31"


async def test_report_events_404_for_unknown_and_cross_tenant(
    client: httpx.AsyncClient,
    api_prefix: str,
    user: object,
    account_factory: Callable[..., Awaitable[object]],
) -> None:
    headers = user.headers  # type: ignore[attr-defined]
    other = await account_factory()
    created = await _create_report(client, api_prefix, headers)
    report_id = str(created["report_id"])

    unknown = await client.get(f"{api_prefix}/reports/rpt_missing/events", headers=headers)
    assert unknown.status_code == 404

    cross = await client.get(
        f"{api_prefix}/reports/{report_id}/events",
        headers=other.headers,  # type: ignore[attr-defined]
    )
    assert cross.status_code == 404


async def test_report_events_admin_forbidden(
    client: httpx.AsyncClient, api_prefix: str, admin: object
) -> None:
    resp = await client.get(
        f"{api_prefix}/reports/rpt_any/events",
        headers=admin.headers,  # type: ignore[attr-defined]
    )
    assert resp.status_code == 403


async def test_report_events_resume_from_header(
    client: httpx.AsyncClient,
    api_prefix: str,
    user: object,
    app_db: Database,
) -> None:
    """`Last-Event-ID` 头优先：从 seq=1 续传只补发 succeeded→done，不重放 queued。"""
    headers = user.headers  # type: ignore[attr-defined]
    created = await _create_report(client, api_prefix, headers)
    report_id = str(created["report_id"])
    job_id = str(created["job_id"])
    queue = JobQueue(app_db, FrozenClock(datetime(2026, 5, 31, 8, 0, tzinfo=UTC)))
    async with app_db.tenant_tx(user.user_id) as session:  # type: ignore[attr-defined]
        await queue.finish(
            session,
            job_id,
            status=JobStatus.SUCCEEDED,
            result={"turn_id": "trn_129", "data_as_of": "2026-05-31"},
            result_ref=f"/api/v1/reports/{report_id}",
        )

    async with client.stream(
        "GET",
        f"{api_prefix}/reports/{report_id}/events",
        headers={**headers, "Last-Event-ID": "1"},
    ) as resp:
        assert resp.status_code == 200, resp.text
        text = await _read_stream(resp)

    assert "event: done" in text
    assert "event: progress" not in text  # seq=1 的 queued 不再重放

    # 同名 query 作为兼容回退
    async with client.stream(
        "GET",
        f"{api_prefix}/reports/{report_id}/events?Last-Event-ID=1",
        headers=headers,
    ) as resp:
        assert resp.status_code == 200, resp.text
        query_text = await _read_stream(resp)
    assert "event: done" in query_text
    assert "event: progress" not in query_text


async def test_report_events_follows_full_chain_to_report_generate(
    client: httpx.AsyncClient,
    api_prefix: str,
    user: object,
    app_db: Database,
) -> None:
    """前置 sync_asset_quotes → rebuild_period → report_generate 同一条 SSE 流逐段切换。"""
    headers = user.headers  # type: ignore[attr-defined]
    user_id = user.user_id  # type: ignore[attr-defined]
    created = await _create_report(client, api_prefix, headers)
    report_id = str(created["report_id"])
    entry_job_id = str(created["job_id"])
    queue = JobQueue(app_db, FrozenClock(datetime(2026, 5, 31, 8, 0, tzinfo=UTC)))

    async with app_db.tenant_tx(user_id) as session:
        rebuild_job_id, _ = await queue.enqueue(
            session,
            kind="rebuild_period",
            user_id=user_id,
            scope_key=f"{user_id}:period:2026-05",
            params={
                "period": "2026-05",
                "include_exploratory": False,
                "rf_annual": "0.015",
                "quotes_pull_attempted": True,
                "follow_up": "report_generate",
                "report_id": report_id,
                "report_type": "monthly",
                "trigger": "manual",
            },
            exclude_job_id=entry_job_id,
        )
        report_job_id, _ = await queue.enqueue(
            session,
            kind="report_generate",
            user_id=user_id,
            scope_key=f"{user_id}:report:monthly:2026-05:manual",
            params={
                "report_id": report_id,
                "type": "monthly",
                "period": "2026-05",
                "trigger": "manual",
            },
            exclude_job_id=rebuild_job_id,
        )
        # 让入口 sync job 保持「最新任务」（真实链路里入口先创建、后续再入队；
        # 这里先入队后续 job 再模拟建链，故把后续 job 的 created_at 拨早）。
        await session.execute(
            update(Job)
            .where(Job.id.in_([rebuild_job_id, report_job_id]))
            .values(created_at=datetime(2000, 1, 1, tzinfo=UTC))
        )
        await queue.finish(
            session,
            entry_job_id,
            status=JobStatus.SUCCEEDED,
            result={"next_job_id": rebuild_job_id},
            result_ref=f"/api/v1/jobs/{rebuild_job_id}",
        )
        await queue.finish(
            session,
            rebuild_job_id,
            status=JobStatus.SUCCEEDED,
            result={"next_job_id": report_job_id},
            result_ref=f"/api/v1/jobs/{report_job_id}",
        )
        await queue.finish(
            session,
            report_job_id,
            status=JobStatus.SUCCEEDED,
            result={"turn_id": "trn_chain", "data_as_of": "2026-05-31"},
            result_ref=report_id,
        )

    async with client.stream(
        "GET", f"{api_prefix}/reports/{report_id}/events", headers=headers
    ) as resp:
        assert resp.status_code == 200, resp.text
        async with asyncio.timeout(10):
            text_body = await _read_stream(resp)

    assert "event: meta" in text_body
    assert text_body.count('"stage": "build_done"') == 2
    assert "event: error" not in text_body
    assert "event: done" in text_body
    frames = [
        json.loads(line[len("data: ") :])
        for line in text_body.splitlines()
        if line.startswith("data: ")
    ]
    done_frame = next(item for item in frames if item.get("turn_id") == "trn_chain")
    assert done_frame["data_as_of"] == "2026-05-31"


async def test_report_events_invalid_last_event_id(
    client: httpx.AsyncClient, api_prefix: str, user: object
) -> None:
    headers = user.headers  # type: ignore[attr-defined]
    created = await _create_report(client, api_prefix, headers)
    resp = await client.get(
        f"{api_prefix}/reports/{created['report_id']}/events",
        headers={**headers, "Last-Event-ID": "abc"},
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "INVALID_CURSOR"
