"""星星助手 LangGraph Postgres checkpointer 单例（暂停/恢复 + 澄清挂起）。

设计见 ``docs/architecture/2026-12-07-chat-pause-resume-checkpointer-design.md``。

- 仅 ``CHAT_CHECKPOINTER_ENABLED=true`` 时创建；关闭时本模块不 import langgraph/psycopg。
- 懒启动：首次使用时 ``ensure_started()`` 建连接池 + ``saver.setup()`` 建表并幂等开启；
  lifespan 启动期也会主动调用一次做 fail-fast。
- 使用独立 psycopg 连接池（与运行时的 asyncpg 池并行，互不共享连接）。
"""

from __future__ import annotations

import asyncio
from typing import Any

from stock_platform.config import Settings
from stock_platform.obs import get_logger

log = get_logger("stock_platform.chat_checkpointer")


class ChatCheckpointer:
    """AsyncPostgresSaver 的进程级单例封装（懒启动 + 幂等关闭）。"""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._pool: Any = None
        self._saver: Any = None
        self._lock = asyncio.Lock()
        self._started = False

    @property
    def saver(self) -> Any:
        """已启动的 AsyncPostgresSaver；未启动返回 None。"""
        return self._saver

    @property
    def started(self) -> bool:
        return self._started

    async def ensure_started(self) -> Any:
        """幂等启动：建池 → setup 建表 → 返回 saver。并发调用共用同一把锁。"""
        if self._started:
            return self._saver
        async with self._lock:
            if self._started:
                return self._saver  # type: ignore[unreachable]
            # 懒 import：关闭 checkpointer 的部署不加载 langgraph/psycopg。
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
            from psycopg_pool import AsyncConnectionPool

            pool = AsyncConnectionPool(
                self._dsn,
                max_size=4,
                open=False,
                kwargs={"autocommit": True, "prepare_threshold": 0},
            )
            await pool.open()
            try:
                saver = AsyncPostgresSaver(pool)  # type: ignore[arg-type]
                await saver.setup()
            except Exception:
                await pool.close()
                raise
            self._pool = pool
            self._saver = saver
            self._started = True
            log.info("chat.checkpointer.started")
            return saver

    async def stop(self) -> None:
        """关闭连接池（进程退出）；幂等。"""
        async with self._lock:
            if not self._started:
                return
            pool = self._pool
            self._pool = None
            self._saver = None
            self._started = False
        if pool is not None:
            await pool.close()
            log.info("chat.checkpointer.stopped")

    async def gc(self, ttl_days: int) -> int:
        """清理超过 TTL 的 checkpoint（启动期 best-effort 调用）。

        - 过期仍在 ``paused`` / ``awaiting_input`` 的 turn → 结束为 ``abort``；
        - 创建超过 TTL 的 turn → 删除对应 ``thread_id`` 的 checkpoint 链。
        使用 checkpointer 自己的 owner 连接（checkpoint 表与 GC 均不受 RLS 约束）。
        """
        saver = await self.ensure_started()
        pool = self._pool
        if pool is None:
            return 0
        async with pool.connection() as conn:
            cur = await conn.execute(
                "SELECT id FROM platform.chat_turn "
                "WHERE status IN ('paused', 'awaiting_input') "
                "AND updated_at < now() - make_interval(days => %s)",
                (ttl_days,),
            )
            stale = [str(row[0]) for row in await cur.fetchall()]
            if stale:
                await conn.execute(
                    "UPDATE platform.chat_turn "
                    "SET status = 'abort', pending_prompt = NULL, updated_at = now() "
                    "WHERE id = ANY(%s)",
                    (stale,),
                )
            cur = await conn.execute(
                "SELECT id FROM platform.chat_turn "
                "WHERE created_at < now() - make_interval(days => %s)",
                (ttl_days,),
            )
            expired = [str(row[0]) for row in await cur.fetchall()]
        for thread_id in expired:
            await saver.adelete_thread(thread_id)
        if expired:
            log.info("chat.checkpointer.gc", removed=len(expired), aborted=len(stale))
        return len(expired)


def create_chat_checkpointer(settings: Settings) -> ChatCheckpointer | None:
    """按开关创建 checkpointer（未启用返回 None，调用方保持旧路径）。"""
    if not settings.chat_checkpointer_enabled:
        return None
    return ChatCheckpointer(settings.checkpointer_dsn())
