"""`load_report` 工具读薄表 → assistant 消息（DB 集成，TR-6.x）。"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker
from stock_contracts.chat.enums import ChatStatus
from stock_contracts.clock import FrozenClock
from stock_platform.repositories.chat import ChatRepository
from stock_review.application.chat import reports
from stock_review.application.chat._common import ToolContext
from stock_review.repositories.report import ReportRepository

pytestmark = [pytest.mark.integration]


async def _user(engine, email: str) -> uuid.UUID:
    uid = uuid.uuid4()
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into platform.user (id, email, password_hash, role, status) "
                "values (:id, :email, 'hash', 'user', 'active')"
            ),
            {"id": uid, "email": email},
        )
    return uid


def _ctx(session, uid: uuid.UUID, settings) -> ToolContext:
    return ToolContext(
        session=session,
        user_id=uid,
        clock=FrozenClock("2026-12-13T00:00:00+00:00"),
        market_data=None,  # type: ignore[arg-type]
        sector_data=None,  # type: ignore[arg-type]
        settings=settings,
    )


async def _seed_report(engine, uid: uuid.UUID) -> str:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        chat = ChatRepository(session)
        conversation, _ = await chat.get_or_create_conversation(uid, kind="report")
        turn = await chat.create_turn(
            user_id=uid, conversation_id=conversation["id"], question="生成 2026-11 月报"
        )
        await chat.append_message(
            user_id=uid,
            conversation_id=conversation["id"],
            turn_id=turn["id"],
            role="assistant",
            content="# 2026-11 月报\n\n本月收益 1.23%。",
        )
        repo = ReportRepository(session)
        await repo.create_pending(
            user_id=uid,
            report_id="rpt_load_1",
            conversation_id=conversation["id"],
            report_type="monthly",
            period="2026-11",
            trigger="manual",
            skill_hash="sha256:abc",
        )
        await repo.bind_turn(uid, "rpt_load_1", turn["id"])
        await repo.mark_succeeded(
            uid,
            "rpt_load_1",
            data_as_of=date(2026, 11, 28),
            finished_at=datetime(2026, 12, 1, tzinfo=UTC),
        )
        await session.commit()
        return turn["id"]


async def test_load_report_returns_latest_succeeded(owner_engine, settings) -> None:
    uid = await _user(owner_engine, "load-report-ok@example.test")
    turn_id = await _seed_report(owner_engine, uid)
    factory = async_sessionmaker(owner_engine, expire_on_commit=False)
    async with factory() as session:
        result = await reports.run(
            _ctx(session, uid, settings),
            {"type": "monthly", "period": "last_month"},
            prefix="c1_",
        )
    assert result.status is ChatStatus.OK
    assert result.data["found"] is True
    assert result.data["period"] == "2026-11"
    assert result.data["turn_id"] == turn_id
    assert result.data["skill_hash"] == "sha256:abc"
    assert "2026-11 月报" in result.data["content"]
    assert result.citations and result.citations[0].value_display == "2026-11"


async def test_load_report_not_found(owner_engine, settings) -> None:
    uid = await _user(owner_engine, "load-report-miss@example.test")
    factory = async_sessionmaker(owner_engine, expire_on_commit=False)
    async with factory() as session:
        missing = await reports.run(
            _ctx(session, uid, settings),
            {"type": "monthly", "period": "2025-01"},
            prefix="c1_",
        )
        invalid = await reports.run(
            _ctx(session, uid, settings),
            {"type": "monthly", "period": "bogus"},
            prefix="c2_",
        )
    assert missing.status is ChatStatus.OK
    assert missing.data["found"] is False
    assert missing.data["reason"] == "not_found"
    assert invalid.data["found"] is False
    assert invalid.data["reason"] == "invalid_period"
