"""人物画像 LLM 短评生成器（2026-12-28 画像重构设计 §3.3/§3.5/§4.1）。

边界：
- 只依赖 contracts / platform / 同包 chat（校验与 provider 错误），**不依赖 stock_review**；
- 不写 `chat_llm_call` 表、不落库；仅返回状态与元数据，日志只记元数据（无正文/提示词）；
- 失败一律转换为 `unavailable` + 白名单 `reason_code`，不向调用方抛出。
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol

from stock_contracts.chat.dto import LlmResult
from stock_contracts.chat.enums import DegradeReason
from stock_contracts.prompts import (
    PERSONA_COMMENT_DEFAULT_USER_PROMPT,
    PERSONA_COMMENT_MAX_CHARS,
    PERSONA_COMMENT_PROMPT_VERSION,
    PERSONA_COMMENT_SYSTEM_PROMPT,
    PERSONA_COMMENT_USER_MESSAGE_MAX_CHARS,
    PERSONA_EVIDENCE_BLOCK_MAX_CHARS,
    compute_prompt_hash,
)
from stock_contracts.strategy_persona import DIMENSION_LABELS, classify_persona_period
from stock_platform.config import Settings
from stock_platform.obs import get_logger

from stock_delivery.chat.provider import LlmError
from stock_delivery.chat.validator import sanitize, validate

log = get_logger("stock_delivery.strategy.persona_comment")

CommentStatus = Literal["ok", "unavailable"]

#: reason_code 白名单（设计 §3.4）。
REASON_CODES: frozenset[str] = frozenset(
    {
        "LLM_DISABLED",
        "LLM_NOT_CONFIGURED",
        "LLM_UNAVAILABLE",
        "LLM_TIMEOUT",
        "LLM_RATE_LIMITED",
        "LLM_AUTH_FAILED",
        "LLM_BAD_RESPONSE",
        "LLM_CONTENT_FILTER",
        "VALIDATION_FAILED",
    }
)

_DEGRADE_TO_REASON: dict[DegradeReason, str] = {
    DegradeReason.LLM_NOT_CONFIGURED: "LLM_NOT_CONFIGURED",
    DegradeReason.LLM_TIMEOUT: "LLM_TIMEOUT",
    DegradeReason.LLM_RATE_LIMITED: "LLM_RATE_LIMITED",
    DegradeReason.LLM_AUTH_FAILED: "LLM_AUTH_FAILED",
    DegradeReason.LLM_BAD_RESPONSE: "LLM_BAD_RESPONSE",
    DegradeReason.LLM_CONTENT_FILTER: "LLM_CONTENT_FILTER",
    DegradeReason.LLM_UNAVAILABLE: "LLM_UNAVAILABLE",
}

#: 建议/指令（只匹配组合，不裸词封禁中性标签）。
_ADVICE_RE = re.compile(
    r"建议(?:买入|卖出|加仓|减仓|清仓|止损|止盈|换股|抄底|追涨)"
    r"|(?:应该|必须|需要)(?:买入|卖出|加仓|减仓)"
    r"|目标价|全仓|梭哈"
)
#: 预测/承诺。
_FORECAST_RE = re.compile(r"必涨|必跌|稳赚|保证收益|大概率上涨|明天会涨|胜率")
#: 人格/能力评价。
_PERSONA_JUDGE_RE = re.compile(r"优秀|很差|韭菜|赌徒|纪律差|能力差|能力不行|最佳风格|最强风格")
#: Markdown 标题/列表前缀（行首）。
_MARKDOWN_PREFIX_RE = re.compile(r"^(?:#{1,6} |\s*[-*+]\s+|\s*\d+\.\s+)", re.MULTILINE)
_UNRESOLVED_PLACEHOLDER_RE = re.compile(r"\{\{[^{}]*\}\}")


class _LlmPort(Protocol):
    async def complete_messages(
        self,
        *,
        purpose: str,
        messages: Sequence[Mapping[str, str]],
        max_tokens: int,
        json_mode: bool = True,
    ) -> LlmResult: ...


@dataclass(frozen=True, slots=True)
class PersonaCommentResult:
    status: CommentStatus
    text: str | None = None
    reason_code: str | None = None
    prompt_hash: str | None = None
    prompt_version: str = PERSONA_COMMENT_PROMPT_VERSION
    provider: str | None = None
    model: str | None = None

    def __post_init__(self) -> None:
        if self.status == "ok":
            if not self.text or self.reason_code is not None:
                raise ValueError("ok 结果必须有 text 且 reason_code 为空")
        else:
            if self.text is not None or self.reason_code not in REASON_CODES:
                raise ValueError("unavailable 结果必须 text 为空且 reason_code 在白名单内")


def validate_persona_comment(
    raw: str, *, allow_tokens: Iterable[str] = ()
) -> tuple[bool, str | None]:
    """输出校验（设计 §3.5）：返回 `(ok, fail_code)`；失败统一外部映射 VALIDATION_FAILED。"""
    cleaned = sanitize(raw).strip()
    if not 1 <= len(cleaned) <= PERSONA_COMMENT_MAX_CHARS:
        return False, "length"
    if _MARKDOWN_PREFIX_RE.search(cleaned):
        return False, "markdown"
    if _ADVICE_RE.search(cleaned):
        return False, "advice"
    if _FORECAST_RE.search(cleaned):
        return False, "forecast"
    if _PERSONA_JUDGE_RE.search(cleaned):
        return False, "persona_judge"
    result = validate(
        answer=cleaned,
        claims=(),
        citations=(),
        allow_tokens=allow_tokens,
        check_citations=False,
    )
    if not result.ok:
        return False, ";".join(result.errors) or "validation"
    return True, None


def _period_label(period_start: date, period_end: date) -> str:
    kind = classify_persona_period(period_start, period_end)
    if kind == "year":
        return f"{period_start.year} 年度（{period_start.isoformat()} ~ {period_end.isoformat()}）"
    if kind == "half":
        half = "上半年" if period_start.month == 1 else "下半年"
        return (
            f"{period_start.year} 年{half}（{period_start.isoformat()} ~ {period_end.isoformat()}）"
        )
    return f"自定义期间（{period_start.isoformat()} ~ {period_end.isoformat()}）"


def _sample_text(snapshot: Mapping[str, Any]) -> str:
    sample = dict(snapshot.get("sample") or {})
    dimensions = dict(snapshot.get("dimensions") or {})
    ok_count = sum(
        1 for dim in dimensions.values() if isinstance(dim, Mapping) and dim.get("status") == "ok"
    )
    return (
        f"交易日 {sample.get('days', 0)}；买入 {sample.get('entries', 0)}；"
        f"清仓 {sample.get('exits', 0)}；回合 {sample.get('rounds', 0)}；"
        f"旗标 {sample.get('flags', 0)}；规则可判定 {sample.get('rule_M', 0)}；"
        f"规则数据覆盖 {sample.get('rule_data_coverage', 0)}%；"
        f"可判定维度 {ok_count}/{len(dimensions)}；状态 {snapshot.get('status', '')}"
    )


def _tags_text(snapshot: Mapping[str, Any]) -> str:
    dimensions = dict(snapshot.get("dimensions") or {})
    parts: list[str] = []
    for key, dim in dimensions.items():
        if not isinstance(dim, Mapping):
            continue
        label = DIMENSION_LABELS.get(key, str(dim.get("label") or key))
        sample = dict(dim.get("sample") or {})
        n = sample.get("n", 0)
        main = dim.get("main_tag")
        if isinstance(main, Mapping):
            labels = [str(main.get("label") or main.get("code") or "")]
            for aux in dim.get("aux_tags") or []:
                if isinstance(aux, Mapping):
                    labels.append(str(aux.get("label") or aux.get("code") or ""))
            parts.append(f"{label}={'、'.join(item for item in labels if item)}（样本数{n}）")
        else:
            minimum = sample.get("min", 0)
            parts.append(f"{label}=样本不足（样本数{n}，不足{minimum}）")
    return "；".join(parts) if parts else "无"


def _evidence_text(snapshot: Mapping[str, Any]) -> str:
    dimensions = dict(snapshot.get("dimensions") or {})
    blocks: list[str] = []
    for key, dim in dimensions.items():
        if not isinstance(dim, Mapping):
            continue
        evidence = dim.get("evidence") or {}
        if not isinstance(evidence, Mapping) or not evidence:
            continue
        label = DIMENSION_LABELS.get(key, str(dim.get("label") or key))
        pairs = [
            f"{name}={value}"
            for name, value in evidence.items()
            if value is not None and not isinstance(value, (dict, list))
        ]
        block = f"{label}: " + "，".join(pairs)
        if len(block) > PERSONA_EVIDENCE_BLOCK_MAX_CHARS:
            block = block[:PERSONA_EVIDENCE_BLOCK_MAX_CHARS] + "…"
        blocks.append(block)
    return "\n".join(blocks) if blocks else "无"


def _missing_text(snapshot: Mapping[str, Any]) -> str:
    missing = list(snapshot.get("missing") or [])
    if not missing:
        return "无"
    parts: list[str] = []
    for item in missing:
        if isinstance(item, Mapping):
            code = str(item.get("code") or "")
            dimension = item.get("dimension")
            parts.append(f"{code}({dimension})" if dimension else code)
        else:
            parts.append(str(item))
    return "；".join(parts) if parts else "无"


def _decimal_forms(value: int) -> set[str]:
    """标度整数及其常见归一形式（/1e8、百分比、四舍五入）。"""
    forms = {str(value), str(abs(value))}
    try:
        scaled = Decimal(value) / Decimal(100_000_000)
    except InvalidOperation:  # pragma: no cover - 整数不会触发
        return forms
    for digits in (0, 1, 2, 4, 6):
        forms.add(format(scaled, f".{digits}f").rstrip("0").rstrip(".") or "0")
        forms.add(format(scaled * 100, f".{digits}f").rstrip("0").rstrip(".") or "0")
    return {item for item in forms if item not in ("", "-")}


def _collect_numbers(snapshot: Mapping[str, Any]) -> set[str]:
    tokens: set[str] = set()

    def add(value: Any) -> None:
        if isinstance(value, bool):
            return
        if isinstance(value, int):
            tokens.update(_decimal_forms(value))
            tokens.add(str(abs(value)))
        elif isinstance(value, str):
            for match in re.findall(r"-?\d[\d,]*(?:\.\d+)?%?", value):
                tokens.add(match)
                tokens.add(match.replace(",", "").removesuffix("%"))

    sample = dict(snapshot.get("sample") or {})
    for key, value in sample.items():
        if not str(key).startswith("_"):
            add(value)
    dimensions = dict(snapshot.get("dimensions") or {})
    ok_count = sum(
        1 for dim in dimensions.values() if isinstance(dim, Mapping) and dim.get("status") == "ok"
    )
    add(ok_count)
    add(len(dimensions))
    for dim in dimensions.values():
        if not isinstance(dim, Mapping):
            continue
        dim_sample = dict(dim.get("sample") or {})
        add(dim_sample.get("n"))
        add(dim_sample.get("min"))
        evidence = dim.get("evidence") or {}
        if isinstance(evidence, Mapping):
            for value in evidence.values():
                add(value)
    return tokens


def render_persona_comment_user_message(
    snapshot: Mapping[str, Any],
    *,
    period_start: date,
    period_end: date,
    user_prompt_template: str | None = None,
) -> tuple[str, tuple[str, ...]]:
    """渲染用户消息（system 固定），返回 `(rendered, allow_tokens)`。

    证据块单块 ≤800 字符（超出追加 `…`）；用户消息总长 >3000 字符时截断证据块并保留标记；
    渲染后仍含未知 `{{...}}` 抛 `ValueError("unknown_placeholder")`。
    """
    template = (
        user_prompt_template
        if user_prompt_template is not None
        else PERSONA_COMMENT_DEFAULT_USER_PROMPT
    )
    evidence = _evidence_text(snapshot)
    values: dict[str, str] = {
        "period": _period_label(period_start, period_end),
        "sample": _sample_text(snapshot),
        "tags": _tags_text(snapshot),
        "evidence": evidence,
        "missing": _missing_text(snapshot),
    }

    def render(evidence_override: str | None = None) -> str:
        current = dict(values)
        if evidence_override is not None:
            current["evidence"] = evidence_override
        text = template
        for name, value in current.items():
            pattern = re.compile(r"\{\{\s*" + re.escape(name) + r"\s*\}\}")

            def _substitute(_match: re.Match[str], replacement: str = value) -> str:
                return replacement

            text = pattern.sub(_substitute, text)
        return text

    rendered = render()
    if len(rendered) > PERSONA_COMMENT_USER_MESSAGE_MAX_CHARS:
        marker = "…（证据已截断）"
        budget = PERSONA_COMMENT_USER_MESSAGE_MAX_CHARS - len(render(evidence_override=marker))
        if budget < 0:
            budget = 0
        shortened = evidence[:budget] + marker
        rendered = render(evidence_override=shortened)
        if len(rendered) > PERSONA_COMMENT_USER_MESSAGE_MAX_CHARS:
            tail = "…（已截断）"
            rendered = rendered[: PERSONA_COMMENT_USER_MESSAGE_MAX_CHARS - len(tail)] + tail

    if _UNRESOLVED_PLACEHOLDER_RE.search(rendered) or "{{" in rendered or "}}" in rendered:
        raise ValueError("unknown_placeholder")

    allow_tokens: set[str] = set()
    allow_tokens.add(str(period_start.year))
    allow_tokens.add(str(period_end.year))
    allow_tokens.add(period_start.isoformat())
    allow_tokens.add(period_end.isoformat())
    allow_tokens.update(_collect_numbers(snapshot))
    return rendered, tuple(sorted(allow_tokens))


class PersonaCommentGenerator:
    """画像 LLM 短评生成器：渲染 → provider 调用（带超时）→ 校验 → 元数据结果。"""

    def __init__(self, *, llm: _LlmPort, settings: Settings) -> None:
        self._llm = llm
        self._settings = settings

    def _unavailable(
        self, reason_code: str, *, prompt_hash: str | None = None, **meta: Any
    ) -> PersonaCommentResult:
        assert reason_code in REASON_CODES
        log.info(
            "persona.comment.generate",
            status="unavailable",
            reason_code=reason_code,
            prompt_hash=prompt_hash,
            **meta,
        )
        return PersonaCommentResult(
            status="unavailable",
            reason_code=reason_code,
            prompt_hash=prompt_hash,
            provider=meta.get("provider"),
            model=meta.get("model"),
        )

    async def generate(
        self,
        *,
        snapshot: Mapping[str, Any],
        period_start: date,
        period_end: date,
        user_prompt_template: str | None = None,
    ) -> PersonaCommentResult:
        template = (
            user_prompt_template
            if user_prompt_template is not None
            else PERSONA_COMMENT_DEFAULT_USER_PROMPT
        )
        prompt_hash = compute_prompt_hash(template)
        if not self._settings.persona_comment_enabled:
            return self._unavailable("LLM_DISABLED", prompt_hash=prompt_hash)
        try:
            user_message, allow_tokens = render_persona_comment_user_message(
                snapshot,
                period_start=period_start,
                period_end=period_end,
                user_prompt_template=template,
            )
        except ValueError:
            return self._unavailable("VALIDATION_FAILED", prompt_hash=prompt_hash)

        messages = [
            {"role": "system", "content": PERSONA_COMMENT_SYSTEM_PROMPT},
            {"role": "user", "content": user_message},
        ]
        try:
            result = await asyncio.wait_for(
                self._llm.complete_messages(
                    purpose="persona_comment",
                    messages=messages,
                    max_tokens=512,
                    json_mode=False,
                ),
                timeout=self._settings.persona_comment_timeout_seconds,
            )
        except TimeoutError:
            return self._unavailable("LLM_TIMEOUT", prompt_hash=prompt_hash)
        except LlmError as exc:
            reason = _DEGRADE_TO_REASON.get(exc.reason, "LLM_UNAVAILABLE")
            return self._unavailable(reason, prompt_hash=prompt_hash)
        except Exception:
            return self._unavailable("LLM_UNAVAILABLE", prompt_hash=prompt_hash)

        cleaned = sanitize(result.content).strip()
        ok, fail_code = validate_persona_comment(cleaned, allow_tokens=allow_tokens)
        meta = {"provider": result.provider, "model": result.model}
        if not ok:
            log.info(
                "persona.comment.generate",
                status="unavailable",
                reason_code="VALIDATION_FAILED",
                fail_code=fail_code,
                prompt_hash=prompt_hash,
                provider=result.provider,
                model=result.model,
                text_len=len(cleaned),
            )
            return self._unavailable("VALIDATION_FAILED", prompt_hash=prompt_hash, **meta)

        log.info(
            "persona.comment.generate",
            status="ok",
            prompt_hash=prompt_hash,
            provider=result.provider,
            model=result.model,
            text_len=len(cleaned),
            latency_ms=result.latency_ms,
        )
        return PersonaCommentResult(
            status="ok",
            text=cleaned,
            prompt_hash=prompt_hash,
            provider=result.provider,
            model=result.model,
        )


__all__ = [
    "REASON_CODES",
    "PersonaCommentGenerator",
    "PersonaCommentResult",
    "render_persona_comment_user_message",
    "validate_persona_comment",
]
