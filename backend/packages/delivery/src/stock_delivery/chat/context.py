"""上下文窗口、token 预算与压缩（10 轮 / 200K*80%）。"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from stock_contracts.chat.catalog import MetricCatalogEntry, render_metric_catalog
from stock_contracts.chat.dto import ContextUsage
from stock_platform.config import Settings
from stock_platform.repositories.chat import ChatRepository

from .prompts import UNDERSTANDING_SYSTEM_V2, question_mentions_metric


def estimate_tokens(text: str) -> int:
    """粗略估算 token 数（整数近似，仅用于预算与 trace 可观测性）。

    口径（不引入 float）：
    - CJK 字符（`\u4e00`–`\u9fff`）按 1 token/字；
    - 其余字符按 3.5 字/token，整数近似为 `ceil(n * 2 / 7)`；
    - 合计后加 10% 安全系数（`ceil(raw * 11 / 10)`）与固定 8 token 开销。

    结果不是供应商计费口径，不得用于对账或校验。
    """
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    ascii_count = max(0, len(text) - cjk)
    ascii_tokens = (ascii_count * 2 + 6) // 7
    raw = cjk + ascii_tokens
    return (raw * 11 + 9) // 10 + 8


def estimate_json_tokens(value: Any) -> int:
    """把结构化值序列化为 JSON 后按 `estimate_tokens` 估算 token 数。"""
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(value)
    return estimate_tokens(text)


@dataclass(slots=True)
class ContextBundle:
    summary: str
    focus: Mapping[str, Any]
    history: list[dict[str, str]]
    usage: ContextUsage


class ContextManager:
    def __init__(
        self,
        repo: ChatRepository,
        settings: Settings,
        *,
        metric_catalog: Sequence[MetricCatalogEntry] = (),
    ) -> None:
        self.repo = repo
        self.settings = settings
        self.metric_catalog = tuple(metric_catalog)

    def input_budget(self) -> int:
        window = self.settings.llm_context_window_tokens
        ratio = self.settings.llm_context_compress_ratio
        return max(1, int(window * ratio) - self.settings.llm_max_output_tokens)

    async def build(
        self,
        user_id: Any,
        conversation: Mapping[str, Any],
        question: str,
        *,
        window_turns: int | None = None,
        compressor: Callable[[str, Sequence[dict[str, str]]], Awaitable[str]] | None = None,
        exclude_message_id: str | None = None,
    ) -> ContextBundle:
        turns = max(
            1,
            int(
                window_turns or conversation.get("window_turns") or self.settings.llm_history_turns
            ),
        )
        messages = await self.repo.list_messages(
            user_id,
            str(conversation["id"]),
            limit=turns * 2,
        )
        if exclude_message_id:
            messages = [item for item in messages if str(item.get("id")) != exclude_message_id]
        history = [
            {"role": str(item["role"]), "content": str(item["content"] or "")} for item in messages
        ]
        summary = str(conversation.get("summary") or "")
        usage = self._usage(conversation, history, question, summary)
        compressed = False
        steps: list[str] = []

        # 1) 超预算先丢弃最旧消息，保留至少最近 2 轮。
        if usage.estimated_input_tokens > self.input_budget():
            compressed = True
            steps.append("drop_oldest_messages")
            keep = max(4, len(history) // 2)
            history = history[-keep:]
            usage = self._usage(conversation, history, question, summary)
            if usage.estimated_input_tokens > self.input_budget():
                steps.append("truncate_message_text")
                history = [{**item, "content": item["content"][:8000]} for item in history]
                usage = self._usage(conversation, history, question, summary)

        # 2) 仍超预算且有压缩器：把最旧的一半压成摘要（由 runtime 注入 LLM 调用）。
        if (
            usage.estimated_input_tokens > self.input_budget()
            and compressor is not None
            and history
        ):
            steps.append("summarize_oldest")
            half = max(1, len(history) // 2)
            old, history = history[:half], history[half:]
            try:
                new_summary = await compressor(summary, old)
            except Exception:
                steps.append("compression_fallback")
                new_summary = _deterministic_summary(summary, old)
            summary = new_summary
            compressed = True
            usage = self._usage(conversation, history, question, summary)
            await self.repo.update_summary(
                user_id=user_id,
                summary=summary,
                summary_tokens=estimate_tokens(summary),
                summary_message_id=None,
                summary_version=int(conversation.get("summary_version") or 0) + 1,
            )

        # 3) 硬截断兜底：保留最近 2 条 + 摘要，并按预算裁剪单条文本。
        if usage.estimated_input_tokens > self.input_budget():
            steps.append("hard_truncate")
            history = history[-2:]
            per_message = max(
                80, (self.input_budget() - estimate_tokens(summary) - 100) // max(1, len(history))
            )
            history = [{**item, "content": item["content"][:per_message]} for item in history]
            usage = self._usage(conversation, history, question, summary)
            compressed = True

        usage = ContextUsage(
            window_turns=turns,
            included_turns=len(history),
            estimated_input_tokens=usage.estimated_input_tokens,
            compressed=compressed,
            context_truncated="hard_truncate" in steps,
            summary_version=int(conversation.get("summary_version") or 0),
            compression_steps=tuple(steps),
        )
        raw_focus = dict(conversation.get("focus") or {})
        focus = {key: value for key, value in raw_focus.items() if value not in (None, "", [], {})}
        if focus.get("security_name") in {"本月", "这个月", "上个月", "今年"} and not focus.get(
            "security_code"
        ):
            focus.pop("security_name", None)
        return ContextBundle(
            summary=summary,
            focus=focus,
            history=history,
            usage=usage,
        )

    def understanding_messages(self, bundle: ContextBundle, question: str) -> list[dict[str, str]]:
        messages = [{"role": "system", "content": UNDERSTANDING_SYSTEM_V2}]
        # 仅问题涉指标时注入 metric catalog（设计 §4.4，省 token）
        if self.metric_catalog and question_mentions_metric(question):
            metric_block = render_metric_catalog(self.metric_catalog)
            if metric_block:
                messages.append({"role": "system", "content": metric_block})
        if bundle.summary:
            messages.append({"role": "system", "content": f"对话摘要：{bundle.summary}"})
        if bundle.focus:
            messages.append(
                {
                    "role": "system",
                    "content": "当前焦点（JSON）："
                    + json.dumps(bundle.focus, ensure_ascii=False, sort_keys=True),
                }
            )
        messages.extend(bundle.history)
        messages.append({"role": "user", "content": question})
        return messages

    def _usage(
        self,
        conversation: Mapping[str, Any],
        history: Sequence[dict[str, str]],
        question: str,
        summary: str,
    ) -> ContextUsage:
        metric_block = (
            render_metric_catalog(self.metric_catalog)
            if self.metric_catalog and question_mentions_metric(question)
            else ""
        )
        text = "\n".join(
            [UNDERSTANDING_SYSTEM_V2, metric_block, summary, question]
            + [item["content"] for item in history]
        )
        return ContextUsage(
            window_turns=int(conversation.get("window_turns") or self.settings.llm_history_turns),
            included_turns=len(history),
            estimated_input_tokens=estimate_tokens(text),
            summary_version=int(conversation.get("summary_version") or 0),
        )


def _deterministic_summary(old_summary: str, old: Sequence[dict[str, str]]) -> str:
    """压缩器不可用时的保守摘要：保留最近用户问题与助手结论。"""
    lines = [old_summary] if old_summary else []
    for item in old:
        content = item["content"].strip().replace("\n", " ")
        if not content:
            continue
        prefix = "用户" if item["role"] == "user" else "助手"
        lines.append(f"{prefix}：{content[:200]}")
    return "\n".join(lines)[-2000:]
