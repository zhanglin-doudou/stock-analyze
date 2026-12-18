"""认知策略 P1 评估验收（API-152~157；T-CS-16c）。

覆盖：创建（202 + Location、同 inputs_hash 复用 200、force 202、幂等重放）、
未激活/未构建 409、期间校验 422、取消（202 → 200 重放）、详情/结果/证据查询、
blocked 只降覆盖率、以及 API-162 手工规则并发的 DB 部分唯一索引。
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine
from stock_contracts.clock import FrozenClock
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.jobs import JobQueue
from stock_review.application.strategy_eval import run_evaluation_job

pytestmark = pytest.mark.api

_API = "/api/v1"
_NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
_PERIOD = {"period_start": "2026-01-01", "period_end": "2026-01-31"}


def _headers(
    account: Any, *, key: str | None = None, if_match: str | None = None
) -> dict[str, str]:
    headers = dict(account.headers)
    if key is not None:
        headers["Idempotency-Key"] = key.ljust(16, "0")
    if if_match is not None:
        headers["If-Match"] = if_match
    return headers


async def _create_strategy(client: httpx.AsyncClient, account: Any) -> dict[str, Any]:
    response = await client.post(
        f"{_API}/strategies",
        json={"title": "评估验收策略", "template_code": "balanced_v1"},
        headers=_headers(account, key="eval-create-doc"),
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _add_rule(
    client: httpx.AsyncClient,
    account: Any,
    strategy_id: str,
    *,
    rule_type: str = "max_single_position_weight",
    value: str = "0.20",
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
    response = await client.post(
        f"{_API}/strategies/{strategy_id}/rules",
        json=body,
        headers=_headers(account, key=f"eval-rule-{uuid.uuid4().hex[:8]}"),
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _confirm(client: httpx.AsyncClient, account: Any, strategy_id: str, rule_id: str) -> None:
    response = await client.post(
        f"{_API}/strategies/{strategy_id}/rules/{rule_id}/confirm",
        headers=_headers(account, key=f"eval-confirm-{uuid.uuid4().hex[:8]}", if_match='"1"'),
    )
    assert response.status_code == 200, response.text


async def _activate(client: httpx.AsyncClient, account: Any, strategy_id: str) -> None:
    detail = await client.get(f"{_API}/strategies/{strategy_id}", headers=account.headers)
    version = detail.json()["version"]
    response = await client.post(
        f"{_API}/strategies/{strategy_id}/activate",
        headers=_headers(
            account, key=f"eval-activate-{uuid.uuid4().hex[:8]}", if_match=str(version)
        ),
    )
    assert response.status_code == 200, response.text


async def _active_strategy(
    client: httpx.AsyncClient,
    account: Any,
    *,
    sample_min: int = 3,
    value: str = "0.20",
) -> dict[str, Any]:
    doc = await _create_strategy(client, account)
    rule = await _add_rule(
        client,
        account,
        doc["strategy_id"],
        sample_min=sample_min,
        value=value,
    )
    await _confirm(client, account, doc["strategy_id"], rule["rule_id"])
    await _activate(client, account, doc["strategy_id"])
    return doc


async def _seed_built_state(engine: AsyncEngine, user_id: uuid.UUID) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into review.asset_build_state "
                "(user_id, data_as_of, last_status, last_mode, definition_version, "
                " holdings_definition_version, holdings_status, holdings_built_through, "
                " sector_as_of, holding_rows_count, exposure_rows_count, snapshot_rows_count) "
                "values (:uid, :asof, 'ok', 'full', '2.9', '1.0|2.9', 'ok', :asof, NULL, 0, 0, 0)"
            ),
            {"uid": user_id, "asof": date(2026, 1, 31)},
        )


async def _seed_holdings(
    engine: AsyncEngine,
    user_id: uuid.UUID,
    rows: list[tuple[date, str, str, int | None]],
) -> None:
    async with engine.begin() as conn:
        for day, code, name, weight in rows:
            await conn.execute(
                text(
                    "insert into review.holding_daily "
                    "(id, user_id, trade_date, security_code, security_name, asset_class, "
                    " quantity_units, cost_units, avg_cost_units, market_value_units, "
                    " unrealized_pnl_units, weight_mv_total_units, industry_status, "
                    " valuation_basis, status, definition_version, rebuilt_at) "
                    "values (:id, :uid, :day, :code, :name, 'stock', 1000000, 1000000, "
                    " 1000000, 100000000, 0, :weight, 'missing', 'market', 'ok', '1.0', :at)"
                ),
                {
                    "id": f"h_{uuid.uuid4().hex[:32]}",
                    "uid": user_id,
                    "day": day,
                    "code": code,
                    "name": name,
                    "weight": weight,
                    "at": _NOW,
                },
            )


async def _run_eval_job(settings: Settings, user: Any, run: dict[str, Any]) -> dict[str, Any]:
    db = Database(settings, role="app")
    queue = JobQueue(db, FrozenClock(_NOW))
    clock = FrozenClock(_NOW)
    job_id = run.get("job_id") or run["links"]["self"].rsplit("/", 1)[-1]
    try:
        async with db.session(user_id=user.user_id, begin=True) as session:
            return await run_evaluation_job(
                queue,
                session,
                {
                    "id": job_id,
                    "user_id": str(user.user_id),
                    "params": {"run_id": run["run_id"]},
                },
                clock,
            )
    finally:
        await db.dispose()


async def _create_eval(
    client: httpx.AsyncClient,
    account: Any,
    strategy_id: str,
    *,
    key: str = "eval-create-run",
    force: bool = False,
) -> httpx.Response:
    return await client.post(
        f"{_API}/strategy-evaluations",
        json={"strategy_id": strategy_id, **_PERIOD, "force": force},
        headers=_headers(account, key=key),
    )


async def test_api_152_happy_violation_results_evidence_and_reuse(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    doc = await _active_strategy(client, user)
    await _seed_built_state(owner_engine, user.user_id)
    await _seed_holdings(
        owner_engine,
        user.user_id,
        [
            (date(2026, 1, 5), "600519", "贵州茅台", 15_000_000),
            (date(2026, 1, 6), "600519", "贵州茅台", 25_000_000),
            (date(2026, 1, 7), "600519", "贵州茅台", 30_000_000),
            (date(2026, 1, 8), "600519", "贵州茅台", None),
        ],
    )

    created = await _create_eval(client, user, doc["strategy_id"])
    assert created.status_code == 202, created.text
    assert created.headers["Location"].startswith("/api/v1/jobs/")
    run = created.json()
    assert run["status"] == "queued" and run["reused"] is False

    outcome = await _run_eval_job(settings, user, run)
    assert outcome["status"] == "succeeded", outcome

    detail = await client.get(f"{_API}/strategy-evaluations/{run['run_id']}", headers=user.headers)
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["status"] == "succeeded"
    assert body["summary"]["rules_total"] == 1
    assert body["summary"]["violation"] == 1
    assert body["summary"]["M"] == 1 and body["summary"]["N"] == 0
    assert body["summary"]["overall_available"] is False

    results = await client.get(
        f"{_API}/strategy-evaluations/{run['run_id']}/results", headers=user.headers
    )
    assert results.status_code == 200, results.text
    items = results.json()["items"]
    assert len(items) == 1
    assert items[0]["verdict"] == "violation"
    assert items[0]["measured"] == {"value": "30000000", "scale": 8}
    assert items[0]["sample_n"] == 3 and items[0]["applicable_n"] == 4
    assert items[0]["missing"] == [{"code": "HOLDING_VALUATION_BLOCKED", "count": 1}]

    evidence = await client.get(
        f"{_API}/strategy-evaluations/{run['run_id']}/evidence",
        params={"result_id": items[0]["result_id"]},
        headers=user.headers,
    )
    assert evidence.status_code == 200, evidence.text
    evidence_items = evidence.json()["items"]
    assert [row["rank"] for row in evidence_items] == [1, 2, 3, 4]
    assert evidence_items[0]["evidence_date"] == "2026-01-08"

    replay = await _create_eval(client, user, doc["strategy_id"])
    assert replay.status_code == 202
    assert replay.headers.get("Idempotency-Replayed") == "true"

    reused = await _create_eval(client, user, doc["strategy_id"], key="eval-reuse")
    assert reused.status_code == 200, reused.text
    assert reused.json()["reused"] is True
    assert reused.json()["run_id"] == run["run_id"]

    forced = await _create_eval(client, user, doc["strategy_id"], key="eval-force", force=True)
    assert forced.status_code == 202, forced.text
    assert forced.json()["run_id"] != run["run_id"]
    cancelled = await client.post(
        f"{_API}/strategy-evaluations/{forced.json()['run_id']}/cancel",
        headers=_headers(user, key="eval-force-cancel"),
    )
    assert cancelled.status_code == 202


async def test_api_152_not_ready_and_validation(client: httpx.AsyncClient, user: Any) -> None:
    doc = await _create_strategy(client, user)
    not_ready = await _create_eval(client, user, doc["strategy_id"], key="eval-not-active")
    assert not_ready.status_code == 409
    assert not_ready.json()["code"] == "STRATEGY_EVAL_NOT_READY"

    bad_period = await client.post(
        f"{_API}/strategy-evaluations",
        json={
            "strategy_id": doc["strategy_id"],
            "period_start": "2026-02-01",
            "period_end": "2026-01-01",
        },
        headers=_headers(user, key="eval-bad-period"),
    )
    assert bad_period.status_code == 422
    assert bad_period.json()["code"] == "VALIDATION_ERROR"

    missing_key = await client.post(
        f"{_API}/strategy-evaluations",
        json={"strategy_id": doc["strategy_id"], **_PERIOD},
        headers=user.headers,
    )
    assert missing_key.status_code == 422

    missing_doc = await _create_eval(client, user, str(uuid.uuid4()), key="eval-missing-doc")
    assert missing_doc.status_code == 404


async def test_api_155_cancel_is_idempotent(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    doc = await _active_strategy(client, user)
    await _seed_built_state(owner_engine, user.user_id)
    created = await _create_eval(client, user, doc["strategy_id"], key="eval-cancel-create")
    assert created.status_code == 202, created.text
    run_id = created.json()["run_id"]

    first = await client.post(
        f"{_API}/strategy-evaluations/{run_id}/cancel",
        headers=_headers(user, key="eval-cancel-1"),
    )
    assert first.status_code == 202, first.text
    assert first.json()["status"] == "cancelled"

    replay = await client.post(
        f"{_API}/strategy-evaluations/{run_id}/cancel",
        headers=_headers(user, key="eval-cancel-2"),
    )
    assert replay.status_code == 200
    assert replay.json()["status"] == "cancelled"

    detail = await client.get(f"{_API}/strategy-evaluations/{run_id}", headers=user.headers)
    assert detail.json()["status"] == "cancelled"


async def test_api_156_blocked_only_lowers_coverage(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    doc = await _active_strategy(client, user, sample_min=10)
    await _seed_built_state(owner_engine, user.user_id)
    rows: list[tuple[date, str, str, int | None]] = [
        (date(2026, 1, 5 + index), "600519", "贵州茅台", None) for index in range(10)
    ]
    rows.extend(
        [
            (date(2026, 1, 20), "600519", "贵州茅台", 10_000_000),
            (date(2026, 1, 21), "600519", "贵州茅台", 10_000_000),
        ]
    )
    await _seed_holdings(owner_engine, user.user_id, rows)

    created = await _create_eval(client, user, doc["strategy_id"], key="eval-blocked-create")
    assert created.status_code == 202, created.text
    run = created.json()
    assert (await _run_eval_job(settings, user, run))["status"] == "succeeded"

    results = await client.get(
        f"{_API}/strategy-evaluations/{run['run_id']}/results", headers=user.headers
    )
    item = results.json()["items"][0]
    assert item["verdict"] == "insufficient"
    assert item["sample_n"] == 2 and item["applicable_n"] == 12
    assert item["measured"] is None

    summary = (
        await client.get(f"{_API}/strategy-evaluations/{run['run_id']}", headers=user.headers)
    ).json()["summary"]
    assert summary["data_coverage"] == 16
    assert summary["insufficient"] == 1


async def test_api_162_manual_rule_partial_unique_index(
    client: httpx.AsyncClient,
    user: Any,
    owner_engine: AsyncEngine,
) -> None:
    doc = await _create_strategy(client, user)
    rule = await _add_rule(client, user, doc["strategy_id"])
    version_id = doc["current_version"]["version_id"]

    with pytest.raises(IntegrityError):
        async with owner_engine.begin() as conn:
            await conn.execute(
                text(
                    "insert into review.strategy_rule "
                    "(id, user_id, strategy_id, source_version_id, clause_key, rule_key, "
                    " rule_version, rule_type, threshold_units, threshold_scale, unit, "
                    " sample_min, status, manual_edited, rule_params) "
                    "values (:id, :uid, :sid, :vid, 'manual-dup', 'manual-dup', 2, "
                    " 'max_single_position_weight', 20, 2, 'ratio', 3, 'draft', true, "
                    " '{}'::jsonb)"
                ),
                {
                    "id": uuid.uuid4(),
                    "uid": user.user_id,
                    "sid": uuid.UUID(doc["strategy_id"]),
                    "vid": uuid.UUID(version_id),
                },
            )
    assert rule["rule_type"] == "max_single_position_weight"
