"""人物画像按区间分享验收（API-168~171，2026-12-28）。

覆盖：
- API-168：精确区间快照校验（409 PERSONA_NOT_READY，不回退 covering）、创建 201、
  重复创建 200 同链接、区间倒置 422、跨租户/管理员权限。
- API-169：未开启/撤销后 `share=null`、创建后回显完整链接、区间校验。
- API-170：撤销 204 幂等、撤销后匿名 410、重新开启生成新 token、旧 token 失效。
- API-171：匿名读取该区间最新快照（重建后自动更新）、无账号字段、no-store/noindex、
  未知/畸形 token 404、超限 429、日志脱敏（单测）。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from stock_platform.config import Settings

pytestmark = pytest.mark.api

_API = "/api/v1"
_START = date(2026, 1, 1)
_END = date(2026, 1, 31)
_PERIOD = {"period_start": _START.isoformat(), "period_end": _END.isoformat()}


async def _seed_snapshot(
    engine: AsyncEngine,
    user_id: uuid.UUID,
    *,
    text_value: str = "样本充足，节奏稳定。",
    computed_at: datetime | None = None,
    period_start: date = _START,
    period_end: date = _END,
    status: str = "ok",
) -> uuid.UUID:
    persona_id = uuid.uuid4()
    at = computed_at or (datetime(2026, 1, 31, 12, 0, tzinfo=UTC))
    sample = {
        "days": 31,
        "entries": 2,
        "exits": 1,
        "rounds": 1,
        "flags": 0,
        "rule_M": 0,
        "rule_data_coverage": 0,
    }
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into review.persona_snapshot "
                "(id, user_id, period_start, period_end, status, engine_version, "
                " features_version, inputs_hash, sample, dimensions, tags, comparison, "
                " missing, computed_at, llm_comment_status, llm_comment_text, "
                " llm_comment_generated_at) "
                "values (:id, :uid, :ps, :pe, :status, 'persona_engine@1.2.0', "
                " 'features@1.1', :ih, CAST(:sample AS jsonb), "
                " '{}'::jsonb, '[]'::jsonb, '{}'::jsonb, '[]'::jsonb, :at, "
                " 'ok', :txt, :at)"
            ),
            {
                "id": str(persona_id),
                "uid": user_id,
                "ps": period_start,
                "pe": period_end,
                "status": status,
                "ih": uuid.uuid4().hex * 2,
                "sample": json.dumps(sample),
                "at": at,
                "txt": text_value,
            },
        )
    return persona_id


def _token_from_url(url: str) -> str:
    parsed = urlparse(url)
    assert parsed.path == "/s"
    query = parse_qs(parsed.query)
    assert query.get("type") == ["persona"]
    assert len(query.get("token", [])) == 1
    return query["token"][0]


async def _create_share(
    client: httpx.AsyncClient, headers: dict[str, str], period: dict[str, str] | None = None
) -> httpx.Response:
    return await client.post(
        f"{_API}/persona/shares",
        json=period or _PERIOD,
        headers=headers,
    )


async def test_create_echo_revoke_and_latest_snapshot(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    # 无精确快照：不可分享
    missing = await _create_share(client, user.headers)
    assert missing.status_code == 409, missing.text
    assert missing.json()["code"] == "PERSONA_NOT_READY"

    first_id = await _seed_snapshot(owner_engine, user.user_id, text_value="旧短评")
    created = await _create_share(client, user.headers)
    assert created.status_code == 201, created.text
    share = created.json()["share"]
    assert share["share_id"].startswith("psh_")
    assert share["token_prefix"].startswith("shr_")
    assert share["expires_at"] is None
    assert share["period_start"] == "2026-01-01"
    assert share["period_end"] == "2026-01-31"
    token = _token_from_url(share["url"])
    assert share["url"].endswith(f"/s?token={token}&type=persona")

    # 重复开启：200 返回同一链接，不新建
    repeated = await _create_share(client, user.headers)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["share"]["share_id"] == share["share_id"]
    assert repeated.json()["share"]["url"] == share["url"]

    # 回显
    echo = await client.get(f"{_API}/persona/share", params=_PERIOD, headers=user.headers)
    assert echo.status_code == 200, echo.text
    assert echo.json()["share"]["share_id"] == share["share_id"]

    # 匿名读取：旧快照
    anon = await client.get(f"{_API}/persona-shares/{token}")
    assert anon.status_code == 200, anon.text
    body = anon.json()
    assert body["snapshot"]["persona_id"] == str(first_id)
    assert body["comment"]["text"] == "旧短评"
    assert "user_id" not in body and "email" not in body
    assert anon.headers["Cache-Control"] == "private, no-store"
    assert "noindex" in anon.headers["X-Robots-Tag"]

    # 同区间新增更晚快照 → 匿名读取最新（不复制快照）
    second_id = await _seed_snapshot(
        owner_engine,
        user.user_id,
        text_value="最新短评",
        computed_at=datetime(2026, 2, 1, 12, 0, tzinfo=UTC),
    )
    latest = await client.get(f"{_API}/persona-shares/{token}")
    assert latest.status_code == 200, latest.text
    assert latest.json()["snapshot"]["persona_id"] == str(second_id)
    assert latest.json()["comment"]["text"] == "最新短评"

    # 撤销：幂等 204，立即 410
    revoked = await client.delete(
        f"{_API}/persona/shares/{share['share_id']}", headers=user.headers
    )
    assert revoked.status_code == 204
    expired = await client.get(f"{_API}/persona-shares/{token}")
    assert expired.status_code == 410
    assert expired.json()["code"] == "SHARE_EXPIRED"
    assert expired.headers["Cache-Control"] == "private, no-store"

    again = await client.delete(f"{_API}/persona/shares/{share['share_id']}", headers=user.headers)
    assert again.status_code == 204

    cleared = await client.get(f"{_API}/persona/share", params=_PERIOD, headers=user.headers)
    assert cleared.status_code == 200
    assert cleared.json()["share"] is None

    # 重新开启：新 token，旧 token 仍 410
    recreated = await _create_share(client, user.headers)
    assert recreated.status_code == 201, recreated.text
    new_share = recreated.json()["share"]
    assert new_share["share_id"] != share["share_id"]
    new_token = _token_from_url(new_share["url"])
    assert new_token != token
    assert (await client.get(f"{_API}/persona-shares/{token}")).status_code == 410
    assert (await client.get(f"{_API}/persona-shares/{new_token}")).status_code == 200


async def test_period_validation_and_exact_snapshot_only(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    # 只有覆盖区间快照，没有精确区间 → 409（不回退 latest_covering）
    await _seed_snapshot(
        owner_engine,
        user.user_id,
        period_start=date(2026, 1, 1),
        period_end=date(2026, 6, 30),
    )
    feb = {"period_start": "2026-02-01", "period_end": "2026-02-28"}
    covered_only = await _create_share(client, user.headers, period=feb)
    assert covered_only.status_code == 409, covered_only.text
    assert covered_only.json()["code"] == "PERSONA_NOT_READY"

    await _seed_snapshot(
        owner_engine,
        user.user_id,
        period_start=date(2026, 2, 1),
        period_end=date(2026, 2, 28),
    )
    exact = await _create_share(client, user.headers, period=feb)
    assert exact.status_code == 201, exact.text

    # 区间倒置 / 缺参 / 非法日期
    inverted = {"period_start": "2026-02-28", "period_end": "2026-02-01"}
    bad_create = await _create_share(client, user.headers, period=inverted)
    assert bad_create.status_code == 422
    assert bad_create.json()["code"] == "VALIDATION_ERROR"

    bad_echo = await client.get(f"{_API}/persona/share", params=inverted, headers=user.headers)
    assert bad_echo.status_code == 422

    missing_param = await client.get(
        f"{_API}/persona/share",
        params={"period_start": "2026-02-01"},
        headers=user.headers,
    )
    assert missing_param.status_code == 422

    bad_date = await _create_share(
        client,
        user.headers,
        period={"period_start": "not-a-date", "period_end": "2026-02-28"},
    )
    assert bad_date.status_code == 422


async def test_isolation_unknown_token_and_audit(
    client: httpx.AsyncClient,
    api_prefix: str,
    user: Any,
    admin: Any,
    owner_engine: AsyncEngine,
    account_factory: Any,
) -> None:
    await _seed_snapshot(owner_engine, user.user_id)
    created = await _create_share(client, user.headers)
    assert created.status_code == 201, created.text
    share = created.json()["share"]
    token = _token_from_url(share["url"])

    # 其他用户看不到/不能撤销 owner 的链接
    other = await account_factory()
    other_echo = await client.get(f"{_API}/persona/share", params=_PERIOD, headers=other.headers)
    assert other_echo.status_code == 200
    assert other_echo.json()["share"] is None
    other_revoke = await client.delete(
        f"{_API}/persona/shares/{share['share_id']}", headers=other.headers
    )
    assert other_revoke.status_code == 404
    assert other_revoke.json()["code"] == "NOT_FOUND"

    # admin 身份越权
    for method, url, kwargs in (
        ("POST", f"{_API}/persona/shares", {"json": _PERIOD}),
        ("GET", f"{_API}/persona/share", {"params": _PERIOD}),
        (
            "DELETE",
            f"{_API}/persona/shares/{share['share_id']}",
            {},
        ),
    ):
        resp = await client.request(method, url, headers=admin.headers, **kwargs)
        assert resp.status_code == 403, f"{method} {url}: {resp.text}"
        assert resp.json()["code"] == "ADMIN_CANNOT_READ_TRADES"

    # 未知/畸形 token 均 404（不泄露是否存在）
    unknown = await client.get(f"{_API}/persona-shares/shr_{'Z' * 43}")
    assert unknown.status_code == 404
    assert unknown.json()["code"] == "NOT_FOUND"
    assert unknown.headers["Cache-Control"] == "private, no-store"
    malformed = await client.get(f"{_API}/persona-shares/nope")
    assert malformed.status_code == 404
    assert malformed.json()["code"] == "NOT_FOUND"

    # 审计：create 记录存在且不含明文 token/URL
    async with owner_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "select action, meta from platform.audit_log "
                    "where actor_id = :uid and action = 'persona.share.create'"
                ),
                {"uid": user.user_id},
            )
        ).all()
    assert len(rows) == 1
    meta_text = str(rows[0][1])
    assert token not in meta_text
    assert "/s?token=" not in meta_text

    # 匿名响应不带账号标识
    anon = await client.get(f"{api_prefix}/persona-shares/{token}")
    assert anon.status_code == 200, anon.text
    flat = anon.text
    assert "user_id" not in flat
    assert "email" not in flat
    assert "persona_id" in flat


async def test_anonymous_rate_limited(
    client: httpx.AsyncClient, api_prefix: str, settings: Settings
) -> None:
    token = "shr_" + "Q" * 43
    last: httpx.Response | None = None
    for _ in range(settings.report_share_rate_limit + 1):
        last = await client.get(f"{api_prefix}/persona-shares/{token}")
    assert last is not None
    assert last.status_code == 429
    assert last.json()["code"] == "RATE_LIMITED"
    assert int(last.headers["Retry-After"]) >= 1
    assert last.headers["Cache-Control"] == "private, no-store"


async def test_reset_bill_data_clears_persona_share(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    await _seed_snapshot(owner_engine, user.user_id)
    created = await _create_share(client, user.headers)
    assert created.status_code == 201, created.text

    reset = await client.post(
        f"{_API}/settings/reset-bill-data",
        headers={**user.headers, "Idempotency-Key": "reset-persona-share-" + "x" * 16},
    )
    assert reset.status_code == 200, reset.text
    async with owner_engine.connect() as conn:
        left = await conn.scalar(
            text("select count(*) from review.persona_share where user_id = :uid"),
            {"uid": user.user_id},
        )
    assert left == 0
