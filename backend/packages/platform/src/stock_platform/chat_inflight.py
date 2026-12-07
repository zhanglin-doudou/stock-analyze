"""星星助手每用户在途并发闸门（进程内内存注册表）。

设计见 ``docs/architecture/2026-12-06-chat-stop-and-inflight.md``。

本期为单进程内存实现：同一 API 副本内保证每用户同时只有 ``CHAT_MAX_INFLIGHT`` 个
在途 turn；生产多副本时退化为「副本内 1 在途」，跨副本强一致留待后续（DB 计数表）。

所有变更方法都在同一把 ``asyncio.Lock`` 下，保证 acquire/release 的原子性。
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field


@dataclass
class _InflightEntry:
    user_id: uuid.UUID
    turn_id: str
    task: asyncio.Task[object] | None = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    cancelled: bool = False


class ChatInflightRegistry:
    """进程级单例：登记运行中的 turn，支持按 user 限流与按 turn 取消。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._by_user: dict[uuid.UUID, set[str]] = {}
        self._by_turn: dict[str, _InflightEntry] = {}

    async def acquire(self, user_id: uuid.UUID, turn_id: str, max_inflight: int) -> bool:
        """尝试占用一个在途槽；超限返回 False。调用方负责在结束时 release。"""
        async with self._lock:
            cur = self._by_user.setdefault(user_id, set())
            if len(cur) >= max_inflight:
                return False
            cur.add(turn_id)
            self._by_turn[turn_id] = _InflightEntry(user_id=user_id, turn_id=turn_id)
            return True

    def register_task(self, turn_id: str, task: asyncio.Task[object]) -> None:
        """绑定后台执行 task（SSE 模式）；stop 时会 task.cancel() 加速中断。"""
        entry = self._by_turn.get(turn_id)
        if entry is not None:
            entry.task = task

    def cancel_event(self, turn_id: str) -> asyncio.Event | None:
        """取该 turn 的取消事件（传给 runtime，节点边界协作式检查）。"""
        entry = self._by_turn.get(turn_id)
        return entry.cancel_event if entry is not None else None

    async def request_cancel(self, turn_id: str, user_id: uuid.UUID) -> bool:
        """取消本用户的在途 turn。成功取消返回 True；不在途/非本用户/已取消返回 False（幂等）。"""
        async with self._lock:
            entry = self._by_turn.get(turn_id)
            if entry is None or entry.user_id != user_id:
                return False
            if entry.cancelled:
                return False
            entry.cancelled = True
            entry.cancel_event.set()
            if entry.task is not None and not entry.task.done():
                entry.task.cancel()
            return True

    async def release(self, user_id: uuid.UUID, turn_id: str) -> None:
        """释放在途槽（完成/停止/异常都必须调用，防槽泄漏）。"""
        async with self._lock:
            self._by_turn.pop(turn_id, None)
            cur = self._by_user.get(user_id)
            if cur is not None:
                cur.discard(turn_id)
                if not cur:
                    self._by_user.pop(user_id, None)

    async def mark_paused(self, user_id: uuid.UUID, turn_id: str) -> None:
        """暂停：释放该轮的在途配额（paused 不占 CHAT_MAX_INFLIGHT）；幂等。

        恢复时调用方需重新 ``acquire``。真正的取消由 ``request_cancel`` 完成，
        本方法只保证配额不被暂停轮次长期占用。
        """
        await self.release(user_id, turn_id)
