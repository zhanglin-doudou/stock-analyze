"""API-085 验收：`GET /assets/chart` 资产日线 chart-ready 视图。

覆盖设计（前端重构 D3）：
* happy：points 按日期升序、v 为 [0,1] 定点字符串、amount_label 后端定点串；
* blocked 行不进入序列；未构建/全 blocked → n_points=0；
* 跨用户空序列、admin 403、无 token 401；limit 0/501→422、未知 query→400；
* 只读：调用前后 review.asset_daily 行数不变。
"""

from __future__ import annotations

import re
import uuid
from datetime import date
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from stock_api.version import API_PREFIX

pytestmark = pytest.mark.api

_V_RE = re.compile(r"^(?:0|1)\.\d{4}$")
_MONEY_RE = re.compile(r"^-?\d+\.\d{2}$")
_ASSET_DEFINITION_VERSION = "1.0"


async def _insert_asset_points(
    engine: AsyncEngine,
    *,
    user_id: uuid.UUID,
    points: list[tuple[date, int, str] | tuple[date, int, str, int]],
) -> None:
    """直插资产日线：points=(trade_date, total_assets_units, status[, cashflow_units])。"""
    async with engine.begin() as conn:
        for point in points:
            trade_date, total_units, status = point[:3]
            cashflow_units = point[3] if len(point) > 3 else 0
            await conn.execute(
                text(
                    "insert into review.asset_daily "
                    "(id, user_id, trade_date, cash_units, market_value_units, "
                    " total_assets_units, holding_cost_units, unrealized_pnl_units, "
                    " holding_count, cashflow_units, status, status_reason, "
                    " definition_version, rebuilt_at) "
                    "values (:id, :uid, :d, 0, :total, :total, 0, 0, 1, :cashflow, :status, "
                    "        :reason, :version, now())"
                ),
                {
                    "id": f"ast_{uuid.uuid4().hex[:32]}",
                    "uid": user_id,
                    "d": trade_date,
                    "total": total_units,
                    "cashflow": cashflow_units,
                    "status": status,
                    "reason": "测试阻断" if status == "blocked" else None,
                    "version": _ASSET_DEFINITION_VERSION,
                },
            )


async def _insert_build_state(
    engine: AsyncEngine,
    *,
    user_id: uuid.UUID,
    data_as_of: date,
    rows_count: int,
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into review.asset_build_state "
                "(user_id, start_date, last_built_through, last_built_at, data_as_of, "
                " last_status, last_mode, definition_version, rows_count, "
                " last_rows_written, version) "
                "values (:uid, :start, :through, now(), :as_of, 'ok', 'full', :version, "
                "        :rows, :rows, 1)"
            ),
            {
                "uid": user_id,
                "start": date(2026, 6, 28),
                "through": data_as_of,
                "as_of": data_as_of,
                "version": _ASSET_DEFINITION_VERSION,
                "rows": rows_count,
            },
        )


@pytest.mark.asyncio
async def test_api_085_happy_returns_normalized_ascending_points(
    client: httpx.AsyncClient,
    user: Any,
    owner_engine: AsyncEngine,
) -> None:
    points = [
        (date(2026, 6, 28), 10_000_000, "ok"),
        (date(2026, 6, 29), 10_200_000, "ok"),
        (date(2026, 6, 30), 10_500_000, "ok"),
    ]
    await _insert_asset_points(owner_engine, user_id=user.user_id, points=points)
    await _insert_build_state(
        owner_engine, user_id=user.user_id, data_as_of=date(2026, 6, 30), rows_count=3
    )

    resp = await client.get(
        f"{API_PREFIX}/assets/chart", headers=user.headers, params={"limit": 200}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # 06-28 为周日（非交易日）：原始表与轴均剔除，不再随资产行返回。
    assert body["n_points"] == 2
    assert body["table_row_count"] == 2
    assert body["data_as_of"] == "2026-06-30"
    assert body["definition_version"] == _ASSET_DEFINITION_VERSION
    assert body["build_state"] in {"current", "stale"}
    assert [p["date"] for p in body["points"]] == ["2026-06-29", "2026-06-30"]
    assert [p["on_axis"] for p in body["points"]] == [True, True]
    assert [p["v"] for p in body["points"]] == ["0.0000", "1.0000"]
    assert body["points"][0]["label"] == "06-29"
    assert _MONEY_RE.match(body["points"][0]["amount_label"])
    assert body["points"][-1]["amount_label"] == "105000.00"
    for point in body["points"]:
        assert _V_RE.match(point["v"]), point
        assert point["cashflow"] == "0.00"
        assert point["cashflow_direction"] == "none"


@pytest.mark.asyncio
async def test_api_085_cashflow_direction_and_display(
    client: httpx.AsyncClient,
    user: Any,
    owner_engine: AsyncEngine,
) -> None:
    """净转入/净转出由后端给方向 + 定点字符串，前端不解析符号。"""
    points = [
        (date(2026, 6, 29), 10_000_000, "ok", 0),
        (date(2026, 6, 30), 10_200_000, "ok", 1_000_000),
        (date(2026, 7, 1), 10_500_000, "ok", -500_000),
    ]
    await _insert_asset_points(owner_engine, user_id=user.user_id, points=points)
    await _insert_build_state(
        owner_engine, user_id=user.user_id, data_as_of=date(2026, 7, 1), rows_count=3
    )

    resp = await client.get(f"{API_PREFIX}/assets/chart", headers=user.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    by_date = {point["date"]: point for point in body["points"]}
    assert by_date["2026-06-29"]["cashflow"] == "0.00"
    assert by_date["2026-06-29"]["cashflow_direction"] == "none"
    assert by_date["2026-06-30"]["cashflow"] == "10000.00"
    assert by_date["2026-06-30"]["cashflow_direction"] == "in"
    assert by_date["2026-07-01"]["cashflow"] == "-5000.00"
    assert by_date["2026-07-01"]["cashflow_direction"] == "out"


@pytest.mark.asyncio
async def test_api_085_blocked_rows_are_retained_but_not_drawable(
    client: httpx.AsyncClient,
    user: Any,
    owner_engine: AsyncEngine,
) -> None:
    points = [
        (date(2026, 6, 28), 10_000_000, "ok"),
        (date(2026, 6, 29), 0, "blocked"),
        (date(2026, 6, 30), 10_500_000, "ok"),
    ]
    await _insert_asset_points(owner_engine, user_id=user.user_id, points=points)
    await _insert_build_state(
        owner_engine, user_id=user.user_id, data_as_of=date(2026, 6, 30), rows_count=3
    )

    resp = await client.get(f"{API_PREFIX}/assets/chart", headers=user.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # 06-28 周日剔除；06-29 为交易日 blocked 行，保留可见但不计入可绘制点。
    assert body["n_points"] == 1
    assert [p["date"] for p in body["points"]] == ["2026-06-29", "2026-06-30"]
    blocked_point = next(p for p in body["points"] if p["date"] == "2026-06-29")
    assert blocked_point["blocked"] is True
    assert blocked_point["status"] == "blocked"
    assert blocked_point["amount_label"] is None
    assert blocked_point["cashflow_direction"] == "blocked"
    assert body["status"] == "degraded"
    assert body["blocked"][0]["date"] == "2026-06-29"


async def _insert_asset_with_return(
    engine: AsyncEngine,
    *,
    user_id: uuid.UUID,
    points: list[tuple[date, int, int | None] | tuple[date, int, int | None, int]],
) -> None:
    """直插资产日线并带 `daily_return_units`（scale=8）；可选第 4 位 `cashflow_units`。"""
    async with engine.begin() as conn:
        for point in points:
            trade_date, total_units, return_units = point[:3]
            cashflow_units = point[3] if len(point) > 3 else 0
            await conn.execute(
                text(
                    "insert into review.asset_daily "
                    "(id, user_id, trade_date, cash_units, market_value_units, "
                    " total_assets_units, holding_cost_units, unrealized_pnl_units, "
                    " holding_count, cashflow_units, prev_total_assets_units, "
                    " daily_pnl_units, daily_return_units, status, status_reason, "
                    " definition_version, rebuilt_at) "
                    "values (:id, :uid, :d, 0, :total, :total, 0, 0, 1, :cashflow, 0, 0, :ret, "
                    "        'ok', null, :version, now())"
                ),
                {
                    "id": f"ast_{uuid.uuid4().hex[:32]}",
                    "uid": user_id,
                    "d": trade_date,
                    "total": total_units,
                    "ret": return_units,
                    "cashflow": cashflow_units,
                    "version": _ASSET_DEFINITION_VERSION,
                },
            )


@pytest.mark.asyncio
async def test_api_085_three_lines_base100_and_cum_return(
    client: httpx.AsyncClient,
    user: Any,
    owner_engine: AsyncEngine,
) -> None:
    """基准可用时：总资产/累积收益/基准三线基期=100，累积收益按日收益复利。"""
    points = [
        (date(2026, 6, 29), 100_000_000, None),
        (date(2026, 6, 30), 101_000_000, 1_000_000),
        (date(2026, 7, 1), 102_010_000, 1_000_000),
    ]
    await _insert_asset_with_return(owner_engine, user_id=user.user_id, points=points)
    await _insert_build_state(
        owner_engine, user_id=user.user_id, data_as_of=date(2026, 7, 1), rows_count=3
    )
    resp = await client.get(f"{API_PREFIX}/assets/chart", headers=user.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] in {"ok", "degraded"}
    assert body["base_date"] == "2026-06-29"
    assert body["n_points"] == 3
    assert body["benchmark"]["instrument_id"] == "hs300_tr"
    by_date = {p["date"]: p for p in body["points"]}
    assert by_date["2026-06-29"]["total_index"] == "100.00"
    assert by_date["2026-06-29"]["cum_return_index"] == "100.00"
    assert by_date["2026-06-30"]["total_index"] == "101.00"
    assert by_date["2026-06-30"]["cum_return_index"] == "101.00"
    assert by_date["2026-07-01"]["total_index"] == "102.01"
    assert by_date["2026-07-01"]["cum_return_index"] == "102.01"
    assert by_date["2026-07-01"]["cum_return_label"] == "+2.01%"
    assert by_date["2026-06-29"]["cum_return_amount_label"] == "0.00"
    assert by_date["2026-06-30"]["cum_return_amount_label"] == "10000.00"
    assert by_date["2026-07-01"]["cum_return_amount_label"] == "20100.00"
    assert by_date["2026-07-01"]["benchmark_index"] is not None


@pytest.mark.asyncio
async def test_api_085_cum_return_amount_excludes_transfers(
    client: httpx.AsyncClient,
    user: Any,
    owner_engine: AsyncEngine,
) -> None:
    """累积收益额 = 当日总资产 − 基期总资产 − 期间净转入/出。"""
    points = [
        (date(2026, 6, 29), 10_000_000, None, 0),
        (date(2026, 6, 30), 11_200_000, 1_000_000, 1_000_000),
        (date(2026, 7, 1), 11_500_000, 1_000_000, -500_000),
    ]
    await _insert_asset_with_return(owner_engine, user_id=user.user_id, points=points)
    await _insert_build_state(
        owner_engine, user_id=user.user_id, data_as_of=date(2026, 7, 1), rows_count=3
    )

    resp = await client.get(f"{API_PREFIX}/assets/chart", headers=user.headers)
    assert resp.status_code == 200, resp.text
    by_date = {point["date"]: point for point in resp.json()["points"]}
    assert by_date["2026-06-29"]["cum_return_amount_label"] == "0.00"
    # 次日转入 10,000.00 不算收益：资产增加 12,000.00，收益额只算 2,000.00。
    assert by_date["2026-06-30"]["cum_return_amount_label"] == "2000.00"
    assert by_date["2026-07-01"]["cum_return_amount_label"] == "10000.00"


@pytest.mark.asyncio
async def test_api_085_cum_return_amount_is_full_history_not_window_base(
    client: httpx.AsyncClient,
    user: Any,
    owner_engine: AsyncEngine,
) -> None:
    """`limit=1` 时图窗基期=最后一行，但累积收益额仍按全历史锚点计算。"""
    points = [
        (date(2026, 6, 29), 10_000_000, None),
        (date(2026, 6, 30), 11_200_000, 1_000_000, 1_000_000),
        (date(2026, 7, 1), 11_500_000, 1_000_000, -500_000),
    ]
    await _insert_asset_with_return(owner_engine, user_id=user.user_id, points=points)
    await _insert_build_state(
        owner_engine, user_id=user.user_id, data_as_of=date(2026, 7, 1), rows_count=3
    )

    resp = await client.get(f"{API_PREFIX}/assets/chart", params={"limit": 1}, headers=user.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["base_date"] == "2026-07-01"
    assert len(body["points"]) == 1
    assert body["points"][0]["cum_return_amount_label"] == "10000.00"


@pytest.mark.asyncio
async def test_api_085_all_zero_assets_is_empty_not_degraded(
    client: httpx.AsyncClient,
    user: Any,
    owner_engine: AsyncEngine,
) -> None:
    """r4 第 2 项：无任何可绘制线 → `empty` 优先于 `CUM_RETURN_UNAVAILABLE`。"""
    await _insert_asset_points(
        owner_engine,
        user_id=user.user_id,
        points=[
            (date(2026, 6, 29), 0, "ok"),
            (date(2026, 6, 30), 0, "ok"),
        ],
    )
    await _insert_build_state(
        owner_engine, user_id=user.user_id, data_as_of=date(2026, 6, 30), rows_count=2
    )
    resp = await client.get(f"{API_PREFIX}/assets/chart", headers=user.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "empty"
    assert body["n_points"] == 0
    assert len(body["points"]) == 2  # 行仍保留在原始表


@pytest.mark.asyncio
async def test_api_085_not_built_returns_empty_points(
    client: httpx.AsyncClient,
    user: Any,
) -> None:
    resp = await client.get(f"{API_PREFIX}/assets/chart", headers=user.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["points"] == []
    assert body["n_points"] == 0
    assert body["status"] == "empty"
    assert body["build_state"] == "missing"


@pytest.mark.asyncio
async def test_api_085_isolation_admin_and_auth(
    client: httpx.AsyncClient,
    owner_engine: AsyncEngine,
    user: Any,
    admin: Any,
    account_factory: Any,
) -> None:
    await _insert_asset_points(
        owner_engine,
        user_id=user.user_id,
        points=[(date(2026, 6, 30), 10_500_000, "ok")],
    )
    await _insert_build_state(
        owner_engine, user_id=user.user_id, data_as_of=date(2026, 6, 30), rows_count=1
    )

    other = await account_factory()
    other_resp = await client.get(f"{API_PREFIX}/assets/chart", headers=other.headers)
    assert other_resp.status_code == 200
    assert other_resp.json()["points"] == []

    admin_resp = await client.get(f"{API_PREFIX}/assets/chart", headers=admin.headers)
    assert admin_resp.status_code == 403, admin_resp.text

    unauth = await client.get(f"{API_PREFIX}/assets/chart")
    assert unauth.status_code == 401


@pytest.mark.asyncio
async def test_api_085_query_validation(
    client: httpx.AsyncClient,
    user: Any,
) -> None:
    for limit in (0, 501):
        resp = await client.get(
            f"{API_PREFIX}/assets/chart", headers=user.headers, params={"limit": limit}
        )
        assert resp.status_code == 422, (limit, resp.text)
    unknown = await client.get(
        f"{API_PREFIX}/assets/chart", headers=user.headers, params={"foo": "1"}
    )
    assert unknown.status_code == 400, unknown.text
    assert unknown.headers["content-type"].startswith("application/problem+json")


@pytest.mark.asyncio
async def test_api_085_is_read_only(
    client: httpx.AsyncClient,
    user: Any,
    owner_engine: AsyncEngine,
) -> None:
    await _insert_asset_points(
        owner_engine,
        user_id=user.user_id,
        points=[(date(2026, 6, 30), 10_500_000, "ok")],
    )
    await _insert_build_state(
        owner_engine, user_id=user.user_id, data_as_of=date(2026, 6, 30), rows_count=1
    )
    async with owner_engine.connect() as conn:
        before = (await conn.execute(text("select count(*) from review.asset_daily"))).scalar_one()
    resp = await client.get(f"{API_PREFIX}/assets/chart", headers=user.headers)
    assert resp.status_code == 200
    async with owner_engine.connect() as conn:
        after = (await conn.execute(text("select count(*) from review.asset_daily"))).scalar_one()
    assert before == after


@pytest.mark.asyncio
async def test_api_085_three_lines_warnings_for_price_proxy_legacy(
    client: httpx.AsyncClient,
    user: Any,
    owner_engine: AsyncEngine,
) -> None:
    """默认历史别名 hs300_tr 为价格代理：三线可用但透出 PRICE_BASIS / LEGACY 警告。"""
    await _insert_asset_with_return(
        owner_engine,
        user_id=user.user_id,
        points=[
            (date(2026, 6, 29), 100_000_000, None),
            (date(2026, 6, 30), 101_000_000, 1_000_000),
        ],
    )
    await _insert_build_state(
        owner_engine, user_id=user.user_id, data_as_of=date(2026, 6, 30), rows_count=2
    )
    resp = await client.get(f"{API_PREFIX}/assets/chart", headers=user.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    codes = {item["code"] for item in body["warnings"]}
    assert {"PRICE_BASIS", "LEGACY_BENCHMARK_ALIAS"} <= codes, body["warnings"]
    assert body["benchmark"]["is_proxy"] is True
    assert body["benchmark"]["return_basis"] == "price_proxy"


@pytest.mark.asyncio
async def test_api_085_limit_caps_drawable_points(
    client: httpx.AsyncClient,
    user: Any,
    owner_engine: AsyncEngine,
) -> None:
    """limit = 可绘制交易日点数（blocked/节假日不占名额），max 500。"""
    await _insert_asset_points(
        owner_engine,
        user_id=user.user_id,
        points=[
            (date(2026, 6, 27), 9_000_000, "ok"),  # 周六（不占名额）
            (date(2026, 6, 29), 10_000_000, "ok"),
            (date(2026, 6, 30), 10_100_000, "ok"),
            (date(2026, 7, 1), 10_200_000, "ok"),
            (date(2026, 7, 2), 10_300_000, "ok"),
        ],
    )
    await _insert_build_state(
        owner_engine, user_id=user.user_id, data_as_of=date(2026, 7, 2), rows_count=5
    )

    limited = await client.get(
        f"{API_PREFIX}/assets/chart", headers=user.headers, params={"limit": 2}
    )
    assert limited.status_code == 200, limited.text
    body = limited.json()
    assert body["n_points"] == 2
    # 回溯到最新 2 个可绘制点（07-01、07-02），窗口从 07-01 起。
    assert [p["date"] for p in body["points"]] == ["2026-07-01", "2026-07-02"]
    assert body["table_row_count"] == 2

    wide = await client.get(
        f"{API_PREFIX}/assets/chart", headers=user.headers, params={"limit": 500}
    )
    assert wide.status_code == 200, wide.text
    assert wide.json()["n_points"] == 4
    assert len(wide.json()["points"]) == 4  # 周六为非交易日，已剔除


@pytest.mark.asyncio
async def test_api_085_blocked_trading_day_visible_and_degraded(
    client: httpx.AsyncClient,
    user: Any,
    owner_engine: AsyncEngine,
) -> None:
    """交易日的 blocked 行保留可见（on_axis=true）、走 degraded、数值列 null（断线）。"""
    await _insert_asset_points(
        owner_engine,
        user_id=user.user_id,
        points=[
            (date(2026, 6, 29), 0, "blocked", 1_000_000),  # 交易日阻断 + 资金划转
            (date(2026, 6, 30), 10_100_000, "ok"),
        ],
    )
    await _insert_build_state(
        owner_engine, user_id=user.user_id, data_as_of=date(2026, 6, 30), rows_count=2
    )
    resp = await client.get(f"{API_PREFIX}/assets/chart", headers=user.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "degraded"
    assert any(item["date"] == "2026-06-29" for item in body["blocked"])
    assert any(item["code"] == "ASSET_BLOCKED" for item in body["degraded_reasons"])
    blocked_point = next(p for p in body["points"] if p["date"] == "2026-06-29")
    assert blocked_point["on_axis"] is True
    assert blocked_point["blocked"] is True
    assert blocked_point["cashflow"] is None
    assert blocked_point["cashflow_direction"] == "blocked"
    assert blocked_point["status"] == "blocked"
    assert body["n_points"] == 1


@pytest.mark.asyncio
async def test_api_085_cum_return_unavailable_when_only_blocked(
    client: httpx.AsyncClient,
    user: Any,
    owner_engine: AsyncEngine,
) -> None:
    """有 blocked 行但无正资产交易日：降级（不是 empty），透出 CUM_RETURN_UNAVAILABLE。"""
    await _insert_asset_points(
        owner_engine,
        user_id=user.user_id,
        points=[
            (date(2026, 6, 29), 0, "blocked"),
            (date(2026, 6, 30), 0, "blocked"),
        ],
    )
    await _insert_build_state(
        owner_engine, user_id=user.user_id, data_as_of=date(2026, 6, 30), rows_count=2
    )
    resp = await client.get(f"{API_PREFIX}/assets/chart", headers=user.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["base_date"] is None
    assert any(item["code"] == "CUM_RETURN_UNAVAILABLE" for item in body["degraded_reasons"])
    assert any(item["code"] == "CUM_RETURN_UNAVAILABLE" for item in body["missing"])
    assert len(body["blocked"]) == 2
