"""ChatInflightRegistry 单测：在途计数、归属校验、取消幂等与任务中断。"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from stock_platform.chat_inflight import ChatInflightRegistry


async def test_acquire_release_and_overflow() -> None:
    reg = ChatInflightRegistry()
    uid = uuid.uuid4()
    assert await reg.acquire(uid, "trn_1", max_inflight=1) is True
    assert await reg.acquire(uid, "trn_2", max_inflight=1) is False
    await reg.release(uid, "trn_1")
    assert await reg.acquire(uid, "trn_2", max_inflight=1) is True


async def test_acquire_isolated_per_user() -> None:
    reg = ChatInflightRegistry()
    a, b = uuid.uuid4(), uuid.uuid4()
    assert await reg.acquire(a, "trn_a1", 1) is True
    assert await reg.acquire(a, "trn_a2", 1) is False
    assert await reg.acquire(b, "trn_b1", 1) is True
    assert reg.cancel_event("trn_a1") is not None
    assert reg.cancel_event("trn_missing") is None


async def test_request_cancel_unknown_or_wrong_user_returns_false() -> None:
    reg = ChatInflightRegistry()
    uid = uuid.uuid4()
    # 不存在 → False（不泄露）
    assert await reg.request_cancel("trn_x", uid) is False
    await reg.acquire(uid, "trn_1", 1)
    # 非本人 → False（不泄露）
    assert await reg.request_cancel("trn_1", uuid.uuid4()) is False
    # 本人 → True 并置位事件
    assert await reg.request_cancel("trn_1", uid) is True
    assert reg.cancel_event("trn_1").is_set() is True
    # 幂等：重复取消 → False
    assert await reg.request_cancel("trn_1", uid) is False


async def test_request_cancel_interrupts_registered_task() -> None:
    reg = ChatInflightRegistry()
    uid = uuid.uuid4()
    await reg.acquire(uid, "trn_1", 1)

    started = asyncio.Event()

    async def worker() -> None:
        started.set()
        await asyncio.Event().wait()  # 永不置位，模拟在途 LLM/工具调用

    task = asyncio.create_task(worker())
    reg.register_task("trn_1", task)
    await started.wait()

    assert await reg.request_cancel("trn_1", uid) is True
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.cancelled() is True


async def test_release_clears_slot_and_event() -> None:
    reg = ChatInflightRegistry()
    uid = uuid.uuid4()
    await reg.acquire(uid, "trn_1", 1)
    await reg.release(uid, "trn_1")
    assert reg.cancel_event("trn_1") is None
    # 释放后同 turn 再取消 → False
    assert await reg.request_cancel("trn_1", uid) is False
    # 槽位已释放，可重新 acquire
    assert await reg.acquire(uid, "trn_1", 1) is True
