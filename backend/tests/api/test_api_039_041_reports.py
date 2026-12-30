"""API-039~041 报告生成/列表/详情验收（Task 10）。

- TR-10.1：202 返回 report_id/job_id + Location；同 Idempotency-Key 重放同一 report_id；
  非法 type/period/缺幂等键 → 422；admin 403；跨租户 404。
- TR-10.2：列表默认每 period 最新 2 份，按 period 倒序；`include_all` 缺 period → 422。
- TR-10.3：详情返回 Markdown 正文 + turn_id + data_as_of；pending 无正文 → 409。
- TR-2.4/2.5（Task 2 遗留）：报告 turn 不进 `GET /chat/conversation`；清空对话不删报告。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncEngine
from stock_contracts.enums import JobStatus
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.models import Job
from stock_platform.repositories.chat import ChatRepository
from stock_review.repositories.report import ReportRepository

pytestmark = [pytest.mark.api]

_REPORT_CONTENT = "## 本月概览\n报告正文：本期账户运行平稳。"
_TURN_QUESTION = "生成 2026-05 月报"


@pytest_asyncio.fixture
async def app_db(settings: Settings) -> AsyncIterator[Database]:
    db = Database(settings, role="app")
    try:
        yield db
    finally:
        await db.dispose()


def _idem() -> dict[str, str]:
    return {"Idempotency-Key": uuid.uuid4().hex}


async def _create_report(
    client: httpx.AsyncClient,
    api_prefix: str,
    headers: dict[str, str],
    *,
    report_type: str = "monthly",
    period: str = "2026-05",
) -> dict[str, object]:
    resp = await client.post(
        f"{api_prefix}/reports",
        json={"type": report_type, "period": period},
        headers={**headers, **_idem()},
    )
    assert resp.status_code == 202, resp.text
    return resp.json()


async def _complete_report(
    db: Database, user_id: uuid.UUID, report_id: str, *, content: str = _REPORT_CONTENT
) -> str:
    """把 pending 报告补齐成「succeeded + assistant 正文 + turn」以测列表/详情。"""
    async with db.tenant_tx(user_id) as session:
        chat = ChatRepository(session)
        conversation, _ = await chat.get_or_create_conversation(user_id, kind="report")
        conversation_id = str(conversation["id"])
        turn = await chat.create_turn(
            user_id=user_id, conversation_id=conversation_id, question=_TURN_QUESTION
        )
        turn_id = str(turn["id"])
        await chat.append_message(
            user_id=user_id,
            conversation_id=conversation_id,
            turn_id=turn_id,
            role="user",
            content=_TURN_QUESTION,
            status="ok",
        )
        message = await chat.append_message(
            user_id=user_id,
            conversation_id=conversation_id,
            turn_id=turn_id,
            role="assistant",
            content=content,
            status="ok",
        )
        await chat.update_turn(
            user_id,
            turn_id,
            status="succeeded",
            assistant_message_id=str(message["id"]),
            latency_ms=0,
        )
        repo = ReportRepository(session)
        await repo.bind_turn(user_id, report_id, turn_id)
        await repo.mark_succeeded(
            user_id,
            report_id,
            data_as_of=date(2026, 5, 29),
            finished_at=datetime.now(UTC),
        )
    return turn_id


# ── TR-10.1：生成 + 幂等 + 校验 + 越权 ─────────────────────────


async def test_create_report_accepted_and_idempotent(
    client: httpx.AsyncClient,
    api_prefix: str,
    user: object,
) -> None:
    headers = {**user.headers, **_idem()}  # type: ignore[attr-defined]
    resp = await client.post(
        f"{api_prefix}/reports", json={"type": "monthly", "period": "2026-05"}, headers=headers
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["report_id"].startswith("rpt_")
    assert body["job_id"]
    assert body["type"] == "report_generate" and body["status"] == "pending"
    assert resp.headers["Location"] == f"/api/v1/jobs/{body['job_id']}"

    replay = await client.post(
        f"{api_prefix}/reports", json={"type": "monthly", "period": "2026-05"}, headers=headers
    )
    assert replay.status_code == 202
    assert replay.json()["report_id"] == body["report_id"]
    assert replay.json()["job_id"] == body["job_id"]
    assert replay.headers.get("Idempotency-Replayed") == "true"


async def test_create_report_enqueues_sync_asset_quotes_precondition(
    client: httpx.AsyncClient,
    api_prefix: str,
    user: object,
    owner_engine: AsyncEngine | None,
) -> None:
    """API-039 入口 job 为前置 sync_asset_quotes（→ rebuild_period → report_generate）。"""
    assert owner_engine is not None
    user_id = user.user_id  # type: ignore[attr-defined]
    created = await _create_report(client, api_prefix, user.headers)  # type: ignore[attr-defined]

    async with owner_engine.begin() as conn:
        row = (
            (
                await conn.execute(
                    text("select kind, scope_key, params, status from platform.job where id = :id"),
                    {"id": created["job_id"]},
                )
            )
            .mappings()
            .first()
        )
    assert row is not None
    assert row["kind"] == "sync_asset_quotes"
    assert row["scope_key"] == f"{user_id}:assets"
    assert row["status"] == "pending"
    params = row["params"]
    assert params == {
        "mode": "auto",
        "follow_up": "rebuild_period",
        "period": "2026-05",
        "include_exploratory": False,
        "rf_annual": "0.015",
        "report_id": created["report_id"],
        "report_type": "monthly",
        "trigger": "manual",
    }

    # 同报告/同 period 链路运行中再次发起（新幂等键）→ 409 JOB_ALREADY_RUNNING。
    conflict = await client.post(
        f"{api_prefix}/reports",
        json={"type": "monthly", "period": "2026-05"},
        headers={**user.headers, **_idem()},  # type: ignore[attr-defined]
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "JOB_ALREADY_RUNNING"

    # 统一单飞：入口补拉共享 `{user}:assets`，同 period 的 API-083 异参 → 409。
    rebuild = await client.post(
        f"{api_prefix}/jobs/rebuild-period",
        json={"period": "2026-05"},
        headers={**user.headers, **_idem()},  # type: ignore[attr-defined]
    )
    assert rebuild.status_code == 409, rebuild.text
    assert rebuild.json()["code"] == "JOB_ALREADY_RUNNING"


async def test_create_report_validation(
    client: httpx.AsyncClient,
    api_prefix: str,
    user: object,
) -> None:
    bad_month = await client.post(
        f"{api_prefix}/reports",
        json={"type": "monthly", "period": "2026"},
        headers={**user.headers, **_idem()},  # type: ignore[attr-defined]
    )
    assert bad_month.status_code == 422
    assert bad_month.json()["code"] == "INVALID_PERIOD"

    bad_year = await client.post(
        f"{api_prefix}/reports",
        json={"type": "annual", "period": "2026-05"},
        headers={**user.headers, **_idem()},  # type: ignore[attr-defined]
    )
    assert bad_year.status_code == 422
    assert bad_year.json()["code"] == "INVALID_PERIOD"

    missing_key = await client.post(
        f"{api_prefix}/reports",
        json={"type": "monthly", "period": "2026-05"},
        headers=user.headers,  # type: ignore[attr-defined]
    )
    assert missing_key.status_code == 422
    assert missing_key.json()["code"] == "VALIDATION_ERROR"


async def test_create_report_admin_forbidden(
    client: httpx.AsyncClient, api_prefix: str, admin: object
) -> None:
    resp = await client.post(
        f"{api_prefix}/reports",
        json={"type": "monthly", "period": "2026-05"},
        headers={**admin.headers, **_idem()},  # type: ignore[attr-defined]
    )
    assert resp.status_code == 403
    assert resp.json()["code"] == "ADMIN_CANNOT_READ_TRADES"


async def test_get_report_cross_tenant_not_found(
    client: httpx.AsyncClient, api_prefix: str, user: object, account_factory: object
) -> None:
    created = await _create_report(client, api_prefix, user.headers)  # type: ignore[attr-defined]
    other = await account_factory(email="other@example.com")  # type: ignore[operator]
    resp = await client.get(f"{api_prefix}/reports/{created['report_id']}", headers=other.headers)
    assert resp.status_code == 404
    assert resp.json()["code"] == "NOT_FOUND"


# ── TR-10.2：列表 ─────────────────────────────────────────────


async def test_list_reports_latest_two_per_period(
    client: httpx.AsyncClient, api_prefix: str, user: object, app_db: Database
) -> None:
    for period in ("2025-04", "2026-04", "2026-05"):
        created = await _create_report(client, api_prefix, user.headers, period=period)  # type: ignore[attr-defined]
        # 统一单飞：入口 sync_asset_quotes 共享 `{user}:assets`；先把上一期入口
        # job 置终态，才能继续创建下一期的报告（仅测列表分组，不执行真实任务）。
        async with app_db.tenant_tx(user.user_id) as session:  # type: ignore[attr-defined]
            await session.execute(
                update(Job)
                .where(Job.id == str(created["job_id"]))
                .values(status=JobStatus.SUCCEEDED.value)
            )

    resp = await client.get(f"{api_prefix}/reports?type=monthly", headers=user.headers)  # type: ignore[attr-defined]
    assert resp.status_code == 200, resp.text
    periods = [item["period"] for item in resp.json()["items"]]
    assert periods == ["2026-05", "2026-04", "2025-04"]

    bad = await client.get(
        f"{api_prefix}/reports?type=monthly&include_all=true",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    assert bad.status_code == 422
    assert bad.json()["code"] == "VALIDATION_ERROR"


async def test_report_list_and_detail_reflect_terminal_job_failure(
    client: httpx.AsyncClient,
    api_prefix: str,
    user: object,
    app_db: Database,
) -> None:
    """历史 pending 行 + 已失败任务 → 列表/详情按 failed 展示（无需改写数据库）。"""
    created = await _create_report(client, api_prefix, user.headers)  # type: ignore[attr-defined]
    async with app_db.tenant_tx(user.user_id) as session:
        await session.execute(
            update(Job)
            .where(Job.id == str(created["job_id"]))
            .values(
                status=JobStatus.FAILED.value,
                error_code="INTERNAL_ERROR",
                error={"code": "INTERNAL_ERROR", "detail": "本期没有账单数据：账单止于 2025-12-31"},
            )
        )

    listed = await client.get(f"{api_prefix}/reports?type=monthly", headers=user.headers)  # type: ignore[attr-defined]
    assert listed.status_code == 200, listed.text
    item = listed.json()["items"][0]
    assert item["report_id"] == created["report_id"]
    assert item["status"] == "failed"

    detail = await client.get(
        f"{api_prefix}/reports/{created['report_id']}",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["status"] == "failed"
    assert "本期没有账单数据" in body["error"]


# ── TR-10.3：详情 / 未就绪 / 清空对话保留 ─────────────────────


async def test_report_detail_content_and_not_ready(
    client: httpx.AsyncClient,
    api_prefix: str,
    user: object,
    app_db: Database,
) -> None:
    pending = await _create_report(client, api_prefix, user.headers)  # type: ignore[attr-defined]
    not_ready = await client.get(
        f"{api_prefix}/reports/{pending['report_id']}",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    assert not_ready.status_code == 409
    assert not_ready.json()["code"] == "REPORT_NOT_READY"

    turn_id = await _complete_report(app_db, user.user_id, str(pending["report_id"]))
    detail = await client.get(
        f"{api_prefix}/reports/{pending['report_id']}",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["status"] == "succeeded"
    assert body["content"] == _REPORT_CONTENT
    assert body["turn_id"] == turn_id
    assert body["data_as_of"] == "2026-05-29"

    listed = await client.get(f"{api_prefix}/reports?type=monthly", headers=user.headers)  # type: ignore[attr-defined]
    item = listed.json()["items"][0]
    assert item["preview"].startswith("## 本月概览")


async def test_report_turn_excluded_from_chat_and_survives_clear(
    client: httpx.AsyncClient,
    api_prefix: str,
    user: object,
    app_db: Database,
) -> None:
    created = await _create_report(client, api_prefix, user.headers)  # type: ignore[attr-defined]
    await _complete_report(app_db, user.user_id, str(created["report_id"]))

    async with app_db.tenant_tx(user.user_id) as session:
        chat = ChatRepository(session)
        conversation, _ = await chat.get_or_create_conversation(user.user_id, kind="chat")
        conversation_id = str(conversation["id"])
        turn = await chat.create_turn(
            user_id=user.user_id, conversation_id=conversation_id, question="你好"
        )
        await chat.append_message(
            user_id=user.user_id,
            conversation_id=conversation_id,
            turn_id=str(turn["id"]),
            role="user",
            content="你好",
            status="ok",
        )
        await chat.append_message(
            user_id=user.user_id,
            conversation_id=conversation_id,
            turn_id=str(turn["id"]),
            role="assistant",
            content="你好，有什么可以帮你？",
            status="ok",
        )

    conversation_resp = await client.get(f"{api_prefix}/chat/conversation", headers=user.headers)  # type: ignore[attr-defined]
    assert conversation_resp.status_code == 200
    contents = [item["content"] for item in conversation_resp.json()["messages"]]
    assert _REPORT_CONTENT not in contents

    cleared = await client.delete(f"{api_prefix}/chat/conversation", headers=user.headers)  # type: ignore[attr-defined]
    assert cleared.status_code == 204

    detail = await client.get(
        f"{api_prefix}/reports/{created['report_id']}",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    assert detail.status_code == 200
    assert detail.json()["content"] == _REPORT_CONTENT


# ── API-113 × 报告 turn：调用与事件稳定关联 ──────────────────


async def test_report_turn_trace_links_calls_to_events(
    client: httpx.AsyncClient,
    api_prefix: str,
    user: object,
    app_db: Database,
) -> None:
    """报告 turn（conversation.kind=report）复用 trace，并返回调用↔事件关联字段。"""
    created = await _create_report(client, api_prefix, user.headers)  # type: ignore[attr-defined]
    turn_id = await _complete_report(app_db, user.user_id, str(created["report_id"]))
    async with app_db.tenant_tx(user.user_id) as session:
        chat = ChatRepository(session)
        conversation, _ = await chat.get_or_create_conversation(user.user_id, kind="report")
        conversation_id = str(conversation["id"])
        await chat.append_event(
            user_id=user.user_id,
            turn_id=turn_id,
            seq=1,
            kind="tool.call.started",
            phase="execute",
            payload={"call_id": "call_1", "tool": "load_report"},
        )
        await chat.append_event(
            user_id=user.user_id,
            turn_id=turn_id,
            seq=2,
            kind="tool.call.succeeded",
            phase="execute",
            payload={"call_id": "call_1", "tool": "load_report", "status": "ok"},
        )
        await chat.append_event(
            user_id=user.user_id,
            turn_id=turn_id,
            seq=3,
            kind="model.thinking.completed",
            phase="think",
            payload={"purpose": "compose", "status": "ok"},
        )
        await chat.record_tool_call(
            user_id=user.user_id,
            turn_id=turn_id,
            seq=1,
            tool_name="load_report",
            args={"period": "2026-05"},
            result={"status": "ok"},
            status="ok",
            row_count=3,
        )
        await chat.record_llm_call(
            user_id=user.user_id,
            turn_id=turn_id,
            seq=1,
            purpose="compose",
            provider="zhipu",
            model="glm-4.7-flash",
            prompt_version="report.compose.v1",
            request={"messages": []},
            response={"content": "正文"},
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
            latency_ms=100,
            status="ok",
        )

    resp = await client.get(f"{api_prefix}/chat/turns/{turn_id}/trace", headers=user.headers)  # type: ignore[attr-defined]
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["turn"]["conversation_id"] == conversation_id
    tool_calls = body["tool_calls"]
    assert len(tool_calls) == 1
    assert tool_calls[0]["call_id"] == "call_1"
    assert tool_calls[0]["event_seq"] == 2
    assert tool_calls[0]["event_kind"] == "tool.call.succeeded"
    llm_calls = body["llm_calls"]
    assert len(llm_calls) == 1
    assert llm_calls[0]["event_seq"] == 3
    assert llm_calls[0]["event_kind"] == "model.thinking.completed"
    events_by_seq = {item["seq"]: item for item in body["events"]}
    assert events_by_seq[2]["ref_type"] == "tool_call"
    assert events_by_seq[2]["ref_id"] == tool_calls[0]["id"]
    assert events_by_seq[3]["ref_type"] == "llm_call"
    assert events_by_seq[3]["ref_id"] == llm_calls[0]["id"]
