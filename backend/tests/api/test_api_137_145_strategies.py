"""认知策略 P1 文档层验收（API-137~145、151；AC-01/02/12 权限/归档/路由部分）。

覆盖：模板复制隔离、v1→v2、历史版本只读、If-Match 缺头 422/旧版本 409、
内容不变不建新版本、归档只读、激活需 confirmed、超长 413、游标损坏 400、
跨账号 404、admin 403、特征目录 12 类规则。
"""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from stock_review.models import StrategyRule

pytestmark = pytest.mark.api

_API = "/api/v1"
_KEY = "idem-strategy-0001"
_TEMPLATE_CODES = {"balanced_v1", "trend_following_v1", "low_frequency_v1"}


def _headers(account: Any, key: str | None = None) -> dict[str, str]:
    headers = dict(account.headers)
    if key is not None:
        headers["Idempotency-Key"] = key
    return headers


async def _create(
    client: httpx.AsyncClient,
    account: Any,
    *,
    title: str = "我的策略",
    template_code: str | None = "balanced_v1",
    key: str = _KEY,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"title": title}
    if template_code is not None:
        payload["template_code"] = template_code
    response = await client.post(f"{_API}/strategies", json=payload, headers=_headers(account, key))
    assert response.status_code == 201, response.text
    return response.json()


async def _activate(
    client: httpx.AsyncClient,
    account: Any,
    *,
    strategy_id: str,
    version: int,
    key: str,
) -> httpx.Response:
    return await client.post(
        f"{_API}/strategies/{strategy_id}/activate",
        headers={**_headers(account, key), "If-Match": f'"{version}"'},
    )


async def _insert_confirmed_rule(
    engine: AsyncEngine, *, user_id: uuid.UUID, strategy_id: str, version_id: str
) -> None:
    async with AsyncSession(engine) as session:
        session.add(
            StrategyRule(
                id=uuid.uuid4(),
                user_id=user_id,
                strategy_id=uuid.UUID(strategy_id),
                source_version_id=uuid.UUID(version_id),
                clause_key="c1",
                rule_key=f"rk_{uuid.uuid4().hex[:16]}",
                rule_version=1,
                rule_type="max_single_position_weight",
                threshold_units=15,
                threshold_scale=2,
                unit="ratio",
                sample_min=10,
                status="confirmed",
                rule_params={},
            )
        )
        await session.commit()


# ── API-151 模板 ─────────────────────────────────────────
async def test_api_151_lists_three_templates(client: httpx.AsyncClient, user: Any) -> None:
    response = await client.get(f"{_API}/strategy-templates", headers=user.headers)
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert {item["code"] for item in items} == _TEMPLATE_CODES
    assert sum(1 for item in items if item["is_default"]) == 1
    assert all(item["content_sha256"] for item in items)
    assert all(item["content_md"].strip() for item in items)
    assert all(
        hashlib.sha256(item["content_md"].encode("utf-8")).hexdigest() == item["content_sha256"]
        for item in items
    )


async def test_api_151_admin_forbidden(client: httpx.AsyncClient, admin: Any) -> None:
    response = await client.get(f"{_API}/strategy-templates", headers=admin.headers)
    assert response.status_code == 403
    assert response.json()["code"] == "ADMIN_CANNOT_READ_TRADES"


# ── API-139 新建 / 模板复制隔离 ──────────────────────────
async def test_api_139_create_from_template(client: httpx.AsyncClient, user: Any) -> None:
    body = await _create(client, user)
    assert body["status"] == "draft"
    assert body["template_code"] == "balanced_v1"
    assert body["current_version_no"] == 1
    assert "均衡配置" in body["current_version"]["content_md"]
    assert body["rules"] == []
    # 模板本身不被修改：再列一次模板，hash 与首次一致。
    first = await client.get(f"{_API}/strategy-templates", headers=user.headers)
    second = await client.get(f"{_API}/strategy-templates", headers=user.headers)
    assert first.json() == second.json()


async def test_api_139_idempotent_replay_and_conflict(client: httpx.AsyncClient, user: Any) -> None:
    body = await _create(client, user)
    replay = await client.post(
        f"{_API}/strategies",
        json={"title": "我的策略", "template_code": "balanced_v1"},
        headers=_headers(user, _KEY),
    )
    assert replay.status_code == 201, replay.text
    assert replay.headers.get("Idempotency-Replayed") == "true"
    assert replay.json()["strategy_id"] == body["strategy_id"]

    reused = await client.post(
        f"{_API}/strategies",
        json={"title": "另一个标题", "template_code": "balanced_v1"},
        headers=_headers(user, _KEY),
    )
    assert reused.status_code == 422
    assert reused.json()["code"] == "IDEMPOTENCY_KEY_REUSED"


async def test_api_139_missing_key_and_unknown_template(
    client: httpx.AsyncClient, user: Any
) -> None:
    missing = await client.post(
        f"{_API}/strategies", json={"title": "x", "content_md": "# x"}, headers=user.headers
    )
    assert missing.status_code == 422
    assert missing.json()["code"] == "VALIDATION_ERROR"

    unknown = await client.post(
        f"{_API}/strategies",
        json={"title": "x", "template_code": "nope_v1"},
        headers=_headers(user, "idem-strategy-unknown"),
    )
    assert unknown.status_code == 422
    assert unknown.json()["code"] == "VALIDATION_ERROR"


async def test_api_139_content_too_large(client: httpx.AsyncClient, user: Any) -> None:
    response = await client.post(
        f"{_API}/strategies",
        json={"title": "大文档", "content_md": "x" * (64 * 1024 + 1)},
        headers=_headers(user, "idem-strategy-large"),
    )
    assert response.status_code == 413
    assert response.json()["code"] == "STRATEGY_DOC_TOO_LARGE"


# ── API-137 特征目录 ─────────────────────────────────────
async def test_api_137_features_catalog(client: httpx.AsyncClient, user: Any) -> None:
    response = await client.get(f"{_API}/features", headers=user.headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["rule_catalog_version"] == "rules@1.0"
    assert len(body["rule_types"]) == 12
    assert {item["rule_id"] for item in body["rule_types"]} == {
        f"R{index:02d}" for index in range(1, 13)
    }
    feature_keys = {item["feature_key"] for item in body["features"]}
    rule_feature_keys = {item["feature_key"] for item in body["rule_types"]}
    # 默认过滤 lookahead（如 R09 exit.mae_pct）；显式 include_lookahead 后全量可校验。
    assert "exit.mae_pct" not in feature_keys
    full = await client.get(f"{_API}/features?include_lookahead=true", headers=user.headers)
    assert full.status_code == 200
    full_keys = {item["feature_key"] for item in full.json()["features"]}
    assert rule_feature_keys <= full_keys
    assert {
        "holding.weight_mv_total",
        "exposure.industry_top1",
        "period.month_max_buy_count",
        "exit.stop_delay_days",
    } <= feature_keys
    assert body["feature_version"] == "features@1.1"


async def test_api_137_unknown_scope_and_admin(
    client: httpx.AsyncClient, user: Any, admin: Any
) -> None:
    bad = await client.get(f"{_API}/features?scope=nope", headers=user.headers)
    assert bad.status_code == 422
    assert bad.json()["code"] == "VALIDATION_ERROR"

    forbidden = await client.get(f"{_API}/features", headers=admin.headers)
    assert forbidden.status_code == 403


# ── API-138/140 列表与详情 ───────────────────────────────
async def test_api_138_list_and_cursor(client: httpx.AsyncClient, user: Any) -> None:
    for index in range(3):
        await client.post(
            f"{_API}/strategies",
            json={"title": f"策略{index}", "content_md": f"# {index}"},
            headers=_headers(user, f"idem-strategy-list-{index}"),
        )
    first = await client.get(f"{_API}/strategies?limit=2", headers=user.headers)
    assert first.status_code == 200
    body = first.json()
    assert len(body["items"]) == 2
    assert body["next_cursor"]

    second = await client.get(
        f"{_API}/strategies?limit=2&cursor={body['next_cursor']}", headers=user.headers
    )
    assert second.status_code == 200
    assert len(second.json()["items"]) == 1

    broken = await client.get(f"{_API}/strategies?cursor=!!!", headers=user.headers)
    assert broken.status_code == 400
    assert broken.json()["code"] == "INVALID_CURSOR"

    filtered = await client.get(f"{_API}/strategies?status=active", headers=user.headers)
    assert filtered.status_code == 200
    assert filtered.json()["items"] == []


async def test_api_140_detail_cross_account_404(
    client: httpx.AsyncClient,
    user: Any,
    account_factory: Any,
) -> None:
    body = await _create(client, user)
    other = await account_factory()
    response = await client.get(f"{_API}/strategies/{body['strategy_id']}", headers=other.headers)
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


async def test_api_140_admin_forbidden(client: httpx.AsyncClient, admin: Any) -> None:
    response = await client.get(f"{_API}/strategies", headers=admin.headers)
    assert response.status_code == 403


# ── API-141 版本与 If-Match ──────────────────────────────
async def test_api_141_new_version_and_history_readonly(
    client: httpx.AsyncClient, user: Any
) -> None:
    body = await _create(client, user)
    strategy_id = body["strategy_id"]

    updated = await client.put(
        f"{_API}/strategies/{strategy_id}",
        json={"content_md": "# 新正文", "change_note": "收紧止损"},
        headers={**user.headers, "If-Match": '"1"'},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["current_version_no"] == 2
    assert updated.json()["version"] == 2

    v1 = await client.get(f"{_API}/strategies/{strategy_id}/versions/1", headers=user.headers)
    assert v1.status_code == 200
    assert "均衡配置" in v1.json()["content_md"]

    versions = await client.get(f"{_API}/strategies/{strategy_id}/versions", headers=user.headers)
    assert versions.status_code == 200
    assert [item["version_no"] for item in versions.json()["items"]] == [2, 1]
    assert "content_md" not in versions.json()["items"][0]

    stale = await client.put(
        f"{_API}/strategies/{strategy_id}",
        json={"content_md": "# 旧版本提交"},
        headers={**user.headers, "If-Match": '"1"'},
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "VERSION_CONFLICT"

    missing = await client.put(
        f"{_API}/strategies/{strategy_id}",
        json={"content_md": "# 缺头"},
        headers=user.headers,
    )
    assert missing.status_code == 422
    assert missing.json()["code"] == "VALIDATION_ERROR"


async def test_api_141_same_content_keeps_version(client: httpx.AsyncClient, user: Any) -> None:
    body = await _create(client, user)
    strategy_id = body["strategy_id"]
    current = await client.get(f"{_API}/strategies/{strategy_id}", headers=user.headers)
    content = current.json()["current_version"]["content_md"]
    response = await client.put(
        f"{_API}/strategies/{strategy_id}",
        json={"content_md": content},
        headers={**user.headers, "If-Match": '"1"'},
    )
    assert response.status_code == 200
    assert response.json()["current_version_no"] == 1
    assert response.json()["version"] == 1


async def test_api_144_corrupt_cursor(client: httpx.AsyncClient, user: Any) -> None:
    body = await _create(client, user)
    response = await client.get(
        f"{_API}/strategies/{body['strategy_id']}/versions?cursor=@@@",
        headers=user.headers,
    )
    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_CURSOR"


# ── API-142/143 激活与归档 ───────────────────────────────
async def test_api_142_activate_requires_confirmed_rule(
    client: httpx.AsyncClient, user: Any
) -> None:
    body = await _create(client, user)
    response = await client.post(
        f"{_API}/strategies/{body['strategy_id']}/activate",
        headers={**_headers(user, "idem-strategy-activate"), "If-Match": '"1"'},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


async def test_api_142_single_active_conflict_and_switch(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    """同一用户只能有一个 active 策略；归档旧策略后才能激活新策略。"""
    first = await _create(client, user, title="策略A", key="idem-strategy-a001")
    await _insert_confirmed_rule(
        owner_engine,
        user_id=user.user_id,
        strategy_id=first["strategy_id"],
        version_id=first["current_version"]["version_id"],
    )
    activated = await _activate(
        client, user, strategy_id=first["strategy_id"], version=1, key="idem-activate-a001"
    )
    assert activated.status_code == 200, activated.text
    assert activated.json()["status"] == "active"

    second = await _create(client, user, title="策略B", key="idem-strategy-b001")
    await _insert_confirmed_rule(
        owner_engine,
        user_id=user.user_id,
        strategy_id=second["strategy_id"],
        version_id=second["current_version"]["version_id"],
    )
    conflict = await _activate(
        client, user, strategy_id=second["strategy_id"], version=1, key="idem-activate-b001"
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["code"] == "STRATEGY_ACTIVE_CONFLICT"

    # DB 部分唯一索引兜底并发/绕过应用层写入。
    with pytest.raises(IntegrityError):
        async with owner_engine.begin() as conn:
            await conn.execute(
                text("update review.strategy_document set status = 'active' where id = :sid"),
                {"sid": uuid.UUID(second["strategy_id"])},
            )

    archived = await client.post(
        f"{_API}/strategies/{first['strategy_id']}/archive",
        headers={**_headers(user, "idem-archive-a001"), "If-Match": '"2"'},
    )
    assert archived.status_code == 200, archived.text
    switched = await _activate(
        client, user, strategy_id=second["strategy_id"], version=1, key="idem-activate-b002"
    )
    assert switched.status_code == 200, switched.text
    assert switched.json()["status"] == "active"


async def test_api_141_active_content_edit_keeps_active(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    """已 active 策略编辑正文后仍保持 active（2026-12-29 口径）。"""
    body = await _create(client, user)
    strategy_id = body["strategy_id"]
    await _insert_confirmed_rule(
        owner_engine,
        user_id=user.user_id,
        strategy_id=strategy_id,
        version_id=body["current_version"]["version_id"],
    )
    activated = await _activate(
        client, user, strategy_id=strategy_id, version=1, key="idem-activate-edit1"
    )
    assert activated.status_code == 200, activated.text

    updated = await client.put(
        f"{_API}/strategies/{strategy_id}",
        json={"content_md": body["current_version"]["content_md"] + "\n- 新增一条"},
        headers={**user.headers, "If-Match": '"2"'},
    )
    assert updated.status_code == 200, updated.text
    payload = updated.json()
    assert payload["status"] == "active"
    assert payload["version"] == 3
    assert payload["current_version_no"] == 2
    new_version_id = payload["current_version"]["version_id"]
    assert any(rule["source_version_id"] == new_version_id for rule in payload["rules"])


async def test_api_141_keep_rules_copies_and_clear_drops(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    """内容变化生成新版本时：默认/keep 复制有效规则；clear 新版本不带规则。"""
    body = await _create(client, user)
    strategy_id = body["strategy_id"]
    old_version_id = body["current_version"]["version_id"]
    await _insert_confirmed_rule(
        owner_engine,
        user_id=user.user_id,
        strategy_id=strategy_id,
        version_id=old_version_id,
    )

    kept = await client.put(
        f"{_API}/strategies/{strategy_id}",
        json={"content_md": "# 新正文 keep"},
        headers={**user.headers, "If-Match": '"1"'},
    )
    assert kept.status_code == 200, kept.text
    kept_payload = kept.json()
    new_version_id = kept_payload["current_version"]["version_id"]
    assert new_version_id != old_version_id
    copied = [rule for rule in kept_payload["rules"] if rule["source_version_id"] == new_version_id]
    assert len(copied) == 1
    assert copied[0]["rule_type"] == "max_single_position_weight"
    assert copied[0]["clause_key"] == "c1"
    assert copied[0]["status"] == "confirmed"
    assert copied[0]["rule_version"] == 1
    assert copied[0]["source_span"] is None
    assert copied[0]["source_quote"] is None
    assert any(rule["source_version_id"] == old_version_id for rule in kept_payload["rules"])

    cleared = await client.put(
        f"{_API}/strategies/{strategy_id}",
        json={"content_md": "# 新正文 clear", "rule_action": "clear"},
        headers={**user.headers, "If-Match": '"2"'},
    )
    assert cleared.status_code == 200, cleared.text
    cleared_payload = cleared.json()
    clear_version_id = cleared_payload["current_version"]["version_id"]
    assert clear_version_id != new_version_id
    assert [
        rule for rule in cleared_payload["rules"] if rule["source_version_id"] == clear_version_id
    ] == []
    # clear 只影响新版本，旧版本规则行保留不可变历史。
    assert any(rule["source_version_id"] == new_version_id for rule in cleared_payload["rules"])

    invalid = await client.put(
        f"{_API}/strategies/{strategy_id}",
        json={"content_md": "# 新正文 invalid", "rule_action": "drop"},
        headers={**user.headers, "If-Match": '"3"'},
    )
    assert invalid.status_code == 422, invalid.text
    assert invalid.json()["code"] == "VALIDATION_ERROR"


async def test_api_142_activate_then_archive_readonly(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    body = await _create(client, user)
    strategy_id = body["strategy_id"]
    await _insert_confirmed_rule(
        owner_engine,
        user_id=user.user_id,
        strategy_id=strategy_id,
        version_id=body["current_version"]["version_id"],
    )
    activated = await client.post(
        f"{_API}/strategies/{strategy_id}/activate",
        headers={**_headers(user, "idem-strategy-activate-ok"), "If-Match": '"1"'},
    )
    assert activated.status_code == 200, activated.text
    assert activated.json()["status"] == "active"
    assert activated.json()["rule_counts"]["confirmed"] == 1

    archived = await client.post(
        f"{_API}/strategies/{strategy_id}/archive",
        headers={**_headers(user, "idem-strategy-archive-ok"), "If-Match": '"2"'},
    )
    assert archived.status_code == 200, archived.text
    assert archived.json()["status"] == "archived"

    readonly = await client.put(
        f"{_API}/strategies/{strategy_id}",
        json={"content_md": "# 归档后编辑"},
        headers={**user.headers, "If-Match": '"3"'},
    )
    assert readonly.status_code == 409
    assert readonly.json()["code"] == "STRATEGY_DOC_ARCHIVED"

    reactivate = await client.post(
        f"{_API}/strategies/{strategy_id}/activate",
        headers={**_headers(user, "idem-strategy-activate-arch"), "If-Match": '"3"'},
    )
    assert reactivate.status_code == 409
    assert reactivate.json()["code"] == "STRATEGY_DOC_ARCHIVED"


async def test_api_142_143_idempotent_replay_200(
    client: httpx.AsyncClient, user: Any, owner_engine: AsyncEngine
) -> None:
    """AC-01：激活/归档同键同体重放返回 200（幂等）。"""
    body = await _create(client, user)
    strategy_id = body["strategy_id"]
    await _insert_confirmed_rule(
        owner_engine,
        user_id=user.user_id,
        strategy_id=strategy_id,
        version_id=body["current_version"]["version_id"],
    )
    activate_key = "idem-strategy-replay-act"
    first = await client.post(
        f"{_API}/strategies/{strategy_id}/activate",
        headers={**_headers(user, activate_key), "If-Match": '"1"'},
    )
    assert first.status_code == 200, first.text
    replay = await client.post(
        f"{_API}/strategies/{strategy_id}/activate",
        headers={**_headers(user, activate_key), "If-Match": '"1"'},
    )
    assert replay.status_code == 200, replay.text
    assert replay.headers.get("Idempotency-Replayed") == "true"
    assert replay.json()["status"] == "active"

    archive_key = "idem-strategy-replay-arc"
    archived = await client.post(
        f"{_API}/strategies/{strategy_id}/archive",
        headers={**_headers(user, archive_key), "If-Match": '"2"'},
    )
    assert archived.status_code == 200, archived.text
    archive_replay = await client.post(
        f"{_API}/strategies/{strategy_id}/archive",
        headers={**_headers(user, archive_key), "If-Match": '"2"'},
    )
    assert archive_replay.status_code == 200, archive_replay.text
    assert archive_replay.headers.get("Idempotency-Replayed") == "true"
    assert archive_replay.json()["status"] == "archived"


async def test_api_145_version_not_found(client: httpx.AsyncClient, user: Any) -> None:
    body = await _create(client, user)
    response = await client.get(
        f"{_API}/strategies/{body['strategy_id']}/versions/99", headers=user.headers
    )
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


# ── AC-01：激活/归档的 If-Match 与跨账号 404 ──────────────
async def test_api_142_143_if_match_missing_and_stale(client: httpx.AsyncClient, user: Any) -> None:
    """AC-01：激活/归档缺 If-Match → 422；旧版本 If-Match → 409。"""
    body = await _create(client, user)
    strategy_id = body["strategy_id"]

    for action, key in (("activate", "idem-strategy-im-act"), ("archive", "idem-strategy-im-arc")):
        missing = await client.post(
            f"{_API}/strategies/{strategy_id}/{action}", headers=_headers(user, key)
        )
        assert missing.status_code == 422, missing.text
        assert missing.json()["code"] == "VALIDATION_ERROR"

        stale = await client.post(
            f"{_API}/strategies/{strategy_id}/{action}",
            headers={**_headers(user, f"{key}-stale"), "If-Match": '"9"'},
        )
        assert stale.status_code == 409, stale.text
        assert stale.json()["code"] == "VERSION_CONFLICT"


async def test_api_142_143_cross_account_404(
    client: httpx.AsyncClient, user: Any, account_factory: Any
) -> None:
    """AC-12：他人文档的详情/版本/激活/归档一律 404（不泄露存在性）。"""
    body = await _create(client, user)
    strategy_id = body["strategy_id"]
    other = await account_factory()

    requests = (
        ("get", f"/strategies/{strategy_id}", None),
        ("get", f"/strategies/{strategy_id}/versions", None),
        ("get", f"/strategies/{strategy_id}/versions/1", None),
        ("post", f"/strategies/{strategy_id}/activate", "idem-strategy-cross-act"),
        ("post", f"/strategies/{strategy_id}/archive", "idem-strategy-cross-arc"),
    )
    for method, path, key in requests:
        headers = other.headers if key is None else _headers(other, key)
        if method == "post":
            headers = {**headers, "If-Match": '"1"'}
            response = await client.post(f"{_API}{path}", headers=headers)
        else:
            response = await client.get(f"{_API}{path}", headers=headers)
        assert response.status_code == 404, (path, response.text)
        assert response.json()["code"] == "NOT_FOUND"
