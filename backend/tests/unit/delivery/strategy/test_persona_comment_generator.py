"""画像 LLM 短评生成器单测（设计 §3.5/§8.6）：渲染、校验向量、降级与超时。"""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Any

import pytest
from stock_contracts.chat.enums import DegradeReason
from stock_contracts.prompts import (
    PERSONA_COMMENT_DEFAULT_USER_PROMPT,
    PERSONA_COMMENT_PROMPT_VERSION,
    PERSONA_COMMENT_SYSTEM_PROMPT,
    compute_prompt_hash,
)
from stock_delivery.chat.provider import FakeProvider, LlmError
from stock_delivery.strategy.persona_comment import (
    PersonaCommentGenerator,
    render_persona_comment_user_message,
    validate_persona_comment,
)

pytestmark = pytest.mark.no_db


def _snapshot() -> dict[str, Any]:
    return {
        "status": "partial",
        "sample": {
            "period_kind": "half",
            "days": 60,
            "entries": 16,
            "exits": 15,
            "rounds": 15,
            "flags": 20,
            "rule_M": 2,
            "rule_data_coverage": 60,
            "_scalars": {"position_level": 60_000_000},
            "_percentile": {},
            "_history_n": 0,
        },
        "dimensions": {
            "position_level": {
                "status": "ok",
                "sample": {"n": 60, "min": 40},
                "main_tag": {"code": "position_mid", "label": "仓位适中"},
                "aux_tags": [],
                "evidence": {"avg_position_ratio_units": 60_000_000, "scale": 8},
            },
            "concentration": {
                "status": "ok",
                "sample": {"n": 60, "min": 40},
                "main_tag": {"code": "concentration_balanced", "label": "持仓均衡"},
                "aux_tags": [],
                "evidence": {"avg_hhi_equity_units": 15_000_000, "scale": 8},
            },
            "entry_timing": {
                "status": "ok",
                "sample": {"n": 16, "min": 15},
                "main_tag": {"code": "entry_near_high", "label": "接近阶段高点买入"},
                "aux_tags": [],
                "evidence": {"avg_dist_high_20_units": -1_000_000, "scale": 8},
            },
            "decision_bias": {
                "status": "ok",
                "sample": {"n": 15, "min": 15},
                "main_tag": {"code": "bias_none", "label": "无明显倾向"},
                "aux_tags": [],
                "evidence": {"disposition_hits": 0, "scale": 8},
            },
            "rule_consistency": {
                "status": "insufficient",
                "sample": {"n": 2, "min": 3},
                "main_tag": None,
                "aux_tags": [],
                "evidence": {"M": 2, "N": 1, "pass_pct": 50, "data_coverage": 60},
            },
        },
        "missing": [{"code": "PERSONA_NO_EVAL_RUN"}, {"code": "PERSONA_SAMPLE_INSUFFICIENT"}],
    }


def _allow_tokens() -> tuple[str, ...]:
    _, tokens = render_persona_comment_user_message(
        _snapshot(), period_start=date(2026, 1, 1), period_end=date(2026, 6, 30)
    )
    return tokens


def test_render_placeholders_and_allow_tokens() -> None:
    message, tokens = render_persona_comment_user_message(
        _snapshot(), period_start=date(2026, 1, 1), period_end=date(2026, 6, 30)
    )
    assert "2026 年上半年（2026-01-01 ~ 2026-06-30）" in message
    assert "交易日 60；买入 16；清仓 15；回合 15；旗标 20；规则可判定 2；" in message
    assert "规则数据覆盖 60%；可判定维度 4/5；状态 partial" in message
    assert "仓位水平=仓位适中（样本数60）" in message
    assert "规则一致性=样本不足（样本数2，不足3）" in message
    assert "avg_position_ratio_units=60000000" in message
    assert "PERSONA_NO_EVAL_RUN" in message
    assert "{{" not in message and "}}" not in message
    assert "2026-01-01" in tokens
    assert "60" in tokens
    assert "2" in tokens
    assert "3" in tokens
    assert "50" in tokens
    assert "99" not in tokens


def test_render_override_template_keeps_system_fixed() -> None:
    message, _ = render_persona_comment_user_message(
        _snapshot(),
        period_start=date(2026, 1, 1),
        period_end=date(2026, 6, 30),
        user_prompt_template="只看标签：{{ tags }}",
    )
    assert message.startswith("只看标签：仓位水平=仓位适中")
    assert "证据" not in message


def test_render_truncates_long_user_message() -> None:
    snapshot = _snapshot()
    for dim in snapshot["dimensions"].values():
        dim["evidence"] = {f"k{index}": "x" * 700 for index in range(4)}
    message, _ = render_persona_comment_user_message(
        snapshot, period_start=date(2026, 1, 1), period_end=date(2026, 6, 30)
    )
    assert len(message) <= 3000
    assert "…（证据已截断）" in message


def test_render_unknown_placeholder_raises() -> None:
    with pytest.raises(ValueError):
        render_persona_comment_user_message(
            _snapshot(),
            period_start=date(2026, 1, 1),
            period_end=date(2026, 6, 30),
            user_prompt_template="{{unknown}}",
        )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("本期画像显示仓位适中、持仓均衡；规则一致性样本数2，不足3，暂不判断。", True),
        ("入场时机为接近阶段高点买入，决策倾向无明显倾向。", True),
        ("建议买入并持有至目标价，预计收益 20%。", False),
        ("你的风格很优秀，属于短线高手。", False),
        ("本期收益率为 99%。", False),
        ("字" * 301, False),
        ("", False),
        ("   \n ", False),
        ("## 标题\n仓位适中", False),
        ("- 列表项", False),
        ("1. 有序列表", False),
        ("本期稳赚不赔。", False),
    ],
)
def test_validation_manual_vectors(text: str, expected: bool) -> None:
    ok, _fail = validate_persona_comment(text, allow_tokens=_allow_tokens())
    assert ok is expected


def _generator(
    provider: Any, *, enabled: bool = True, timeout: float = 15.0
) -> PersonaCommentGenerator:
    settings = type(
        "_Cfg",
        (),
        {"persona_comment_enabled": enabled, "persona_comment_timeout_seconds": timeout},
    )()
    return PersonaCommentGenerator(llm=provider, settings=settings)  # type: ignore[arg-type]


async def test_generator_ok_with_fake_provider() -> None:
    provider = FakeProvider(["本期仓位适中、持仓均衡；规则一致性样本数2，不足3，暂不判断。"])
    generator = _generator(provider)
    result = await generator.generate(
        snapshot=_snapshot(),
        period_start=date(2026, 1, 1),
        period_end=date(2026, 6, 30),
    )
    assert result.status == "ok"
    assert result.text == "本期仓位适中、持仓均衡；规则一致性样本数2，不足3，暂不判断。"
    assert result.reason_code is None
    assert result.prompt_hash == compute_prompt_hash(PERSONA_COMMENT_DEFAULT_USER_PROMPT)
    assert result.prompt_version == PERSONA_COMMENT_PROMPT_VERSION
    assert result.provider == "fake"
    assert result.model == "fake-chat"
    assert len(provider.calls) == 1
    call = provider.calls[0]
    assert call["purpose"] == "persona_comment"
    assert call["json_mode"] is False
    assert call["messages"][0] == {"role": "system", "content": PERSONA_COMMENT_SYSTEM_PROMPT}
    assert "【期间】2026 年上半年" in call["messages"][1]["content"]


async def test_generator_uses_user_prompt_override_and_hash() -> None:
    provider = FakeProvider(["自定义模板结果：仓位适中（样本数60）。"])
    generator = _generator(provider)
    template = "只写标签：{{ tags }}"
    result = await generator.generate(
        snapshot=_snapshot(),
        period_start=date(2026, 1, 1),
        period_end=date(2026, 6, 30),
        user_prompt_template=template,
    )
    assert result.status == "ok"
    assert result.prompt_hash == compute_prompt_hash(template)
    assert provider.calls[0]["messages"][1]["content"].startswith("只写标签：")
    assert provider.calls[0]["messages"][0]["content"] == PERSONA_COMMENT_SYSTEM_PROMPT


async def test_generator_disabled_kill_switch_does_not_call_llm() -> None:
    provider = FakeProvider(["不应被调用"])
    generator = _generator(provider, enabled=False)
    result = await generator.generate(
        snapshot=_snapshot(),
        period_start=date(2026, 1, 1),
        period_end=date(2026, 6, 30),
    )
    assert result.status == "unavailable"
    assert result.reason_code == "LLM_DISABLED"
    assert result.text is None
    assert provider.calls == []


class _RaisingProvider:
    provider = "fake"
    model = "fake-chat"

    def __init__(self, reason: DegradeReason) -> None:
        self.reason = reason
        self.calls = 0

    async def complete_messages(self, **_: Any) -> Any:
        self.calls += 1
        raise LlmError(self.reason, "boom")


async def test_generator_maps_llm_error_reason() -> None:
    generator = _generator(_RaisingProvider(DegradeReason.LLM_RATE_LIMITED))
    result = await generator.generate(
        snapshot=_snapshot(),
        period_start=date(2026, 1, 1),
        period_end=date(2026, 6, 30),
    )
    assert result.status == "unavailable"
    assert result.reason_code == "LLM_RATE_LIMITED"
    assert result.text is None


async def test_generator_validation_failure() -> None:
    provider = FakeProvider(["建议买入并持有至目标价。"])
    generator = _generator(provider)
    result = await generator.generate(
        snapshot=_snapshot(),
        period_start=date(2026, 1, 1),
        period_end=date(2026, 6, 30),
    )
    assert result.status == "unavailable"
    assert result.reason_code == "VALIDATION_FAILED"
    assert result.text is None


class _SlowProvider:
    provider = "fake"
    model = "fake-chat"

    async def complete_messages(self, **_: Any) -> Any:
        await asyncio.sleep(1.0)
        raise AssertionError("should have timed out")


async def test_generator_timeout_maps_llm_timeout() -> None:
    generator = _generator(_SlowProvider(), timeout=0.01)
    result = await generator.generate(
        snapshot=_snapshot(),
        period_start=date(2026, 1, 1),
        period_end=date(2026, 6, 30),
    )
    assert result.status == "unavailable"
    assert result.reason_code == "LLM_TIMEOUT"
    assert result.text is None


async def test_generator_unexpected_exception_does_not_raise() -> None:
    class _Boom:
        async def complete_messages(self, **_: Any) -> Any:
            raise RuntimeError("boom")

    generator = _generator(_Boom())
    result = await generator.generate(
        snapshot=_snapshot(),
        period_start=date(2026, 1, 1),
        period_end=date(2026, 6, 30),
    )
    assert result.status == "unavailable"
    assert result.reason_code == "LLM_UNAVAILABLE"


async def test_generator_bad_template_placeholder_returns_validation_failed() -> None:
    provider = FakeProvider(["不应被调用"])
    generator = _generator(provider)
    result = await generator.generate(
        snapshot=_snapshot(),
        period_start=date(2026, 1, 1),
        period_end=date(2026, 6, 30),
        user_prompt_template="{{unknown}} {{tags}}",
    )
    assert result.status == "unavailable"
    assert result.reason_code == "VALIDATION_FAILED"
    assert provider.calls == []
