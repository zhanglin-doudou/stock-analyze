"""认知策略 P1 评估验收（API-152~157；T-CS-16c）。

覆盖：创建（202 + Location、同 inputs_hash 复用 200、force 202、幂等重放）、
未激活/未构建 409、期间校验 422、取消（202 → 200 重放）、详情/结果/证据查询、
blocked 只降覆盖率、以及 API-162 手工规则并发的 DB 部分唯一索引。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from stock_contracts.clock import FrozenClock
from stock_ledger.models import Trade
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.jobs import JobQueue
from stock_review.application.strategy_eval import run_evaluation_job
from stock_review.models import TradeContext, TradePositionSnapshot

pytestmark = pytest.mark.api


@pytest.fixture(autouse=True)
async def _purge_seeded_market_bars(owner_engine: AsyncEngine) -> AsyncIterator[None]:
    """清理本模块写入的 `market.daily_bar` 缓存行。

    `market.daily_bar` 是无 RLS 的跨用例公共缓存，不在 `_clean_db` 的 TRUNCATE
    范围内；本模块为策略评测显式种入 600519/000001 的日线，若不清除会污染后续
    集成用例（如 test_assets_incremental 的行情缺失/陈旧判定），导致 verify-p2
    二次运行不幂等。
    """
    yield
    async with owner_engine.begin() as conn:
        await conn.execute(
            text("delete from market.daily_bar where symbol in ('600519', '000001')")
        )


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


async def _confirm(
    client: httpx.AsyncClient,
    account: Any,
    strategy_id: str,
    rule_id: str,
    *,
    if_match: str = '"1"',
) -> None:
    response = await client.post(
        f"{_API}/strategies/{strategy_id}/rules/{rule_id}/confirm",
        headers=_headers(account, key=f"eval-confirm-{uuid.uuid4().hex[:8]}", if_match=if_match),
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


# ── DB 级补充：在途 409 / 取消不落结果 / AC-08 端到端 / API-162 并发 ──
async def _seed_trade(
    engine: AsyncEngine,
    *,
    user_id: uuid.UUID,
    trade_date: date,
    symbol: str,
    name: str,
    side: str = "sell",
    category: str = "sell",
    summary: str = "证券卖出",
) -> str:
    trade_id = f"trd_{uuid.uuid4().hex[:12]}"
    async with AsyncSession(engine) as session:
        session.add(
            Trade(
                id=trade_id,
                user_id=user_id,
                batch_id=None,
                trade_date=trade_date,
                security_code=symbol,
                security_name=name,
                side=side,
                quantity_units=1_000_000,
                price_units=10_000_000,
                amount_units=100_000_000,
                commission_units=0,
                stamp_tax_units=0,
                other_fee_units=0,
                cash_balance_units=None,
                cash_balance_available=False,
                category=category,
                occurrence_idx=0,
                source="import",
                version=1,
                summary=summary,
                dedupe_key=f"{symbol}:{uuid.uuid4().hex[:10]}",
            )
        )
        await session.commit()
    return trade_id


async def _seed_sell_context(
    engine: AsyncEngine,
    *,
    user_id: uuid.UUID,
    trade_id: str,
    dedupe_key: str,
    trade_date: date,
    symbol: str,
    name: str,
    holding_trading_days: int,
    streak_start_date: date,
    entry_net_units: int,
) -> None:
    async with AsyncSession(engine) as session:
        session.add(
            TradeContext(
                id=f"ctx_{uuid.uuid4().hex[:32]}",
                user_id=user_id,
                trade_dedupe_key=dedupe_key,
                trade_id=trade_id,
                trade_version=1,
                side="sell",
                trade_date=trade_date,
                security_code=symbol,
                security_name=name,
                definition_version="1.0",
                asset_definition_version="2.9",
                scenario_code="default",
                scenario_source="default",
                scenario_hash="0" * 64,
                stop_pct_bps=-800,
                target_pct_bps=2000,
                horizon_bars=60,
                industry_status_before="missing",
                industry_status_after="missing",
                holding_trading_days=holding_trading_days,
                status="ok",
                bars_fingerprint="0" * 64,
                holding_definition_version="1.0|2.9",
                holdings_built_through=date(2026, 1, 31),
                computed_at=_NOW,
            )
        )
        session.add(
            TradePositionSnapshot(
                id=f"tps_{uuid.uuid4().hex[:32]}",
                user_id=user_id,
                trade_dedupe_key=dedupe_key,
                trade_id=trade_id,
                trade_version=1,
                trade_date=trade_date,
                side="sell",
                security_code=symbol,
                quantity_before_units=1_000_000,
                quantity_after_units=0,
                cost_before_units=10_000_000,
                cost_after_units=0,
                industry_status_before="missing",
                industry_status_after="missing",
                streak_start_date=streak_start_date,
                streak_first_buy_net_units=entry_net_units,
                status="ok",
                holding_definition_version="1.0|2.9",
                asset_definition_version="2.9",
                holdings_built_through=date(2026, 1, 31),
                rebuilt_at=_NOW,
            )
        )
        await session.commit()


async def _seed_bars(engine: AsyncEngine, symbol: str, bars: list[tuple[date, int]]) -> None:
    """`market.daily_bar` 是跨用例共享的公共缓存（无 RLS），用 upsert 避免键冲突。"""
    async with engine.begin() as conn:
        for day, close in bars:
            await conn.execute(
                text(
                    "insert into market.daily_bar "
                    "(symbol, adjust, trade_date, close_units, return_units, source, pulled_at) "
                    "values (:symbol, '', :day, :close, 0, 'replay', :at) "
                    "on conflict (symbol, adjust, trade_date) do update "
                    "set close_units = excluded.close_units, pulled_at = excluded.pulled_at"
                ),
                {"symbol": symbol, "day": day, "close": close, "at": _NOW},
            )


async def _active_stop_rule_strategy(
    client: httpx.AsyncClient,
    account: Any,
    *,
    stop_pct: str = "-8",
    target_pct: str = "20",
    threshold: str = "1",
    sample_min: int = 1,
) -> dict[str, Any]:
    doc = await _create_strategy(client, account)
    rule = await _add_rule(
        client,
        account,
        doc["strategy_id"],
        rule_type="stop_loss_execution",
        value=threshold,
        scale=0,
        sample_min=sample_min,
        rule_params={
            "stop_pct": stop_pct,
            "target_pct": target_pct,
            "horizon_bars": 60,
        },
    )
    await _confirm(client, account, doc["strategy_id"], rule["rule_id"])
    await _activate(client, account, doc["strategy_id"])
    doc["rule_id"] = rule["rule_id"]
    return doc


async def _patch_rule_params(
    client: httpx.AsyncClient,
    account: Any,
    strategy_id: str,
    rule_id: str,
    *,
    rule_version: int,
    params: dict[str, Any],
) -> dict[str, Any]:
    response = await client.patch(
        f"{_API}/strategies/{strategy_id}/rules/{rule_id}",
        json={"rule_params": params},
        headers=_headers(account, if_match=f'"{rule_version}"'),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    # PATCH 生成新的 draft 规则行（新 rule_id、rule_version+1），旧行变 superseded
    await _confirm(
        client, account, strategy_id, body["rule_id"], if_match=f'"{body["rule_version"]}"'
    )
    return body


async def _run_and_fetch(
    client: httpx.AsyncClient,
    account: Any,
    settings: Settings,
    strategy_id: str,
    *,
    key: str,
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    created = await _create_eval(client, account, strategy_id, key=key)
    assert created.status_code == 202, created.text
    run = created.json()
    outcome = await _run_eval_job(settings, account, run)
    assert outcome["status"] == "succeeded", outcome
    detail = (
        await client.get(f"{_API}/strategy-evaluations/{run['run_id']}", headers=account.headers)
    ).json()
    results = (
        await client.get(
            f"{_API}/strategy-evaluations/{run['run_id']}/results", headers=account.headers
        )
    ).json()["items"]
    return run, detail, results


async def test_api_152_in_flight_conflict(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    doc = await _active_strategy(client, user)
    await _seed_built_state(owner_engine, user.user_id)
    first = await _create_eval(client, user, doc["strategy_id"], key="eval-inflight-1")
    assert first.status_code == 202, first.text

    second = await _create_eval(client, user, doc["strategy_id"], key="eval-inflight-2")
    assert second.status_code == 409, second.text
    assert second.json()["code"] == "STRATEGY_EVAL_IN_PROGRESS"


async def test_api_155_cancel_before_worker_commit_writes_no_result(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    doc = await _active_strategy(client, user)
    await _seed_built_state(owner_engine, user.user_id)
    created = await _create_eval(client, user, doc["strategy_id"], key="eval-cancel-early")
    assert created.status_code == 202, created.text
    run = created.json()
    job_id = run["links"]["self"].rsplit("/", 1)[-1]

    async with owner_engine.begin() as conn:
        await conn.execute(
            text("update platform.job set status = 'running' where id = :jid"), {"jid": job_id}
        )

    before = await client.get(f"{_API}/strategy-evaluations/{run['run_id']}", headers=user.headers)
    assert before.json()["cancel_requested"] is False

    cancelled = await client.post(
        f"{_API}/strategy-evaluations/{run['run_id']}/cancel",
        headers=_headers(user, key="eval-cancel-early-1"),
    )
    assert cancelled.status_code == 202, cancelled.text
    assert cancelled.json()["status"] == "queued"
    assert cancelled.json()["cancel_requested"] is True

    outcome = await _run_eval_job(settings, user, run)
    assert outcome["status"] == "cancelled"

    results = await client.get(
        f"{_API}/strategy-evaluations/{run['run_id']}/results", headers=user.headers
    )
    assert results.status_code == 200
    assert results.json()["items"] == []

    detail = await client.get(f"{_API}/strategy-evaluations/{run['run_id']}", headers=user.headers)
    assert detail.json()["status"] == "cancelled"
    assert detail.json()["cancel_requested"] is True


async def test_ac08_rule_params_change_verdict_and_evidence(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    """AC-08：改 R08 `rule_params` → 止损延迟/判定/证据随口径变化（真实 DB 链路）。"""
    doc = await _active_stop_rule_strategy(client, user)
    await _seed_built_state(owner_engine, user.user_id)
    trade_id = await _seed_trade(
        owner_engine,
        user_id=user.user_id,
        trade_date=date(2026, 1, 20),
        symbol="600519",
        name="贵州茅台",
    )
    await _seed_sell_context(
        owner_engine,
        user_id=user.user_id,
        trade_id=trade_id,
        dedupe_key=f"600519:{trade_id}",
        trade_date=date(2026, 1, 20),
        symbol="600519",
        name="贵州茅台",
        holding_trading_days=3,
        streak_start_date=date(2026, 1, 4),
        entry_net_units=10_000,
    )
    await _seed_bars(
        owner_engine,
        "600519",
        [
            (date(2026, 1, 5), 9_600),
            (date(2026, 1, 6), 9_000),
            (date(2026, 1, 7), 8_800),
        ],
    )
    run1, detail1, results1 = await _run_and_fetch(
        client, user, settings, doc["strategy_id"], key="ac08-run-1"
    )
    assert results1[0]["verdict"] == "pass", results1[0]
    assert results1[0]["evidence_summary"]["sample_n"] == 1
    evidence1 = (
        await client.get(
            f"{_API}/strategy-evaluations/{run1['run_id']}/evidence",
            params={"result_id": results1[0]["result_id"]},
            headers=user.headers,
        )
    ).json()["items"]
    assert evidence1[0]["status"] == "ok"
    assert evidence1[0]["value"] == {"value": "1", "scale": 0}
    assert detail1["summary"]["data_coverage"] == 100
    # 覆盖率是整数百分比（0~100），不允许 float
    for key in ("data_coverage", "rule_coverage"):
        value = detail1["summary"][key]
        assert isinstance(value, int) and not isinstance(value, bool), (key, value)
        assert 0 <= value <= 100

    # stop_pct -8 → -3：止损价抬到 9700，1/5 即触达 → 延迟 2 天 > 阈值 1 → violation
    patched2 = await _patch_rule_params(
        client,
        user,
        doc["strategy_id"],
        doc["rule_id"],
        rule_version=1,
        params={"stop_pct": "-3", "target_pct": "20", "horizon_bars": 60},
    )
    doc["rule_id"] = patched2["rule_id"]
    run2, _, results2 = await _run_and_fetch(
        client, user, settings, doc["strategy_id"], key="ac08-run-2"
    )
    assert results2[0]["verdict"] == "violation", results2[0]
    assert results2[0]["measured"] == {"value": "2", "scale": 0}
    evidence2 = (
        await client.get(
            f"{_API}/strategy-evaluations/{run2['run_id']}/evidence",
            params={"result_id": results2[0]["result_id"]},
            headers=user.headers,
        )
    ).json()["items"]
    assert evidence2[0]["value"] == {"value": "2", "scale": 0}

    # stop -8 / target +1：目标价 10100 先于止损（9200）触达 → 样本不适用
    await _seed_bars(
        owner_engine,
        "600519",
        [
            (date(2026, 1, 5), 9_600),
            (date(2026, 1, 6), 10_200),
            (date(2026, 1, 7), 10_300),
        ],
    )
    patched3 = await _patch_rule_params(
        client,
        user,
        doc["strategy_id"],
        doc["rule_id"],
        rule_version=2,
        params={"stop_pct": "-8", "target_pct": "1", "horizon_bars": 60},
    )
    doc["rule_id"] = patched3["rule_id"]
    _, _, results3 = await _run_and_fetch(
        client, user, settings, doc["strategy_id"], key="ac08-run-3"
    )
    assert results3[0]["verdict"] == "not_applicable", results3[0]
    assert results3[0]["evidence_summary"]["applicable_n"] == 0


async def test_ac08_corporate_action_and_price_jump_fail_closed(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    doc = await _active_stop_rule_strategy(client, user)
    await _seed_built_state(owner_engine, user.user_id)
    trade_a = await _seed_trade(
        owner_engine,
        user_id=user.user_id,
        trade_date=date(2026, 1, 20),
        symbol="600519",
        name="贵州茅台",
    )
    await _seed_sell_context(
        owner_engine,
        user_id=user.user_id,
        trade_id=trade_a,
        dedupe_key=f"600519:{trade_a}",
        trade_date=date(2026, 1, 20),
        symbol="600519",
        name="贵州茅台",
        holding_trading_days=3,
        streak_start_date=date(2026, 1, 4),
        entry_net_units=10_000,
    )
    await _seed_bars(
        owner_engine,
        "600519",
        [
            (date(2026, 1, 5), 10_000),
            (date(2026, 1, 6), 9_900),
            (date(2026, 1, 7), 9_800),
        ],
    )
    await _seed_trade(
        owner_engine,
        user_id=user.user_id,
        trade_date=date(2026, 1, 8),
        symbol="600519",
        name="贵州茅台",
        side="buy",
        category="dividend",
        summary="现金分红",
    )
    trade_b = await _seed_trade(
        owner_engine,
        user_id=user.user_id,
        trade_date=date(2026, 1, 21),
        symbol="000001",
        name="平安银行",
    )
    await _seed_sell_context(
        owner_engine,
        user_id=user.user_id,
        trade_id=trade_b,
        dedupe_key=f"000001:{trade_b}",
        trade_date=date(2026, 1, 21),
        symbol="000001",
        name="平安银行",
        holding_trading_days=3,
        streak_start_date=date(2026, 1, 4),
        entry_net_units=10_000,
    )
    await _seed_bars(
        owner_engine,
        "000001",
        [
            (date(2026, 1, 5), 10_000),
            (date(2026, 1, 6), 13_500),
            (date(2026, 1, 7), 13_800),
        ],
    )

    run, detail, results = await _run_and_fetch(
        client, user, settings, doc["strategy_id"], key="ac08-blocked"
    )
    item = results[0]
    assert item["verdict"] == "insufficient", item
    assert item["sample_n"] == 0 and item["applicable_n"] == 2
    assert item["measured"] is None
    codes = {row["code"]: row["count"] for row in item["missing"]}
    assert codes == {"CORPORATE_ACTION": 1, "PRICE_JUMP_REVIEW": 1}
    assert detail["summary"]["data_coverage"] == 0

    evidence = (
        await client.get(
            f"{_API}/strategy-evaluations/{run['run_id']}/evidence",
            params={"result_id": item["result_id"]},
            headers=user.headers,
        )
    ).json()["items"]
    assert len(evidence) == 2
    assert {row["status"] for row in evidence} == {"blocked"}
    assert all(row["value"] is None for row in evidence)


async def test_api_162_concurrent_manual_rule_one_created_one_conflict(
    client: httpx.AsyncClient, user: Any
) -> None:
    doc = await _create_strategy(client, user)

    async def create(key: str) -> httpx.Response:
        return await client.post(
            f"{_API}/strategies/{doc['strategy_id']}/rules",
            json={
                "rule_type": "max_single_position_weight",
                "threshold": {"value": "0.20", "scale": 2},
                "sample_min": 3,
            },
            headers=_headers(user, key=key),
        )

    responses = await asyncio.gather(create("concurrent-rule-a"), create("concurrent-rule-b"))
    statuses = sorted(response.status_code for response in responses)
    assert statuses == [201, 409], [response.text for response in responses]
    conflict = next(response for response in responses if response.status_code == 409)
    assert conflict.json()["code"] == "STRATEGY_RULE_CONFLICT"


async def test_eval_bad_rule_threshold_fails_run_instead_of_stuck_queued(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    """R08 阈值被写成小数天 → 评估按校验错误收口，run 不得停在 queued（前端轮询死循环）。"""
    doc = await _active_stop_rule_strategy(client, user)
    await _seed_built_state(owner_engine, user.user_id)
    await _seed_holdings(
        owner_engine, user.user_id, [(date(2026, 1, 8), "600519", "贵州茅台", 100_000_000)]
    )
    async with owner_engine.begin() as conn:
        await conn.execute(
            text(
                "update review.strategy_rule set threshold_units=8, threshold_scale=2 "
                "where id=:rid and user_id=:uid"
            ),
            {"rid": uuid.UUID(doc["rule_id"]), "uid": user.user_id},
        )

    created = await _create_eval(client, user, doc["strategy_id"], key="bad-threshold-eval")
    assert created.status_code == 202, created.text
    run = created.json()
    outcome = await _run_eval_job(settings, user, run)
    assert outcome["status"] == "failed", outcome

    detail = (
        await client.get(f"{_API}/strategy-evaluations/{run['run_id']}", headers=user.headers)
    ).json()
    assert detail["status"] == "failed"
    assert detail["error_code"] == "VALIDATION_ERROR"
    # 失败原因要点名到具体规则，用户才知道去改哪条。
    assert "stop_loss_execution" in (detail["error_detail"] or "")
    assert doc["rule_id"] in (detail["error_detail"] or "")
    assert "精度" in (detail["error_detail"] or "")
