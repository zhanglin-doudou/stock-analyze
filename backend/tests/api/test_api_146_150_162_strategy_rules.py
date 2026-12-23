"""认知策略 P1 抽取与规则验收（API-146~150、162；T-CS-16b）。

覆盖：抽取 202+Location/在途 409/归档 409/跨账号 404；手工规则（仅 R08 带
`rule_params`、同版本同类型重复 409）；PATCH 生成新 draft 版本与 If-Match 409；
confirm/reject 幂等 200；列表过滤/游标；重抽取 confirmed 置 superseded +
reconfirm_required、消失 clause 标记 `source_missing`。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from stock_contracts.clock import FrozenClock
from stock_contracts.strategy import (
    EXTRACTION_ERROR_LLM_UNAVAILABLE,
    EXTRACTION_PROMPT_VERSION,
    ExtractionMeta,
    ExtractionResponse,
    StrategyExtractionError,
)
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.jobs import JobQueue
from stock_review.application.strategy_rules import (
    mark_extraction_pending,
    run_extraction_job,
)

pytestmark = pytest.mark.api

_API = "/api/v1"
_NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)


def _key(suffix: str = "0001") -> str:
    return f"idem-strategy-rules-{suffix}"


def _headers(
    account: Any, *, key: str | None = None, if_match: str | None = None
) -> dict[str, str]:
    headers = dict(account.headers)
    if key is not None:
        headers["Idempotency-Key"] = key
    if if_match is not None:
        headers["If-Match"] = if_match
    return headers


async def _create(
    client: httpx.AsyncClient, account: Any, *, template_code: str = "balanced_v1"
) -> dict[str, Any]:
    response = await client.post(
        f"{_API}/strategies",
        json={"title": "规则验收策略", "template_code": template_code},
        headers=_headers(account, key=_key("create")),
    )
    assert response.status_code == 201, response.text
    return response.json()


def _manual_body(
    *,
    rule_type: str = "min_cash_ratio",
    value: str = "0.1",
    scale: int = 2,
    sample_min: int = 3,
    rule_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "rule_type": rule_type,
        "threshold": {"value": value, "scale": scale},
        "sample_min": sample_min,
    }
    if rule_params is not None:
        body["rule_params"] = rule_params
    return body


# ── API-146 抽取 ─────────────────────────────────────────
async def test_api_146_accepted_pending_and_replay(client: httpx.AsyncClient, user: Any) -> None:
    doc = await _create(client, user)
    version_id = doc["current_version"]["version_id"]
    body = {"version_id": version_id}
    first = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/extract",
        json=body,
        headers=_headers(user, key=_key("extract")),
    )
    assert first.status_code == 202, first.text
    assert first.headers["Location"].startswith("/api/v1/jobs/")
    assert first.json()["status"] == "pending"

    detail = await client.get(f"{_API}/strategies/{doc['strategy_id']}", headers=user.headers)
    assert detail.json()["current_version"]["extraction_status"] == "pending"

    replay = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/extract",
        json=body,
        headers=_headers(user, key=_key("extract")),
    )
    assert replay.status_code == 202
    assert replay.headers.get("Idempotency-Replayed") == "true"

    conflict = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/extract",
        json=body,
        headers=_headers(user, key=_key("extract-2")),
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "JOB_ALREADY_RUNNING"


async def test_api_146_archived_and_cross_account(
    client: httpx.AsyncClient, user: Any, account_factory: Any
) -> None:
    doc = await _create(client, user, template_code="low_frequency_v1")
    version_id = doc["current_version"]["version_id"]
    archived = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/archive",
        headers=_headers(user, key=_key("archive"), if_match=str(doc["version"])),
    )
    assert archived.status_code == 200, archived.text
    blocked = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/extract",
        json={"version_id": version_id},
        headers=_headers(user, key=_key("extract-archived")),
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "STRATEGY_DOC_ARCHIVED"

    owner = await account_factory()
    other = await _create(client, owner, template_code="trend_following_v1")
    intruder = await account_factory()
    cross = await client.post(
        f"{_API}/strategies/{other['strategy_id']}/extract",
        json={"version_id": other["current_version"]["version_id"]},
        headers=_headers(intruder, key=_key("extract-cross")),
    )
    assert cross.status_code == 404

    missing = await client.post(
        f"{_API}/strategies/{other['strategy_id']}/extract",
        json={"version_id": str(uuid.uuid4())},
        headers=_headers(owner, key=_key("extract-missing")),
    )
    assert missing.status_code == 404


# ── API-162 手工规则 ─────────────────────────────────────
async def test_api_162_manual_rule_only_r08_params(client: httpx.AsyncClient, user: Any) -> None:
    doc = await _create(client, user)
    created = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/rules",
        json=_manual_body(
            rule_type="stop_loss_execution",
            value="1",
            scale=0,
            rule_params={"stop_pct": "-8", "target_pct": "20", "horizon_bars": 60},
        ),
        headers=_headers(user, key=_key("rule-r08")),
    )
    assert created.status_code == 201, created.text
    rule = created.json()
    assert rule["status"] == "draft" and rule["manual_edited"] is True
    assert rule["clause_key"].startswith("manual-")
    assert rule["rule_params"]["stop_pct"] == "-8"
    assert rule["rule_params"]["horizon_bars"] == 60
    assert rule["unit"] == "days" and rule["rule_version"] == 1

    duplicate = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/rules",
        json=_manual_body(
            rule_type="stop_loss_execution",
            value="1",
            scale=0,
            rule_params={"stop_pct": "-8", "target_pct": "20", "horizon_bars": 60},
        ),
        headers=_headers(user, key=_key("rule-r08-dup")),
    )
    assert duplicate.status_code == 409

    null_params = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/rules",
        json=_manual_body(rule_type="stop_loss_execution", value="1", scale=0),
        headers=_headers(user, key=_key("rule-r08-missing")),
    )
    assert null_params.status_code == 422

    other_with_params = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/rules",
        json=_manual_body(rule_params={"stop_pct": "-8", "target_pct": "20", "horizon_bars": 60}),
        headers=_headers(user, key=_key("rule-other-params")),
    )
    assert other_with_params.status_code == 422

    bad_range = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/rules",
        json=_manual_body(
            rule_type="stop_loss_execution",
            value="1",
            scale=0,
            rule_params={"stop_pct": "8", "target_pct": "-20", "horizon_bars": 0},
        ),
        headers=_headers(user, key=_key("rule-bad-range")),
    )
    assert bad_range.status_code == 422


# ── API-148 PATCH ────────────────────────────────────────
async def test_api_148_patch_creates_new_draft_version(
    client: httpx.AsyncClient, user: Any
) -> None:
    doc = await _create(client, user)
    created = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/rules",
        json=_manual_body(),
        headers=_headers(user, key=_key("patch-rule")),
    )
    rule_id = created.json()["rule_id"]

    missing = await client.patch(
        f"{_API}/strategies/{doc['strategy_id']}/rules/{rule_id}",
        json={"sample_min": 5},
        headers=user.headers,
    )
    assert missing.status_code == 422

    patched = await client.patch(
        f"{_API}/strategies/{doc['strategy_id']}/rules/{rule_id}",
        json={"sample_min": 5, "threshold": {"value": "0.2", "scale": 2}},
        headers=_headers(user, if_match='"1"'),
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["rule_version"] == 2 and body["status"] == "draft"
    assert body["sample_min"] == 5 and body["threshold"]["value"] == "20"
    assert body["manual_edited"] is True

    stale = await client.patch(
        f"{_API}/strategies/{doc['strategy_id']}/rules/{body['rule_id']}",
        json={"sample_min": 6},
        headers=_headers(user, if_match='"1"'),
    )
    assert stale.status_code == 409


# ── API-149 / API-150 ────────────────────────────────────
async def test_api_149_150_confirm_and_reject_idempotent(
    client: httpx.AsyncClient, user: Any
) -> None:
    doc = await _create(client, user)
    created = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/rules",
        json=_manual_body(rule_type="max_mae", value="-0.1", scale=2),
        headers=_headers(user, key=_key("status-rule")),
    )
    rule_id = created.json()["rule_id"]
    confirm = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/rules/{rule_id}/confirm",
        headers=_headers(user, key=_key("confirm"), if_match='"1"'),
    )
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["status"] == "confirmed"
    replay = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/rules/{rule_id}/confirm",
        headers=_headers(user, key=_key("confirm"), if_match='"1"'),
    )
    assert replay.status_code == 200
    assert replay.headers.get("Idempotency-Replayed") == "true"

    second = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/rules",
        json=_manual_body(rule_type="min_holding_period", value="5", scale=0),
        headers=_headers(user, key=_key("reject-rule")),
    )
    reject = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/rules/{second.json()['rule_id']}/reject",
        headers=_headers(user, key=_key("reject"), if_match='"1"'),
    )
    assert reject.status_code == 200, reject.text
    assert reject.json()["status"] == "rejected"
    replay_reject = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/rules/{second.json()['rule_id']}/reject",
        headers=_headers(user, key=_key("reject"), if_match='"1"'),
    )
    assert replay_reject.status_code == 200


# ── API-147 列表 ─────────────────────────────────────────
async def test_api_147_list_filters_and_cursor(client: httpx.AsyncClient, user: Any) -> None:
    doc = await _create(client, user)
    await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/rules",
        json=_manual_body(),
        headers=_headers(user, key=_key("list-rule")),
    )
    listed = await client.get(
        f"{_API}/strategies/{doc['strategy_id']}/rules?status=draft",
        headers=user.headers,
    )
    assert listed.status_code == 200, listed.text
    assert len(listed.json()["items"]) == 1
    empty = await client.get(
        f"{_API}/strategies/{doc['strategy_id']}/rules?status=confirmed",
        headers=user.headers,
    )
    assert empty.json()["items"] == []
    bad_status = await client.get(
        f"{_API}/strategies/{doc['strategy_id']}/rules?status=nope",
        headers=user.headers,
    )
    assert bad_status.status_code == 422
    bad_cursor = await client.get(
        f"{_API}/strategies/{doc['strategy_id']}/rules?cursor=not-a-cursor",
        headers=user.headers,
    )
    assert bad_cursor.status_code == 400


# ── 重抽取语义（application 级，Fake 端口）────────────────
class _FakePort:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.calls: list[str] = []

    async def extract(self, *, content_md: str) -> ExtractionResponse:
        self.calls.append(content_md)
        return ExtractionResponse(
            payload=self.payload,
            meta=ExtractionMeta(
                provider="fake", model="fake-extract", prompt_version=EXTRACTION_PROMPT_VERSION
            ),
        )


def _payload(text: str, *, value: str = "0.1", scale: int = 2) -> dict[str, Any]:
    quote = text[0:8]
    return {
        "schema_version": "strategy_extract.v1",
        "clauses": [
            {
                "clause_key": "c1",
                "span": {"start": 0, "end": 8, "quote": quote},
                "confidence_ppm": 900000,
                "rule_type": "min_cash_ratio",
                "threshold": {"value": value, "scale": scale},
                "threshold_max": None,
                "sample_min": 3,
                "rule_params": None,
                "explanation": "现金比例下限",
            }
        ],
        "ambiguities": [],
    }


async def _run_extract(
    settings: Settings,
    user: Any,
    doc: dict[str, Any],
    payload: dict[str, Any],
    *,
    port: Any | None = None,
) -> dict[str, Any]:
    db = Database(settings, role="app")
    queue = JobQueue(db, FrozenClock(_NOW))
    strategy_id = uuid.UUID(doc["strategy_id"])
    version_id = uuid.UUID(doc["current_version"]["version_id"])
    params = {"strategy_id": str(strategy_id), "version_id": str(version_id)}
    try:
        async with db.session(user_id=user.user_id, begin=True) as session:
            job_id, _ = await queue.enqueue(
                session,
                kind="strategy_extract",
                user_id=user.user_id,
                scope_key=f"{user.user_id}:strategy_extract:{version_id}",
                params=params,
            )
            await mark_extraction_pending(
                session,
                user_id=user.user_id,
                strategy_id=strategy_id,
                version_id=version_id,
                job_id=job_id,
            )
            return await run_extraction_job(
                queue,
                session,
                {"id": job_id, "user_id": str(user.user_id), "params": params},
                FrozenClock(_NOW),
                extraction=port or _FakePort(payload),
            )
    finally:
        await db.dispose()


async def test_extraction_auto_confirm_supersede_and_source_missing(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    doc = await _create(client, user)
    text_md = doc["current_version"]["content_md"]

    first = await _run_extract(settings, user, doc, _payload(text_md))
    assert first["status"] == "succeeded"
    version = await client.get(
        f"{_API}/strategies/{doc['strategy_id']}/versions/{doc['current_version']['version_no']}",
        headers=user.headers,
    )
    assert version.status_code == 200, version.text
    summary = version.json()["extraction_summary"]
    assert summary["accepted"] == 1 and summary["rejected"] == 0
    assert version.json()["extraction_error_code"] is None
    rules = (
        await client.get(f"{_API}/strategies/{doc['strategy_id']}/rules", headers=user.headers)
    ).json()["items"]
    assert len(rules) == 1
    rule_v1 = rules[0]
    # 置信度 900000 ≥ 850000：抽取后自动 confirmed，无需人工逐条确认。
    assert rule_v1["status"] == "confirmed" and rule_v1["rule_version"] == 1
    assert rule_v1["confirmed_at"] is not None
    assert rule_v1["source_version_id"] == doc["current_version"]["version_id"]
    assert rule_v1["source_span"] == {"start": 0, "end": 8}
    assert rule_v1["source_quote"] == text_md[0:8]
    assert rule_v1["confidence_ppm"] == 900000

    # 已自动确认的规则再点确认 → 幂等 200，不报错。
    confirmed = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/rules/{rule_v1['rule_id']}/confirm",
        headers=_headers(user, key=_key("confirm-v1"), if_match='"1"'),
    )
    assert confirmed.status_code == 200, confirmed.text

    # 内容变化的高置信度规则：旧行 superseded，新行同样自动确认。
    await _run_extract(settings, user, doc, _payload(text_md, value="0.2"))
    rules = (
        await client.get(
            f"{_API}/strategies/{doc['strategy_id']}/rules?version_id={doc['current_version']['version_id']}",
            headers=user.headers,
        )
    ).json()["items"]
    versions = sorted(rules, key=lambda item: item["rule_version"])
    assert versions[0]["status"] == "superseded"
    assert versions[-1]["status"] == "confirmed" and versions[-1]["rule_version"] == 2
    assert versions[-1]["reconfirm_required"] is False

    # 已取代规则再确认 → 状态冲突码（不是 If-Match 版本冲突文案）
    stale = await client.post(
        f"{_API}/strategies/{doc['strategy_id']}/rules/{versions[0]['rule_id']}/confirm",
        headers=_headers(user, key=_key("confirm-v1-stale"), if_match='"1"'),
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["code"] == "STRATEGY_RULE_CONFLICT"
    assert "取代" in stale.json()["detail"]

    # 消失 clause：最后一条 confirmed（v2）标 source_missing，不物理删除。
    empty = {"schema_version": "strategy_extract.v1", "clauses": [], "ambiguities": []}
    await _run_extract(settings, user, doc, empty)
    async with owner_engine.connect() as conn:
        span = await conn.scalar(
            text("select source_span from review.strategy_rule where id = :rid and user_id = :uid"),
            {"rid": uuid.UUID(versions[-1]["rule_id"]), "uid": user.user_id},
        )
    assert span and span.get("source_missing") is True

    # 低置信度（600000 < 850000）：只进人工复核，留 draft 且标记 reconfirm_required。
    low = _payload(text_md, value="0.3")
    low["clauses"][0]["confidence_ppm"] = 600000
    await _run_extract(settings, user, doc, low)
    rules = (
        await client.get(
            f"{_API}/strategies/{doc['strategy_id']}/rules?version_id={doc['current_version']['version_id']}",
            headers=user.headers,
        )
    ).json()["items"]
    versions = sorted(rules, key=lambda item: item["rule_version"])
    assert versions[-1]["status"] == "draft" and versions[-1]["rule_version"] == 3
    assert versions[-1]["reconfirm_required"] is True
    assert versions[-1]["confirmed_at"] is None


# ── LLM 适配器失败走 job 状态（不放宽为 200）────────────────
class _FailingPort:
    """模拟适配器重试耗尽：抛 `StrategyExtractionError`，由 job 收口。"""

    async def extract(self, *, content_md: str) -> ExtractionResponse:
        raise StrategyExtractionError(EXTRACTION_ERROR_LLM_UNAVAILABLE, "upstream boom")


async def test_extraction_adapter_failure_marks_job_and_version_failed(
    client: httpx.AsyncClient, user: Any, settings: Settings
) -> None:
    doc = await _create(client, user)
    result = await _run_extract(settings, user, doc, {}, port=_FailingPort())
    assert result["status"] == "failed"
    assert result["error_code"] == EXTRACTION_ERROR_LLM_UNAVAILABLE

    detail = await client.get(f"{_API}/strategies/{doc['strategy_id']}", headers=user.headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["current_version"]["extraction_status"] == "failed"
    assert (
        detail.json()["current_version"]["extraction_error_code"]
        == EXTRACTION_ERROR_LLM_UNAVAILABLE
    )

    job = await client.get(f"{_API}/jobs/{result['job_id']}", headers=user.headers)
    assert job.status_code == 200, job.text
    assert job.json()["status"] == "failed"
    assert job.json()["error"]["code"] == "LLM_UNAVAILABLE"
