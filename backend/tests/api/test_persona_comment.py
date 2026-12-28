"""画像 LLM 短评写入快照 + API-158/159/160 适配验收（设计 §7.3/§7.4）。"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from stock_contracts.clock import FrozenClock
from stock_contracts.prompts import PERSONA_COMMENT_DEFAULT_USER_PROMPT, compute_prompt_hash
from stock_delivery.chat.provider import FakeProvider
from stock_delivery.strategy.persona_comment import PersonaCommentGenerator
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.jobs import JobQueue
from stock_review.application.persona import run_persona_job

pytestmark = pytest.mark.api

_API = "/api/v1"
_NOW = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
_VALID_TEXT = "本期样本不足，暂不判断。"
_PERIOD = {"period_start": "2026-01-01", "period_end": "2026-01-31"}


def _headers(account: Any, *, key: str) -> dict[str, str]:
    return {**account.headers, "Idempotency-Key": key.ljust(16, "0")}


async def _post_rebuild(
    client: httpx.AsyncClient,
    account: Any,
    *,
    key: str,
    use_llm: Any = ...,
    period: dict | None = None,
) -> httpx.Response:
    body = dict(period or _PERIOD)
    if use_llm is not ...:
        body["use_llm"] = use_llm
    return await client.post(
        f"{_API}/persona/rebuild", json=body, headers=_headers(account, key=key)
    )


async def _run_job(
    settings: Settings,
    user: Any,
    job_id: str,
    params: dict[str, Any],
    *,
    generator: Any = None,
    now: datetime = _NOW,
) -> dict[str, Any]:
    db = Database(settings, role="app")
    queue = JobQueue(db, FrozenClock(now))
    try:
        async with db.session(user_id=user.user_id, begin=True) as session:
            job = {"id": job_id, "user_id": str(user.user_id), "params": params}
            return await run_persona_job(
                queue, session, job, FrozenClock(now), comment_generator=generator
            )
    finally:
        await db.dispose()


async def _snapshot_rows(
    engine: AsyncEngine, user_id: uuid.UUID, period_start: date, period_end: date
) -> list[dict[str, Any]]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(
                "select id::text as id, status, llm_comment_status, llm_comment_text, "
                "llm_comment_reason_code, llm_comment_prompt_hash, llm_comment_prompt_version, "
                "llm_comment_provider, llm_comment_model, llm_comment_generated_at "
                "from review.persona_snapshot where user_id = :uid "
                "and period_start = :ps and period_end = :pe order by computed_at desc"
            ),
            {"uid": user_id, "ps": period_start, "pe": period_end},
        )
        return [dict(row._mapping) for row in rows]


async def _seed_snapshot(
    engine: AsyncEngine,
    user_id: uuid.UUID,
    *,
    period_start: date,
    period_end: date,
    computed_at: datetime,
    persona_id: str | None = None,
    sample: dict[str, Any] | None = None,
    llm_comment_status: str = "not_generated",
    llm_comment_text: str | None = None,
    llm_comment_reason_code: str | None = None,
    llm_comment_generated_at: datetime | None = None,
) -> str:
    snapshot_id = persona_id or str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into review.persona_snapshot "
                "(id, user_id, period_start, period_end, status, engine_version, "
                " features_version, inputs_hash, sample, dimensions, tags, comparison, missing, "
                " computed_at, llm_comment_status, llm_comment_text, llm_comment_reason_code, "
                " llm_comment_generated_at) "
                "values (:id, :uid, :ps, :pe, 'insufficient', 'persona_engine@1.2.0', "
                " 'features@1.1', :ih, cast(:sample as jsonb), '{}'::jsonb, '[]'::jsonb, "
                " '{}'::jsonb, '[]'::jsonb, :at, :status, :ctext, :reason, :cgen)"
            ),
            {
                "id": snapshot_id,
                "uid": user_id,
                "ps": period_start,
                "pe": period_end,
                "ih": uuid.uuid4().hex + uuid.uuid4().hex,
                "sample": json.dumps(sample or {"period_kind": "custom"}),
                "at": computed_at,
                "status": llm_comment_status,
                "ctext": llm_comment_text,
                "reason": llm_comment_reason_code,
                "cgen": llm_comment_generated_at,
            },
        )
    return snapshot_id


async def test_api_160_use_llm_default_and_validation(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    # 不传 use_llm：默认 false 入队
    resp = await _post_rebuild(client, user, key="persona-use-llm-default")
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job_id"]
    async with owner_engine.connect() as conn:
        params = await conn.scalar(
            text("select params from platform.job where id = :id"), {"id": job_id}
        )
    assert params["use_llm"] is False

    # null / 非 bool → 422
    for bad in (None, "yes", 1, "true"):
        bad_resp = await client.post(
            f"{_API}/persona/rebuild",
            json={**_PERIOD, "use_llm": bad},
            headers=_headers(user, key=f"persona-bad-{str(bad)[:4]}"),
        )
        assert bad_resp.status_code == 422, f"{bad!r}: {bad_resp.text}"

    # 结束上一条在途任务，避免同 scope 参数不同 409
    async with owner_engine.begin() as conn:
        await conn.execute(
            text(
                "update platform.job set status = 'cancelled', finished_at = now() where id = :id"
            ),
            {"id": job_id},
        )

    # true 写入 params
    accepted = await _post_rebuild(client, user, key="persona-use-llm-true", use_llm=True)
    assert accepted.status_code == 202, accepted.text
    async with owner_engine.connect() as conn:
        params = await conn.scalar(
            text("select params from platform.job where id = :id"),
            {"id": accepted.json()["job_id"]},
        )
    assert params["use_llm"] is True


async def test_persona_job_disabled_then_ok_and_get_does_not_call_llm(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    period_start, period_end = date(2026, 1, 1), date(2026, 1, 31)

    # 缺省 use_llm=false：不调用 LLM，短评 disabled
    first = await _post_rebuild(client, user, key="persona-disabled")
    first_job = first.json()["job_id"]
    provider = FakeProvider([_VALID_TEXT])
    generator = PersonaCommentGenerator(llm=provider, settings=settings)
    outcome = await _run_job(
        settings,
        user,
        first_job,
        {"period_start": "2026-01-01", "period_end": "2026-01-31", "use_llm": False},
        generator=generator,
    )
    assert outcome["status"] == "succeeded", outcome
    assert outcome["comment_status"] == "disabled"
    assert provider.calls == []
    rows = await _snapshot_rows(owner_engine, user.user_id, period_start, period_end)
    assert len(rows) == 1
    row = rows[0]
    assert row["llm_comment_status"] == "disabled"
    assert row["llm_comment_text"] is None
    first_id = row["id"]

    got = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["comment"] == {
        "status": "disabled",
        "text": None,
        "reason_code": None,
        "generated_at": None,
    }
    assert provider.calls == []

    # use_llm=true：调用 1 次，写入 ok；同快照行 id 不变
    second = await _post_rebuild(client, user, key="persona-ok-one", use_llm=True)
    provider2 = FakeProvider([_VALID_TEXT])
    generator2 = PersonaCommentGenerator(llm=provider2, settings=settings)
    outcome2 = await _run_job(
        settings,
        user,
        second.json()["job_id"],
        {"period_start": "2026-01-01", "period_end": "2026-01-31", "use_llm": True},
        generator=generator2,
        now=_NOW,
    )
    assert outcome2["status"] == "succeeded", outcome2
    assert outcome2["comment_status"] == "ok"
    assert len(provider2.calls) == 1
    rows = await _snapshot_rows(owner_engine, user.user_id, period_start, period_end)
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == first_id
    assert row["llm_comment_status"] == "ok"
    assert row["llm_comment_text"] == _VALID_TEXT
    assert row["llm_comment_reason_code"] is None
    assert row["llm_comment_prompt_hash"] == compute_prompt_hash(
        PERSONA_COMMENT_DEFAULT_USER_PROMPT
    ).removeprefix("sha256:")
    assert row["llm_comment_prompt_version"] == "persona_comment@3"
    assert row["llm_comment_provider"] == "fake"
    assert row["llm_comment_model"] == "fake-chat"
    assert row["llm_comment_generated_at"] is not None

    # 重复 GET 不再调用 LLM
    got2 = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    assert got2.status_code == 200, got2.text
    comment = got2.json()["comment"]
    assert comment["status"] == "ok"
    assert comment["text"] == _VALID_TEXT
    assert comment["reason_code"] is None
    assert comment["generated_at"] is not None
    assert len(provider2.calls) == 1


async def test_persona_job_failures_degrade_and_overwrite_same_row(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    ps, pe = date(2026, 1, 1), date(2026, 1, 31)

    async def run_once(
        key: str, *, generator: Any, now: datetime = _NOW
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        resp = await _post_rebuild(client, user, key=key, use_llm=True)
        assert resp.status_code == 202, resp.text
        outcome = await _run_job(
            settings,
            user,
            resp.json()["job_id"],
            {"period_start": "2026-01-01", "period_end": "2026-01-31", "use_llm": True},
            generator=generator,
            now=now,
        )
        assert outcome["status"] == "succeeded", outcome
        rows = await _snapshot_rows(owner_engine, user.user_id, ps, pe)
        assert len(rows) == 1
        return outcome, rows

    # 1) generator=None → LLM_NOT_CONFIGURED
    outcome, rows = await run_once("persona-none", generator=None)
    assert outcome["comment_status"] == "unavailable"
    assert rows[0]["llm_comment_status"] == "unavailable"
    assert rows[0]["llm_comment_reason_code"] == "LLM_NOT_CONFIGURED"
    assert rows[0]["llm_comment_text"] is None
    snapshot_id = rows[0]["id"]

    # 2) kill switch → LLM_DISABLED（不调用 LLM）
    provider = FakeProvider([_VALID_TEXT])
    disabled_settings = settings.model_copy(update={"persona_comment_enabled": False})
    outcome, rows = await run_once(
        "persona-kill", generator=PersonaCommentGenerator(llm=provider, settings=disabled_settings)
    )
    assert rows[0]["id"] == snapshot_id
    assert rows[0]["llm_comment_reason_code"] == "LLM_DISABLED"
    assert provider.calls == []

    # 3) 校验失败 → VALIDATION_FAILED
    bad_provider = FakeProvider(["建议买入并持有至目标价。"])
    outcome, rows = await run_once(
        "persona-bad", generator=PersonaCommentGenerator(llm=bad_provider, settings=settings)
    )
    assert rows[0]["llm_comment_status"] == "unavailable"
    assert rows[0]["llm_comment_reason_code"] == "VALIDATION_FAILED"
    assert rows[0]["llm_comment_text"] is None

    # 4) 成功覆盖失败（同一行同一 persona_id）
    ok_provider = FakeProvider([_VALID_TEXT])
    outcome, rows = await run_once(
        "persona-recover", generator=PersonaCommentGenerator(llm=ok_provider, settings=settings)
    )
    assert outcome["comment_status"] == "ok"
    assert rows[0]["id"] == snapshot_id
    assert rows[0]["llm_comment_status"] == "ok"
    assert rows[0]["llm_comment_text"] == _VALID_TEXT
    assert rows[0]["llm_comment_reason_code"] is None

    # 5) 同快照再切 disabled（同一行，无重复行）
    resp = await _post_rebuild(client, user, key="persona-disabled-again", use_llm=False)
    outcome = await _run_job(
        settings,
        user,
        resp.json()["job_id"],
        {"period_start": "2026-01-01", "period_end": "2026-01-31", "use_llm": False},
    )
    assert outcome["comment_status"] == "disabled"
    rows = await _snapshot_rows(owner_engine, user.user_id, ps, pe)
    assert len(rows) == 1
    assert rows[0]["id"] == snapshot_id
    assert rows[0]["llm_comment_status"] == "disabled"
    assert rows[0]["llm_comment_text"] is None


async def test_persona_job_cancel_before_llm(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    period = {"period_start": "2026-05-01", "period_end": "2026-05-31"}
    resp = await _post_rebuild(client, user, key="persona-cancel", use_llm=True, period=period)
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job_id"]
    async with owner_engine.begin() as conn:
        await conn.execute(
            text("update platform.job set cancel_requested = true where id = :id"),
            {"id": job_id},
        )
    provider = FakeProvider([_VALID_TEXT])
    generator = PersonaCommentGenerator(llm=provider, settings=settings)
    outcome = await _run_job(
        settings,
        user,
        job_id,
        {**period, "use_llm": True},
        generator=generator,
    )
    assert outcome["status"] == "cancelled"
    assert provider.calls == []
    rows = await _snapshot_rows(owner_engine, user.user_id, date(2026, 5, 1), date(2026, 5, 31))
    assert rows == []


async def test_persona_job_uses_prompt_override(
    client: httpx.AsyncClient, user: Any, settings: Settings, owner_engine: AsyncEngine
) -> None:
    default = await client.get(f"{_API}/prompt-templates/persona/comment", headers=user.headers)
    template = "只写标签：{{ tags }}"
    put = await client.put(
        f"{_API}/prompt-templates/persona/comment",
        headers={**user.headers, "If-Match": default.json()["content_hash"]},
        json={"content": template},
    )
    assert put.status_code == 200, put.text
    override_hash = put.json()["content_hash"]

    resp = await _post_rebuild(client, user, key="persona-prompt-override", use_llm=True)
    provider = FakeProvider([_VALID_TEXT])
    generator = PersonaCommentGenerator(llm=provider, settings=settings)
    outcome = await _run_job(
        settings,
        user,
        resp.json()["job_id"],
        {"period_start": "2026-01-01", "period_end": "2026-01-31", "use_llm": True},
        generator=generator,
    )
    assert outcome["comment_status"] == "ok"
    assert len(provider.calls) == 1
    messages = provider.calls[0]["messages"]
    assert messages[0]["content"].startswith("你是交易行为复盘助手")
    assert messages[1]["content"].startswith("只写标签：")
    rows = await _snapshot_rows(owner_engine, user.user_id, date(2026, 1, 1), date(2026, 1, 31))
    assert rows[0]["llm_comment_prompt_hash"] == override_hash.removeprefix("sha256:")


async def test_api_158_comment_four_states(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    await _seed_snapshot(
        owner_engine,
        user.user_id,
        period_start=date(2025, 3, 1),
        period_end=date(2025, 3, 31),
        computed_at=_NOW,
    )
    await _seed_snapshot(
        owner_engine,
        user.user_id,
        period_start=date(2025, 4, 1),
        period_end=date(2025, 4, 30),
        computed_at=_NOW,
        llm_comment_status="disabled",
    )
    await _seed_snapshot(
        owner_engine,
        user.user_id,
        period_start=date(2025, 5, 1),
        period_end=date(2025, 5, 31),
        computed_at=_NOW,
        llm_comment_status="unavailable",
        llm_comment_reason_code="LLM_RATE_LIMITED",
    )
    await _seed_snapshot(
        owner_engine,
        user.user_id,
        period_start=date(2025, 6, 1),
        period_end=date(2025, 6, 30),
        computed_at=_NOW,
        llm_comment_status="ok",
        llm_comment_text=_VALID_TEXT,
        llm_comment_generated_at=_NOW,
    )

    cases = [
        (
            "2025-03-01",
            "2025-03-31",
            {"status": "not_generated", "text": None, "reason_code": None, "generated_at": None},
        ),
        (
            "2025-04-01",
            "2025-04-30",
            {"status": "disabled", "text": None, "reason_code": None, "generated_at": None},
        ),
        (
            "2025-05-01",
            "2025-05-31",
            {
                "status": "unavailable",
                "text": None,
                "reason_code": "LLM_RATE_LIMITED",
                "generated_at": None,
            },
        ),
    ]
    for start, end, expected in cases:
        resp = await client.get(
            f"{_API}/persona",
            params={"period_start": start, "period_end": end},
            headers=user.headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["comment"] == expected

    ok_resp = await client.get(
        f"{_API}/persona",
        params={"period_start": "2025-06-01", "period_end": "2025-06-30"},
        headers=user.headers,
    )
    assert ok_resp.status_code == 200, ok_resp.text
    comment = ok_resp.json()["comment"]
    assert comment["status"] == "ok"
    assert comment["text"] == _VALID_TEXT
    assert comment["reason_code"] is None
    assert comment["generated_at"] is not None

    empty = await client.get(f"{_API}/persona", headers=user.headers)
    # 空账号（无快照）只验证 comment 字段为 null；这里已有种子，改为校验不存在期间
    missing_period = await client.get(
        f"{_API}/persona",
        params={"period_start": "2024-02-01", "period_end": "2024-02-29"},
        headers=user.headers,
    )
    assert missing_period.status_code == 200, missing_period.text
    assert missing_period.json()["comment"] is None
    assert empty.status_code == 200


async def test_api_159_year_dedupe_and_period_kind_normalized(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    old_id = await _seed_snapshot(
        owner_engine,
        user.user_id,
        period_start=date(2025, 2, 1),
        period_end=date(2025, 2, 28),
        computed_at=_NOW,
        sample={"period_kind": "month"},
    )
    new_id = await _seed_snapshot(
        owner_engine,
        user.user_id,
        period_start=date(2025, 2, 1),
        period_end=date(2025, 2, 28),
        computed_at=_NOW.replace(hour=10),
        sample={"period_kind": "month"},
        llm_comment_status="ok",
        llm_comment_text=_VALID_TEXT,
        llm_comment_generated_at=_NOW.replace(hour=10),
    )
    await _seed_snapshot(
        owner_engine,
        user.user_id,
        period_start=date(2024, 1, 1),
        period_end=date(2024, 12, 31),
        computed_at=_NOW,
        sample={"period_kind": "year"},
    )

    deduped = await client.get(
        f"{_API}/persona/history",
        params={"year": 2025, "dedupe": "true", "limit": 10},
        headers=user.headers,
    )
    assert deduped.status_code == 200, deduped.text
    items = deduped.json()["items"]
    assert len(items) == 1
    item = items[0]
    assert item["persona_id"] == new_id
    assert item["sample"]["period_kind"] == "custom"
    assert "comment" not in item
    assert "llm_comment_status" not in item
    assert "llm_comment_text" not in item

    raw = await client.get(
        f"{_API}/persona/history",
        params={"year": 2025, "limit": 10},
        headers=user.headers,
    )
    assert raw.status_code == 200, raw.text
    ids = [entry["persona_id"] for entry in raw.json()["items"]]
    assert ids == [new_id, old_id]

    for bad_params in ({"year": 0}, {"year": 2101}, {"limit": 201}):
        bad = await client.get(f"{_API}/persona/history", params=bad_params, headers=user.headers)
        assert bad.status_code == 422, f"{bad_params}: {bad.text}"
