from __future__ import annotations

import json

import pytest
from stock_contracts.chat.dto import ContextUsage
from stock_contracts.chat.tokens import estimate_json_tokens, estimate_tokens
from stock_delivery.chat.context import ContextBundle, ContextManager

pytestmark = pytest.mark.no_db


class _Repo:
    def __init__(self, messages):
        self.messages = messages
        self.updated = None

    async def list_messages(self, *args, **kwargs):
        return self.messages

    async def update_summary(self, **kwargs):
        self.updated = kwargs


def test_estimate_tokens_counts_cjk_and_ascii() -> None:
    assert estimate_tokens("本月收益 1234.56") > 5
    assert estimate_tokens("hello world") > 0


def test_estimate_json_tokens_is_integer_and_handles_structures() -> None:
    value = {"tool": "performance_metrics", "data": {"win_ratio_pct": "55.00%"}}
    tokens = estimate_json_tokens(value)
    assert isinstance(tokens, int)
    assert tokens > 0
    assert estimate_json_tokens({}) >= 0


async def test_build_keeps_recent_and_truncates(settings) -> None:
    # 预算须大于理解系统提示词（含旗标枚举后 ~2.4K token）才能让压缩收敛，同时小于
    # 初始总量以触发压缩：window 6000 × ratio 0.5 - max_output 100 = 2900。
    settings.llm_context_window_tokens = 6000
    settings.llm_context_compress_ratio = 0.5
    settings.llm_max_output_tokens = 100
    repo = _Repo(
        [
            {"role": "user", "content": "旧问题" * 100, "turn_id": "t1"},
            {"role": "assistant", "content": "旧回答" * 100, "turn_id": "t1"},
            {"role": "user", "content": "新问题", "turn_id": "t2"},
            {"role": "assistant", "content": "新回答", "turn_id": "t2"},
        ]
    )
    manager = ContextManager(repo, settings)  # type: ignore[arg-type]
    bundle = await manager.build(
        "user",
        {"id": "cnv", "summary": "", "focus": {}, "window_turns": 10, "summary_version": 0},
        "现在呢",
        # 2026-12-18 合并调用：system 由调用方渲染传入（真实约 2.4K token 的理解+规划
        # 系统提示词）；这里用等量 CJK 串模拟，压缩判定口径不变。
        system="统" * 2400,
    )
    assert bundle.usage.compressed is True
    assert len(bundle.history) <= 4
    assert bundle.usage.estimated_input_tokens <= manager.input_budget()


async def test_understanding_messages_serializes_focus_as_json(settings) -> None:
    manager = ContextManager(_Repo([]), settings)  # type: ignore[arg-type]
    bundle = ContextBundle(
        summary="",
        focus={"period": "2026-11", "security_code": "", "security_name": None},
        history=[],
        usage=ContextUsage(
            window_turns=10,
            included_turns=0,
            estimated_input_tokens=10,
            summary_version=0,
        ),
    )
    messages = manager.understanding_messages(bundle, "本月有哪些操作", system="测试系统提示")
    focus = next(item for item in messages if item["content"].startswith("当前焦点（JSON）："))
    payload = json.loads(focus["content"].removeprefix("当前焦点（JSON）："))
    assert payload["period"] == "2026-11"
    assert payload["security_code"] == ""
