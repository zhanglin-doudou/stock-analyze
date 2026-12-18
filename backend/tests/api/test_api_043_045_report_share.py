"""API-043/044/045 + API-130 报告分享验收（2026-12-18）。

- API-043：succeeded 且有正文才可分享；201 新建，重复创建 200 返回同一 share。
- API-130：当前活跃链接回显（刷新可用），未分享 `share=null`。
- API-045：撤销 204、重复 204、立即生效；撤销后可再生成新链接。
- API-044：匿名 200 快照（无 user/email/account/turn_id；no-store/noindex）、
  撤销/过期 410、未知 404、超限 429、快照不随报告更新变化。
- 越权：跨租户 404；admin 403。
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
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.models import ChatMessage
from stock_platform.repositories.chat import ChatRepository
from stock_review.repositories.report import ReportRepository

pytestmark = [pytest.mark.api]

_REPORT_CONTENT = "## 本月概览\n分享正文：本期账户运行平稳。\n\n## 附录\n数据来源与口径……"
_TURN_QUESTION = "生成 2026-06 月报"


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
    period: str = "2026-06",
) -> str:
    resp = await client.post(
        f"{api_prefix}/reports",
        json={"type": report_type, "period": period},
        headers={**headers, **_idem()},
    )
    assert resp.status_code == 202, resp.text
    return str(resp.json()["report_id"])


async def _complete_report(
    db: Database, user_id: uuid.UUID, report_id: str, *, content: str = _REPORT_CONTENT
) -> str:
    """把 pending 报告补齐成「succeeded + assistant 正文 + turn」。"""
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
            data_as_of=date(2026, 6, 30),
            finished_at=datetime.now(UTC),
        )
    return turn_id


async def _ready_report(
    client: httpx.AsyncClient, api_prefix: str, user: object, db: Database
) -> str:
    report_id = await _create_report(client, api_prefix, user.headers)  # type: ignore[attr-defined]
    await _complete_report(db, user.user_id, report_id)  # type: ignore[attr-defined]
    return report_id


def _share_body(resp: httpx.Response) -> dict[str, object]:
    body = resp.json()
    assert isinstance(body, dict)
    return body


def _token_from_url(url: str) -> str:
    return url.rsplit("/s/", 1)[1]


async def test_create_share_and_anonymous_read(
    client: httpx.AsyncClient,
    api_prefix: str,
    user: object,
    app_db: Database,
    settings: Settings,
) -> None:
    report_id = await _ready_report(client, api_prefix, user, app_db)
    resp = await client.post(
        f"{api_prefix}/reports/{report_id}/shares",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    assert resp.status_code == 201, resp.text
    share = _share_body(resp)["share"]
    assert isinstance(share, dict)
    assert str(share["share_id"]).startswith("shr_")
    assert str(share["token_prefix"]).startswith("shr_")
    assert share["expires_at"] is None
    url = str(share["url"])
    assert url.startswith(settings.public_web_base_url.rstrip("/") + "/s/shr_")
    token = _token_from_url(url)

    anon = await client.get(f"{api_prefix}/shares/{token}")
    assert anon.status_code == 200, anon.text
    body = anon.json()
    assert body["content"] == _REPORT_CONTENT
    assert body["report"]["type"] == "monthly"
    assert body["report"]["period"] == "2026-06"
    assert body["report"]["data_as_of"] == "2026-06-30"
    assert body["expires_at"] is None
    dumped = str(body)
    for leaked in ("user_id", "email", "account", "turn_id", "report_id"):
        assert leaked not in dumped
    assert anon.headers["Cache-Control"] == "private, no-store"
    assert "noindex" in anon.headers["X-Robots-Tag"]


async def test_create_share_returns_existing(
    client: httpx.AsyncClient, api_prefix: str, user: object, app_db: Database
) -> None:
    report_id = await _ready_report(client, api_prefix, user, app_db)
    first = await client.post(
        f"{api_prefix}/reports/{report_id}/shares",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    assert first.status_code == 201
    again = await client.post(
        f"{api_prefix}/reports/{report_id}/shares",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    assert again.status_code == 200, again.text
    assert _share_body(again)["share"]["share_id"] == _share_body(first)["share"]["share_id"]
    assert _share_body(again)["share"]["url"] == _share_body(first)["share"]["url"]


async def test_report_share_echo(
    client: httpx.AsyncClient, api_prefix: str, user: object, app_db: Database
) -> None:
    report_id = await _ready_report(client, api_prefix, user, app_db)
    empty = await client.get(
        f"{api_prefix}/reports/{report_id}/share",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    assert empty.status_code == 200, empty.text
    assert empty.json()["share"] is None

    created = await client.post(
        f"{api_prefix}/reports/{report_id}/shares",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    url = str(_share_body(created)["share"]["url"])
    echo = await client.get(
        f"{api_prefix}/reports/{report_id}/share",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    assert echo.status_code == 200
    assert echo.json()["share"]["url"] == url

    share_id = str(_share_body(created)["share"]["share_id"])
    revoked = await client.delete(f"{api_prefix}/shares/{share_id}", headers=user.headers)  # type: ignore[attr-defined]
    assert revoked.status_code == 204
    after = await client.get(
        f"{api_prefix}/reports/{report_id}/share",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    assert after.json()["share"] is None


async def test_revoke_is_idempotent_and_allows_regenerate(
    client: httpx.AsyncClient,
    api_prefix: str,
    user: object,
    app_db: Database,
    owner_engine: AsyncEngine,
) -> None:
    report_id = await _ready_report(client, api_prefix, user, app_db)
    created = await client.post(
        f"{api_prefix}/reports/{report_id}/shares",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    share = _share_body(created)["share"]
    share_id = str(share["share_id"])
    old_token = _token_from_url(str(share["url"]))

    assert (
        await client.delete(f"{api_prefix}/shares/{share_id}", headers=user.headers)  # type: ignore[attr-defined]
    ).status_code == 204
    assert (
        await client.delete(f"{api_prefix}/shares/{share_id}", headers=user.headers)  # type: ignore[attr-defined]
    ).status_code == 204
    gone = await client.get(f"{api_prefix}/shares/{old_token}")
    assert gone.status_code == 410
    assert gone.json()["code"] == "SHARE_EXPIRED"

    regenerated = await client.post(
        f"{api_prefix}/reports/{report_id}/shares",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    assert regenerated.status_code == 201, regenerated.text
    new_share = _share_body(regenerated)["share"]
    assert new_share["share_id"] != share_id
    new_token = _token_from_url(str(new_share["url"]))
    assert new_token != old_token
    assert (await client.get(f"{api_prefix}/shares/{old_token}")).status_code == 410
    assert (await client.get(f"{api_prefix}/shares/{new_token}")).status_code == 200

    # 审计：创建 + 撤销都留痕（owner 直查，审计表无 RLS）。
    async with owner_engine.connect() as conn:
        actions = {
            row[0]
            for row in await conn.execute(
                text(
                    "select action from platform.audit_log "
                    "where action in ('report.share.create','report.share.revoke')"
                )
            )
        }
    assert actions == {"report.share.create", "report.share.revoke"}


async def test_cross_tenant_and_admin_denied(
    client: httpx.AsyncClient,
    api_prefix: str,
    user: object,
    admin: object,
    account_factory: object,
    app_db: Database,
) -> None:
    report_id = await _ready_report(client, api_prefix, user, app_db)
    created = await client.post(
        f"{api_prefix}/reports/{report_id}/shares",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    share_id = str(_share_body(created)["share"]["share_id"])

    other = await account_factory(email="share-other@example.com")  # type: ignore[operator]
    assert (
        await client.post(f"{api_prefix}/reports/{report_id}/shares", headers=other.headers)
    ).status_code == 404
    assert (
        await client.get(f"{api_prefix}/reports/{report_id}/share", headers=other.headers)
    ).status_code == 404
    assert (
        await client.delete(f"{api_prefix}/shares/{share_id}", headers=other.headers)
    ).status_code == 404

    assert (
        await client.post(
            f"{api_prefix}/reports/{report_id}/shares",
            headers=admin.headers,  # type: ignore[attr-defined]
        )
    ).status_code == 403
    assert (
        await client.get(
            f"{api_prefix}/reports/{report_id}/share",
            headers=admin.headers,  # type: ignore[attr-defined]
        )
    ).status_code == 403
    assert (
        await client.delete(f"{api_prefix}/shares/{share_id}", headers=admin.headers)  # type: ignore[attr-defined]
    ).status_code == 403


async def test_pending_report_not_ready(
    client: httpx.AsyncClient, api_prefix: str, user: object
) -> None:
    report_id = await _create_report(client, api_prefix, user.headers)  # type: ignore[attr-defined]
    resp = await client.post(
        f"{api_prefix}/reports/{report_id}/shares",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "REPORT_NOT_READY"


async def test_unknown_and_malformed_token(client: httpx.AsyncClient, api_prefix: str) -> None:
    unknown = "shr_" + "A" * 43
    resp = await client.get(f"{api_prefix}/shares/{unknown}")
    assert resp.status_code == 404
    assert resp.json()["code"] == "NOT_FOUND"
    assert resp.headers["Cache-Control"] == "private, no-store"

    malformed = await client.get(f"{api_prefix}/shares/nope")
    assert malformed.status_code == 422
    assert malformed.json()["code"] == "VALIDATION_ERROR"


async def test_snapshot_does_not_follow_report_updates(
    client: httpx.AsyncClient, api_prefix: str, user: object, app_db: Database
) -> None:
    report_id = await _ready_report(client, api_prefix, user, app_db)
    created = await client.post(
        f"{api_prefix}/reports/{report_id}/shares",
        headers=user.headers,  # type: ignore[attr-defined]
    )
    token = _token_from_url(str(_share_body(created)["share"]["url"]))

    async with app_db.tenant_tx(user.user_id) as session:  # type: ignore[attr-defined]
        await session.execute(
            update(ChatMessage)
            .where(ChatMessage.user_id == user.user_id)  # type: ignore[attr-defined]
            .values(content="## 已修改\n新的正文")
        )

    anon = await client.get(f"{api_prefix}/shares/{token}")
    assert anon.status_code == 200
    assert anon.json()["content"] == _REPORT_CONTENT


async def test_anonymous_rate_limited(
    client: httpx.AsyncClient, api_prefix: str, settings: Settings
) -> None:
    token = "shr_" + "B" * 43
    last: httpx.Response | None = None
    for _ in range(settings.report_share_rate_limit + 1):
        last = await client.get(f"{api_prefix}/shares/{token}")
    assert last is not None
    assert last.status_code == 429
    assert last.json()["code"] == "RATE_LIMITED"
    assert int(last.headers["Retry-After"]) >= 1
