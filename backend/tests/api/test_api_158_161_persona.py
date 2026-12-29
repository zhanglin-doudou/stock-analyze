"""认知策略 P1 画像与对比验收（API-158~161；T-CS-17a/17b）。

覆盖：空态/画像构建（无覆盖评估 insufficient、有评估 partial）、中性标签、
百分位不返回、历史列表、重建幂等/冲突、三种对比模式与 hhi_equity 结论口径。
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from stock_contracts.clock import FrozenClock
from stock_contracts.strategy_persona import PERSONA_DIMENSIONS
from stock_ledger.models import Trade
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.jobs import JobQueue
from stock_review.application.assets import ASSET_DEFINITION_VERSION
from stock_review.application.persona import run_persona_job
from stock_review.application.strategy_eval import run_evaluation_job
from stock_review.models import TradeContext, TradeFlag

pytestmark = pytest.mark.api

_API = "/api/v1"
_NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
_PERIOD = {"period_start": "2026-01-01", "period_end": "2026-01-31"}


def _headers(account: Any, *, key: str | None = None) -> dict[str, str]:
    headers = dict(account.headers)
    if key is not None:
        headers["Idempotency-Key"] = key.ljust(16, "0")
    return headers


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


async def _seed_holdings(engine: AsyncEngine, user_id: uuid.UUID) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into review.holding_daily "
                "(id, user_id, trade_date, security_code, security_name, asset_class, "
                " quantity_units, cost_units, avg_cost_units, market_value_units, "
                " unrealized_pnl_units, weight_mv_total_units, industry_status, "
                " valuation_basis, status, definition_version, rebuilt_at) "
                "values (:id, :uid, :day, '600519', '贵州茅台', 'stock', 1000000, 1000000, "
                " 1000000, 100000000, 0, 30000000, 'missing', 'market', 'ok', '1.0', :at)"
            ),
            {
                "id": f"h_{uuid.uuid4().hex[:32]}",
                "uid": user_id,
                "day": date(2026, 1, 8),
                "at": _NOW,
            },
        )


async def _seed_exposure(
    engine: AsyncEngine,
    user_id: uuid.UUID,
    *,
    day: date,
    hhi_equity: int,
    hhi_total: int,
    top1_equity: int = 20_000_000,
) -> None:
    asset_id = f"ast_{uuid.uuid4().hex[:32]}"
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into review.asset_daily "
                "(id, user_id, trade_date, cash_units, market_value_units, total_assets_units, "
                " holding_cost_units, unrealized_pnl_units, holding_count, cashflow_units, "
                " status, status_reason, definition_version, rebuilt_at) "
                "values (:id, :uid, :day, 5000000, 5000000, 10000000, 5000000, 0, 1, 0, "
                " 'ok', NULL, :ver, :at)"
            ),
            {
                "id": asset_id,
                "uid": user_id,
                "day": day,
                "ver": ASSET_DEFINITION_VERSION,
                "at": _NOW,
            },
        )
        await conn.execute(
            text(
                "insert into review.portfolio_exposure_daily "
                "(id, user_id, trade_date, asset_daily_id, cash_units, "
                " holding_market_value_units, total_assets_units, holding_cost_units, "
                " unrealized_pnl_units, equity_market_value_units, mapped_market_value_units, "
                " top1_mv_equity_units, top3_mv_equity_units, hhi_total_units, hhi_equity_units, "
                " industry_top1_units, position_ratio_units, cash_ratio_units, status, missing, "
                " definition_version, rebuilt_at) "
                "values (:id, :uid, :day, :aid, 5000000, 5000000, 10000000, 5000000, 0, "
                " 5000000, 5000000, :top1, 40000000, :hhi_total, :hhi_equity, 30000000, "
                " 50000000, 50000000, 'ok', '[]'::jsonb, :ver, :at)"
            ),
            {
                "id": f"exp_{uuid.uuid4().hex[:32]}",
                "uid": user_id,
                "day": day,
                "aid": asset_id,
                "top1": top1_equity,
                "hhi_total": hhi_total,
                "hhi_equity": hhi_equity,
                "ver": ASSET_DEFINITION_VERSION,
                "at": _NOW,
            },
        )


async def _create_strategy(
    client: httpx.AsyncClient,
    account: Any,
    *,
    title: str = "画像验收策略",
    template_code: str = "balanced_v1",
    key: str = "persona-create-doc",
) -> dict[str, Any]:
    response = await client.post(
        f"{_API}/strategies",
        json={"title": title, "template_code": template_code},
        headers=_headers(account, key=key),
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _add_and_confirm_rule(
    client: httpx.AsyncClient, account: Any, strategy_id: str
) -> dict[str, Any]:
    created = await client.post(
        f"{_API}/strategies/{strategy_id}/rules",
        json={
            "rule_type": "max_single_position_weight",
            "threshold": {"value": "0.20", "scale": 2},
            "sample_min": 3,
        },
        headers=_headers(account, key=f"persona-rule-{uuid.uuid4().hex[:8]}"),
    )
    assert created.status_code == 201, created.text
    rule = created.json()
    confirmed = await client.post(
        f"{_API}/strategies/{strategy_id}/rules/{rule['rule_id']}/confirm",
        headers={
            **_headers(account, key=f"persona-confirm-{uuid.uuid4().hex[:8]}"),
            "If-Match": '"1"',
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    return rule


async def _activate(client: httpx.AsyncClient, account: Any, strategy_id: str) -> None:
    detail = await client.get(f"{_API}/strategies/{strategy_id}", headers=account.headers)
    version = detail.json()["version"]
    response = await client.post(
        f"{_API}/strategies/{strategy_id}/activate",
        headers={
            **_headers(account, key=f"persona-activate-{uuid.uuid4().hex[:8]}"),
            "If-Match": str(version),
        },
    )
    assert response.status_code == 200, response.text


async def _active_strategy(client: httpx.AsyncClient, account: Any) -> dict[str, Any]:
    doc = await _create_strategy(client, account)
    doc["rule"] = await _add_and_confirm_rule(client, account, doc["strategy_id"])
    await _activate(client, account, doc["strategy_id"])
    return doc


async def _archive(client: httpx.AsyncClient, account: Any, strategy_id: str) -> None:
    detail = await client.get(f"{_API}/strategies/{strategy_id}", headers=account.headers)
    version = detail.json()["version"]
    response = await client.post(
        f"{_API}/strategies/{strategy_id}/archive",
        headers={
            **_headers(account, key=f"persona-archive-{uuid.uuid4().hex[:8]}"),
            "If-Match": str(version),
        },
    )
    assert response.status_code == 200, response.text


async def _run_job(
    settings: Settings,
    user: Any,
    job_id: str,
    params: dict[str, Any],
    *,
    now: datetime = _NOW,
) -> Any:
    db = Database(settings, role="app")
    queue = JobQueue(db, FrozenClock(now))
    try:
        async with db.session(user_id=user.user_id, begin=True) as session:
            job = {"id": job_id, "user_id": str(user.user_id), "params": params}
            if params.get("run_id"):
                return await run_evaluation_job(queue, session, job, FrozenClock(now))
            return await run_persona_job(queue, session, job, FrozenClock(now))
    finally:
        await db.dispose()


async def _create_and_run_eval(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    strategy_id: str,
    *,
    period: dict[str, Any] | None = None,
) -> dict[str, Any]:
    created = await client.post(
        f"{_API}/strategy-evaluations",
        json={"strategy_id": strategy_id, **(period or _PERIOD), "force": False},
        headers=_headers(user, key=f"persona-eval-{uuid.uuid4().hex[:8]}"),
    )
    assert created.status_code == 202, created.text
    run = created.json()
    outcome = await _run_job(
        settings, user, run["links"]["self"].rsplit("/", 1)[-1], {"run_id": run["run_id"]}
    )
    assert outcome["status"] == "succeeded", outcome
    return run


async def test_api_158_empty_state_and_insufficient(
    client: httpx.AsyncClient, user: Any, settings: Settings
) -> None:
    empty = await client.get(f"{_API}/persona", headers=user.headers)
    assert empty.status_code == 200, empty.text
    assert empty.json()["snapshot"] is None
    # 未指定期间：只说明「还没生成快照」，不冒充「没评估」。
    assert [item["code"] for item in empty.json()["missing"]] == ["PERSONA_SNAPSHOT_NOT_BUILT"]

    rebuilt = await client.post(
        f"{_API}/persona/rebuild",
        json=_PERIOD,
        headers=_headers(user, key="persona-rebuild-insufficient"),
    )
    assert rebuilt.status_code == 202, rebuilt.text
    assert rebuilt.headers["Location"].startswith("/api/v1/jobs/")
    body = rebuilt.json()
    outcome = await _run_job(
        settings,
        user,
        body["job_id"],
        {"period_start": _PERIOD["period_start"], "period_end": _PERIOD["period_end"]},
    )
    assert outcome["status"] == "succeeded", outcome

    snapshot = await client.get(
        f"{_API}/persona",
        params=_PERIOD,
        headers=user.headers,
    )
    assert snapshot.status_code == 200, snapshot.text
    payload = snapshot.json()["snapshot"]
    assert payload["status"] == "insufficient"
    assert payload["missing"] == [{"code": "PERSONA_NO_EVAL_RUN", "dimension": None}]
    assert "percentile" not in snapshot.text
    assert "_scalars" not in snapshot.text

    bad = await client.get(
        f"{_API}/persona",
        params={"period_start": "2026-02-01"},
        headers=user.headers,
    )
    assert bad.status_code == 422


async def test_api_158_empty_state_diagnoses_data_sources(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    """空态要能指出缺哪一环：无 exposure → 先重建资产；有 exposure 无评估 → 重建+评估。"""
    no_data = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    assert no_data.status_code == 200, no_data.text
    assert [item["code"] for item in no_data.json()["missing"]] == [
        "PERSONA_NO_EXPOSURE_DATA",
        "PERSONA_NO_LEDGER_DATA",
    ]

    for day in range(1, 6):
        await _seed_exposure(
            owner_engine,
            user.user_id,
            day=date(2026, 1, day),
            hhi_equity=15_000_000,
            hhi_total=35_000_000,
        )
    gaps = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    assert gaps.status_code == 200, gaps.text
    assert [item["code"] for item in gaps.json()["missing"]] == [
        "PERSONA_SNAPSHOT_NOT_BUILT",
        "PERSONA_NO_EVAL_RUN",
        "PERSONA_NO_LEDGER_DATA",
    ]


async def test_api_158_ledger_coverage_gaps(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    """账单检查：批次覆盖不到期末 → 覆盖不全；覆盖完整 → 不再报账单缺失。"""

    async def _seed_batch(day_from: str, day_to: str) -> None:
        async with owner_engine.begin() as conn:
            await conn.execute(
                text(
                    "insert into ledger.import_batch (id, user_id, status, mode, broker, "
                    " file_name, file_sha256, file_bytes, parsed_count, inserted_count, "
                    " skipped_count, quarantined_count, columns, assumptions, warnings, ranges) "
                    "values (:id, :uid, 'succeeded', 'append', 'generic', 'demo.xlsx', :sha, 10, "
                    " 1, 1, 0, 0, '{}'::jsonb, '{}'::jsonb, '[]'::jsonb, "
                    " jsonb_build_object('from', (:f)::text, 'to', (:t)::text))"
                ),
                {
                    "id": f"imp_{uuid.uuid4().hex[:32]}",
                    "uid": user.user_id,
                    "sha": uuid.uuid4().hex * 2,
                    "f": day_from,
                    "t": day_to,
                },
            )

    await _seed_batch("2026-01-01", "2026-01-15")
    partial = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    assert "PERSONA_LEDGER_COVERAGE_INCOMPLETE" in [
        item["code"] for item in partial.json()["missing"]
    ]

    await _seed_batch("2026-01-16", "2026-01-31")
    covered = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    assert not {
        "PERSONA_NO_LEDGER_DATA",
        "PERSONA_LEDGER_COVERAGE_INCOMPLETE",
    } & {item["code"] for item in covered.json()["missing"]}


async def _seed_ledger_batch(
    engine: AsyncEngine, user_id: uuid.UUID, *, day_from: str, day_to: str
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into ledger.import_batch (id, user_id, status, mode, broker, "
                " file_name, file_sha256, file_bytes, parsed_count, inserted_count, "
                " skipped_count, quarantined_count, columns, assumptions, warnings, ranges) "
                "values (:id, :uid, 'succeeded', 'append', 'generic', 'demo.xlsx', :sha, 10, "
                " 1, 1, 0, 0, '{}'::jsonb, '{}'::jsonb, '[]'::jsonb, "
                " jsonb_build_object('from', (:f)::text, 'to', (:t)::text))"
            ),
            {
                "id": f"imp_{uuid.uuid4().hex[:32]}",
                "uid": user_id,
                "sha": uuid.uuid4().hex * 2,
                "f": day_from,
                "t": day_to,
            },
        )


async def _seed_trade_context(engine: AsyncEngine, user_id: uuid.UUID) -> None:
    """最小可用上下文行（只用于缺口判定：该期间至少一行）。"""
    async with AsyncSession(engine) as session:
        session.add(
            TradeContext(
                id=f"ctx_{uuid.uuid4().hex[:32]}",
                user_id=user_id,
                trade_dedupe_key=f"600519:{uuid.uuid4().hex[:10]}",
                trade_id=f"trd_{uuid.uuid4().hex[:12]}",
                trade_version=1,
                side="buy",
                trade_date=date(2026, 1, 8),
                security_code="600519",
                security_name="贵州茅台",
                definition_version="1.0",
                asset_definition_version=ASSET_DEFINITION_VERSION,
                scenario_code="default",
                scenario_source="default",
                scenario_hash="0" * 64,
                stop_pct_bps=-800,
                target_pct_bps=2000,
                horizon_bars=60,
                industry_status_before="missing",
                industry_status_after="missing",
                status="ok",
                bars_fingerprint="0" * 64,
                holding_definition_version=f"1.0|{ASSET_DEFINITION_VERSION}",
                holdings_built_through=date(2026, 1, 31),
                computed_at=_NOW,
            )
        )
        await session.commit()


async def test_api_158_trade_context_gap(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    """逐笔上下文缺口：账单+资产齐全时才提示；补一行上下文后不再报。"""
    await _seed_ledger_batch(owner_engine, user.user_id, day_from="2026-01-01", day_to="2026-01-31")
    await _seed_exposure(
        owner_engine,
        user.user_id,
        day=date(2026, 1, 8),
        hhi_equity=15_000_000,
        hhi_total=35_000_000,
    )

    gaps = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    assert gaps.status_code == 200, gaps.text
    codes = [item["code"] for item in gaps.json()["missing"]]
    assert "PERSONA_NO_TRADE_CONTEXT" in codes
    assert "PERSONA_NO_LEDGER_DATA" not in codes
    assert "PERSONA_NO_EXPOSURE_DATA" not in codes

    await _seed_trade_context(owner_engine, user.user_id)
    cleared = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    assert "PERSONA_NO_TRADE_CONTEXT" not in [item["code"] for item in cleared.json()["missing"]]


async def _seed_analyzed_trade(engine: AsyncEngine, user_id: uuid.UUID) -> tuple[str, str]:
    """造一条可分析流水（买卖 + 有数量），返回 `(trade_id, dedupe_key)`。"""
    trade_id = f"trd_{uuid.uuid4().hex[:12]}"
    dedupe_key = f"600519:{uuid.uuid4().hex[:10]}"
    async with AsyncSession(engine) as session:
        session.add(
            Trade(
                id=trade_id,
                user_id=user_id,
                batch_id=None,
                trade_date=date(2026, 1, 8),
                security_code="600519",
                security_name="贵州茅台",
                side="buy",
                quantity_units=100_0000,
                price_units=1700_000000,
                amount_units=-170_000_00,
                commission_units=0,
                stamp_tax_units=0,
                other_fee_units=0,
                cash_balance_units=-70_000_00,
                cash_balance_available=True,
                category="buy",
                occurrence_idx=0,
                source="import",
                version=1,
                summary="证券买入",
                dedupe_key=dedupe_key,
            )
        )
        await session.commit()
    return trade_id, dedupe_key


async def _seed_trade_flag(
    engine: AsyncEngine,
    user_id: uuid.UUID,
    *,
    trade_id: str,
    dedupe_key: str,
    flags_hash: str,
    definition_version: str,
) -> None:
    """最小旗标行（读路径只认当前口径 + hash，用于验证缺口消失）。"""
    async with AsyncSession(engine) as session:
        session.add(
            TradeFlag(
                id=f"tfl_{uuid.uuid4().hex[:32]}",
                user_id=user_id,
                trade_dedupe_key=dedupe_key,
                trade_id=trade_id,
                security_code="600519",
                side="buy",
                trade_date=date(2026, 1, 8),
                flag_code="chase",
                status="miss",
                reason=None,
                lookahead=False,
                definition_version=definition_version,
                flags_hash=flags_hash,
                computed_at=_NOW,
            )
        )
        await session.commit()


async def test_api_158_trade_flags_gap(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    """账单旗标缺口：期间有可分析流水但当前口径无旗标行时提示；补一行后消失。"""
    trade_id, dedupe_key = await _seed_analyzed_trade(owner_engine, user.user_id)
    gaps = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    assert gaps.status_code == 200, gaps.text
    codes = [item["code"] for item in gaps.json()["missing"]]
    assert "PERSONA_NO_TRADE_FLAGS" in codes

    status = await client.get(f"{_API}/settings/trade-flags/status", headers=user.headers)
    assert status.status_code == 200, status.text
    await _seed_trade_flag(
        owner_engine,
        user.user_id,
        trade_id=trade_id,
        dedupe_key=dedupe_key,
        flags_hash=status.json()["flags_hash"],
        definition_version=status.json()["definition_version"],
    )
    cleared = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    assert "PERSONA_NO_TRADE_FLAGS" not in [item["code"] for item in cleared.json()["missing"]]


async def test_api_158_partial_with_eval_and_neutral_tags(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    doc = await _active_strategy(client, user)
    await _seed_built_state(owner_engine, user.user_id)
    await _seed_holdings(owner_engine, user.user_id)
    for day in range(1, 21):
        await _seed_exposure(
            owner_engine,
            user.user_id,
            day=date(2026, 1, day),
            hhi_equity=15_000_000,
            hhi_total=35_000_000,
        )
    await _create_and_run_eval(client, user, settings, doc["strategy_id"])

    rebuilt = await client.post(
        f"{_API}/persona/rebuild",
        json=_PERIOD,
        headers=_headers(user, key="persona-rebuild-partial"),
    )
    assert rebuilt.status_code == 202, rebuilt.text
    body = rebuilt.json()
    outcome = await _run_job(
        settings,
        user,
        body["job_id"],
        {"period_start": _PERIOD["period_start"], "period_end": _PERIOD["period_end"]},
    )
    assert outcome["status"] == "succeeded", outcome

    snapshot = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    assert snapshot.status_code == 200, snapshot.text
    payload = snapshot.json()["snapshot"]
    assert payload["status"] == "partial"
    # 10 维口径：key 与契约冻结顺序一致，每维带状态/样本/标签/证据
    dimensions = payload["dimensions"]
    assert len(dimensions) == 10
    assert [item["dimension"] for item in dimensions] == list(PERSONA_DIMENSIONS)
    assert "cash_buffer" not in {item["dimension"] for item in dimensions}
    for dimension in dimensions:
        assert dimension["status"] in {"ok", "insufficient"}
        assert isinstance(dimension["sample"], dict)
        assert dimension["main_tag"] is None or dimension["main_tag"]["code"]
        if dimension["main_tag"] is not None:
            assert 0.0 <= dimension["main_tag"]["negativity"] <= 1.0
    sample = payload["sample"]
    assert isinstance(sample["rule_data_coverage"], int)
    assert not isinstance(sample["rule_data_coverage"], bool)
    assert 0 <= sample["rule_data_coverage"] <= 100
    for field in ("days", "entries", "exits", "rounds", "flags", "rule_measurable"):
        assert isinstance(sample[field], int), (field, sample[field])
    labels = {tag["label"] for tag in payload["tags"]}
    assert "仓位适中" in labels or "持仓均衡" in labels
    forbidden = {"优秀", "差", "韭菜", "赌徒", "纪律差", "能力弱"}
    assert not (labels & forbidden)
    assert "percentile" not in snapshot.text


async def test_persona_ignores_archived_strategy_run(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    """画像只取 active 策略的评估；归档策略的 succeeded run 不得回退命中。"""
    doc_a = await _active_strategy(client, user)
    await _seed_built_state(owner_engine, user.user_id)
    await _seed_holdings(owner_engine, user.user_id)
    for day in range(1, 21):
        await _seed_exposure(
            owner_engine,
            user.user_id,
            day=date(2026, 1, day),
            hhi_equity=15_000_000,
            hhi_total=35_000_000,
        )
    await _create_and_run_eval(client, user, settings, doc_a["strategy_id"])
    await _archive(client, user, doc_a["strategy_id"])

    doc_b = await _create_strategy(client, user, title="画像验收策略B", key="persona-create-doc-b")
    await _add_and_confirm_rule(client, user, doc_b["strategy_id"])
    await _activate(client, user, doc_b["strategy_id"])

    rebuilt = await client.post(
        f"{_API}/persona/rebuild",
        json=_PERIOD,
        headers=_headers(user, key="persona-ignore-archived"),
    )
    assert rebuilt.status_code == 202, rebuilt.text
    body = rebuilt.json()
    outcome = await _run_job(
        settings,
        user,
        body["job_id"],
        {"period_start": _PERIOD["period_start"], "period_end": _PERIOD["period_end"]},
    )
    assert outcome["status"] == "succeeded", outcome

    snapshot = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    payload = snapshot.json()["snapshot"]
    assert {"code": "PERSONA_NO_EVAL_RUN", "dimension": None} in payload["missing"]
    dims = {item["dimension"]: item for item in payload["dimensions"]}
    assert dims["rule_consistency"]["status"] == "insufficient"


async def test_persona_uses_active_run_over_newer_archived_run(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    """归档策略即使有更新的 run 也不得覆盖 active 策略的规则维度。"""
    doc_a = await _active_strategy(client, user)
    await _seed_built_state(owner_engine, user.user_id)
    await _seed_holdings(owner_engine, user.user_id)
    for day in range(1, 21):
        await _seed_exposure(
            owner_engine,
            user.user_id,
            day=date(2026, 1, day),
            hhi_equity=15_000_000,
            hhi_total=35_000_000,
        )
    run_a = await _create_and_run_eval(client, user, settings, doc_a["strategy_id"])
    await _archive(client, user, doc_a["strategy_id"])

    doc_b = await _create_strategy(
        client,
        user,
        title="画像验收策略B",
        key="persona-create-doc-b2",
    )
    await _add_and_confirm_rule(client, user, doc_b["strategy_id"])
    await _activate(client, user, doc_b["strategy_id"])
    run_b = await _create_and_run_eval(client, user, settings, doc_b["strategy_id"])
    # 新策略内容/规则与归档策略相同，也不得跨策略复用旧 run。
    assert run_b["run_id"] != run_a["run_id"]

    async with owner_engine.begin() as conn:
        await conn.execute(
            text(
                "update review.strategy_eval_run "
                "set created_at = now() + interval '1 hour', "
                "summary = cast(:summary as jsonb) where id = :rid"
            ),
            {
                "rid": uuid.UUID(run_a["run_id"]),
                "summary": ('{"M": 3, "N": 0, "rule_coverage": 100, "data_coverage": 100}'),
            },
        )
        await conn.execute(
            text(
                "update review.strategy_eval_run "
                "set summary = cast(:summary as jsonb) where id = :rid"
            ),
            {
                "rid": uuid.UUID(run_b["run_id"]),
                "summary": ('{"M": 3, "N": 3, "rule_coverage": 100, "data_coverage": 100}'),
            },
        )

    rebuilt = await client.post(
        f"{_API}/persona/rebuild",
        json=_PERIOD,
        headers=_headers(user, key="persona-prefer-active"),
    )
    assert rebuilt.status_code == 202, rebuilt.text
    body = rebuilt.json()
    outcome = await _run_job(
        settings,
        user,
        body["job_id"],
        {"period_start": _PERIOD["period_start"], "period_end": _PERIOD["period_end"]},
    )
    assert outcome["status"] == "succeeded", outcome

    snapshot = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    payload = snapshot.json()["snapshot"]
    assert all(item["code"] != "PERSONA_NO_EVAL_RUN" for item in payload["missing"])
    dims = {item["dimension"]: item for item in payload["dimensions"]}
    rule_dim = dims["rule_consistency"]
    assert rule_dim["status"] == "ok"
    assert rule_dim["main_tag"]["code"] == "rule_consistent"
    assert rule_dim["evidence"]["M"] == 3
    assert rule_dim["evidence"]["N"] == 3


async def test_api_158_concentration_uses_hhi_equity_not_total(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    """集中度只用 `hhi_equity`：hhi_total 很高（含现金）也不得判为集中。"""
    doc = await _active_strategy(client, user)
    await _seed_built_state(owner_engine, user.user_id)
    await _seed_holdings(owner_engine, user.user_id)
    for day in range(1, 21):
        await _seed_exposure(
            owner_engine,
            user.user_id,
            day=date(2026, 1, day),
            hhi_equity=5_000_000,
            hhi_total=90_000_000,
            top1_equity=10_000_000,
        )
    await _create_and_run_eval(client, user, settings, doc["strategy_id"])
    rebuilt = await client.post(
        f"{_API}/persona/rebuild",
        json=_PERIOD,
        headers=_headers(user, key="persona-rebuild-concentration"),
    )
    assert rebuilt.status_code == 202, rebuilt.text
    body = rebuilt.json()
    outcome = await _run_job(
        settings,
        user,
        body["job_id"],
        {"period_start": _PERIOD["period_start"], "period_end": _PERIOD["period_end"]},
    )
    assert outcome["status"] == "succeeded", outcome

    snapshot = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    payload = snapshot.json()["snapshot"]
    dimension = next(item for item in payload["dimensions"] if item["dimension"] == "concentration")
    codes = {dimension["main_tag"]["code"]} if dimension["main_tag"] else set()
    codes |= {tag["code"] for tag in dimension["aux_tags"]}
    assert "concentration_low" in codes, dimension
    assert "concentration_high" not in codes
    assert dimension["evidence"]["avg_hhi_equity_units"] == 5_000_000


async def test_persona_covers_trailing_day_when_eval_ends_at_last_data_day(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    """评估只到最近数据日（1/20）时，请求期末 1/31 仍视为覆盖。

    默认期间「年初~当日」在当日数据未同步时必然比最近一次评估多一天，
    回归保护：不得再判成 PERSONA_NO_EVAL_RUN。
    """
    doc = await _active_strategy(client, user)
    await _seed_built_state(owner_engine, user.user_id)
    await _seed_holdings(owner_engine, user.user_id)
    for day in range(1, 21):
        await _seed_exposure(
            owner_engine,
            user.user_id,
            day=date(2026, 1, day),
            hhi_equity=15_000_000,
            hhi_total=35_000_000,
        )
    await _create_and_run_eval(
        client,
        user,
        settings,
        doc["strategy_id"],
        period={"period_start": "2026-01-01", "period_end": "2026-01-20"},
    )

    rebuilt = await client.post(
        f"{_API}/persona/rebuild",
        json=_PERIOD,
        headers=_headers(user, key="persona-trailing-day"),
    )
    assert rebuilt.status_code == 202, rebuilt.text
    body = rebuilt.json()
    outcome = await _run_job(
        settings,
        user,
        body["job_id"],
        {"period_start": _PERIOD["period_start"], "period_end": _PERIOD["period_end"]},
    )
    assert outcome["status"] == "succeeded", outcome

    snapshot = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    payload = snapshot.json()["snapshot"]
    assert payload["status"] != "insufficient"
    assert all(item["code"] != "PERSONA_NO_EVAL_RUN" for item in payload["missing"])
    assert payload["sample"]["days"] == 20


async def test_persona_rebuild_allowed_while_eval_in_flight(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    """解耦回归：评估在途也可重建；仅规则维度缺失，评估完成后重建补齐。"""
    doc = await _active_strategy(client, user)
    await _seed_built_state(owner_engine, user.user_id)
    await _seed_holdings(owner_engine, user.user_id)
    for day in range(1, 21):
        await _seed_exposure(
            owner_engine,
            user.user_id,
            day=date(2026, 1, day),
            hhi_equity=15_000_000,
            hhi_total=35_000_000,
        )

    created = await client.post(
        f"{_API}/strategy-evaluations",
        json={"strategy_id": doc["strategy_id"], **_PERIOD, "force": False},
        headers=_headers(user, key="persona-race-eval"),
    )
    assert created.status_code == 202, created.text

    # 评估在途不再 409：其余维度照常按本地数据构建。
    allowed = await client.post(
        f"{_API}/persona/rebuild",
        json=_PERIOD,
        headers=_headers(user, key="persona-race-allowed"),
    )
    assert allowed.status_code == 202, allowed.text
    first_outcome = await _run_job(
        settings,
        user,
        allowed.json()["job_id"],
        {"period_start": _PERIOD["period_start"], "period_end": _PERIOD["period_end"]},
    )
    assert first_outcome["status"] == "succeeded", first_outcome

    snapshot = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    payload = snapshot.json()["snapshot"]
    dims = {item["dimension"]: item for item in payload["dimensions"]}
    assert payload["status"] != "insufficient"
    assert dims["position_level"]["status"] == "ok"
    assert dims["rule_consistency"]["status"] == "insufficient"
    assert {"code": "PERSONA_NO_EVAL_RUN", "dimension": None} in payload["missing"]
    assert all(item["dimension"] != "rule_consistency" for item in payload["missing"])

    run = created.json()
    outcome = await _run_job(
        settings,
        user,
        run["links"]["self"].rsplit("/", 1)[-1],
        {"run_id": run["run_id"]},
    )
    assert outcome["status"] == "succeeded", outcome

    # 新的在途评估不影响已有 completed run 覆盖的期间。
    second = await client.post(
        f"{_API}/strategy-evaluations",
        json={
            "strategy_id": doc["strategy_id"],
            "period_start": "2026-02-01",
            "period_end": "2026-02-28",
            "force": False,
        },
        headers=_headers(user, key="persona-race-eval-2"),
    )
    assert second.status_code == 202, second.text

    rebuilt = await client.post(
        f"{_API}/persona/rebuild",
        json=_PERIOD,
        headers=_headers(user, key="persona-race-rebuild"),
    )
    assert rebuilt.status_code == 202, rebuilt.text
    body = rebuilt.json()
    persona_outcome = await _run_job(
        settings,
        user,
        body["job_id"],
        {"period_start": _PERIOD["period_start"], "period_end": _PERIOD["period_end"]},
        now=_NOW + timedelta(minutes=1),
    )
    assert persona_outcome["status"] == "succeeded", persona_outcome

    snapshot = await client.get(f"{_API}/persona", params=_PERIOD, headers=user.headers)
    assert snapshot.status_code == 200, snapshot.text
    payload = snapshot.json()["snapshot"]
    assert payload["status"] != "insufficient"
    assert all(item["code"] != "PERSONA_NO_EVAL_RUN" for item in payload["missing"])


async def test_api_159_history_and_rebuild_conflict(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    doc = await _active_strategy(client, user)
    await _seed_built_state(owner_engine, user.user_id)
    await _seed_holdings(owner_engine, user.user_id)
    await _create_and_run_eval(client, user, settings, doc["strategy_id"])
    rebuilt = await client.post(
        f"{_API}/persona/rebuild",
        json=_PERIOD,
        headers=_headers(user, key="persona-history-rebuild"),
    )
    assert rebuilt.status_code == 202
    body = rebuilt.json()
    await _run_job(
        settings,
        user,
        body["job_id"],
        {"period_start": _PERIOD["period_start"], "period_end": _PERIOD["period_end"]},
    )

    history = await client.get(f"{_API}/persona/history", headers=user.headers)
    assert history.status_code == 200, history.text
    items = history.json()["items"]
    assert len(items) >= 1
    assert items[0]["status"] in {"ok", "partial", "insufficient"}

    # 同 scope 在途且参数不同 → 409（同参数会复用）。
    active = await client.post(
        f"{_API}/persona/rebuild",
        json={"period_start": "2026-04-01", "period_end": "2026-06-30"},
        headers=_headers(user, key="persona-conflict-active"),
    )
    assert active.status_code == 202, active.text
    conflict = await client.post(
        f"{_API}/persona/rebuild",
        json={"period_start": "2026-07-01", "period_end": "2026-09-30"},
        headers=_headers(user, key="persona-conflict-other"),
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["code"] == "JOB_ALREADY_RUNNING"

    bad = await client.post(
        f"{_API}/persona/rebuild",
        json={"period_start": "2026-03-31", "period_end": "2026-01-01"},
        headers=_headers(user, key="persona-bad-period"),
    )
    assert bad.status_code == 422
    missing_key = await client.post(f"{_API}/persona/rebuild", json=_PERIOD, headers=user.headers)
    assert missing_key.status_code == 422


async def test_api_161_declared_period_version(
    client: httpx.AsyncClient,
    user: Any,
    settings: Settings,
    owner_engine: AsyncEngine,
) -> None:
    doc = await _active_strategy(client, user)
    await _seed_built_state(owner_engine, user.user_id)
    await _seed_holdings(owner_engine, user.user_id)
    for day in range(1, 21):
        await _seed_exposure(
            owner_engine,
            user.user_id,
            day=date(2026, 1, day),
            hhi_equity=15_000_000,
            hhi_total=35_000_000,
        )
    run = await _create_and_run_eval(client, user, settings, doc["strategy_id"])

    declared = await client.get(
        f"{_API}/strategy-comparisons",
        params={"mode": "declared", "strategy_id": doc["strategy_id"], "run_id": run["run_id"]},
        headers=user.headers,
    )
    assert declared.status_code == 200, declared.text
    payload = declared.json()
    assert payload["mode"] == "declared"
    assert payload["items"]
    assert payload["items"][0]["a"]["threshold"] == {"value": "20", "scale": 2}
    assert payload["items"][0]["b"]["verdict"] == "violation"
    # 规则按 `clause_key + rule_type` 对齐（手工规则 clause_key 以 manual- 开头）
    assert payload["items"][0]["key"] == (f"max_single_position_weight:{doc['rule']['clause_key']}")
    for side in ("a", "b"):
        coverage = payload["items"][0][side]["data_coverage"]
        if coverage is None:  # declared 侧是口径声明，无样本覆盖
            assert side == "a"
            continue
        assert isinstance(coverage, int) and 0 <= coverage <= 100
    assert payload["conclusion"]

    period = await client.get(
        f"{_API}/strategy-comparisons",
        params={
            "mode": "period",
            "strategy_id": doc["strategy_id"],
            "period_a_start": "2026-01-01",
            "period_a_end": "2026-01-10",
            "period_b_start": "2026-01-11",
            "period_b_end": "2026-01-31",
        },
        headers=user.headers,
    )
    assert period.status_code == 200, period.text
    period_body = period.json()
    keys = {item["key"] for item in period_body["items"]}
    assert {"exposure.hhi_equity", "exposure.hhi_total"} <= keys
    hhi_equity = next(item for item in period_body["items"] if item["key"] == "exposure.hhi_equity")
    hhi_total = next(item for item in period_body["items"] if item["key"] == "exposure.hhi_total")
    assert hhi_equity["note"] == "结论口径（hhi_equity）"
    assert hhi_total["note"] == "仅展示，不参与结论"
    assert "hhi_equity" in period_body["conclusion"]
    assert "hhi_total" not in period_body["conclusion"]

    # 新建 v2（无评估）→ 版本对比只返回样本不足。
    detail = await client.get(f"{_API}/strategies/{doc['strategy_id']}", headers=user.headers)
    updated = await client.put(
        f"{_API}/strategies/{doc['strategy_id']}",
        json={"content_md": "# v2\n\n单票不超过 20%"},
        headers={
            **_headers(user, key="persona-version-update"),
            "If-Match": str(detail.json()["version"]),
        },
    )
    assert updated.status_code == 200, updated.text
    version = await client.get(
        f"{_API}/strategy-comparisons",
        params={
            "mode": "version",
            "strategy_id": doc["strategy_id"],
            "version_a": 1,
            "version_b": 2,
            "period_start": "2026-01-01",
            "period_end": "2026-01-31",
        },
        headers=user.headers,
    )
    assert version.status_code == 200, version.text
    assert "样本不足" in version.json()["caliber_diff"][0]

    missing_mode = await client.get(
        f"{_API}/strategy-comparisons",
        params={"strategy_id": doc["strategy_id"]},
        headers=user.headers,
    )
    assert missing_mode.status_code == 422

    missing_run = await client.get(
        f"{_API}/strategy-comparisons",
        params={"mode": "declared", "strategy_id": doc["strategy_id"]},
        headers=user.headers,
    )
    assert missing_run.status_code == 422


async def test_api_161_cross_account_404(client: httpx.AsyncClient, account_factory: Any) -> None:
    owner = await account_factory()
    intruder = await account_factory()
    doc = await _create_strategy(client, owner)
    response = await client.get(
        f"{_API}/strategy-comparisons",
        params={
            "mode": "declared",
            "strategy_id": doc["strategy_id"],
            "run_id": str(uuid.uuid4()),
        },
        headers=intruder.headers,
    )
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"
