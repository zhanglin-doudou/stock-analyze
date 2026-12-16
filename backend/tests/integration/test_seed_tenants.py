"""seed-tenants 真库冒烟：账号 / 账单批次 / 流水 / 回合一次跑通。

回归点：CLI 把 `enqueue` 与 `commit_batch` 放在同一个未提交事务里。若 commit_batch
仍走 `progress_committed`（另开连接写 job_event），新连接读不到未提交的 job 与
`queued` 事件，会用 seq=1 插入并撞 `uq_job_event_seq`，随后等待主事务，形成跨连接
自等待。本用例直接用真实库跑 `_seed`，覆盖该路径。
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from stock_api.cli import DEMO_ACCOUNTS, DEMO_CLOCK, _seed
from stock_contracts.clock import FrozenClock
from stock_platform.config import Settings
from stock_platform.db import Database

pytestmark = [pytest.mark.integration]

SEED_EMAILS = [account[0] for account in DEMO_ACCOUNTS]
SEED_DATA_EMAILS = [account[0] for account in DEMO_ACCOUNTS if account[3] is not None]


async def test_seed_tenants_end_to_end(settings: Settings, owner_engine: AsyncEngine) -> None:
    db = Database(settings, role="app")
    try:
        rc = await asyncio.wait_for(
            _seed(db, FrozenClock(DEMO_CLOCK), market_bill=False), timeout=180
        )
    finally:
        await db.dispose()
    assert rc == 0

    async with owner_engine.connect() as conn:
        accounts = await conn.scalar(
            text("select count(*) from platform.user where email = any(:emails)"),
            {"emails": SEED_EMAILS},
        )
        assert int(accounts or 0) == len(SEED_EMAILS)

        batches = await conn.scalar(
            text(
                "select count(*) from ledger.import_batch b "
                "join platform.user u on u.id = b.user_id "
                "where u.email = any(:emails) and b.status = 'succeeded'"
            ),
            {"emails": SEED_DATA_EMAILS},
        )
        assert int(batches or 0) == len(SEED_DATA_EMAILS)

        trades = await conn.scalar(
            text(
                "select count(*) from ledger.trade t "
                "join platform.user u on u.id = t.user_id "
                "where u.email = any(:emails) and t.deleted_at is null"
            ),
            {"emails": SEED_DATA_EMAILS},
        )
        assert int(trades or 0) > 0

        rounds = await conn.scalar(
            text(
                'select count(*) from review."round" r '
                "join platform.user u on u.id = r.user_id "
                "where u.email = any(:emails)"
            ),
            {"emails": SEED_DATA_EMAILS},
        )
        assert int(rounds or 0) > 0
