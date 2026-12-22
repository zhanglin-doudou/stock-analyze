"""LLM 策略抽取适配器单测（T-CS-16b）：prompt 渲染、JSON 解析、错误码。"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from stock_contracts.strategy import (
    EXTRACTION_ERROR_BAD_RESPONSE,
    EXTRACTION_ERROR_LLM_UNAVAILABLE,
    EXTRACTION_PROMPT_VERSION,
    StrategyExtractionError,
)
from stock_contracts.strategy_rules import RULE_TYPES
from stock_core.strategy_extract import parse_extraction
from stock_delivery.strategy.extraction import StrategyExtractionAdapter, build_messages
from stock_platform.config import Settings

_CONTENT = "- 现金比例 ≥ 5%（示例/可调）"


def _settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **overrides)


def _clause(quote: str = _CONTENT) -> dict[str, Any]:
    return {
        "clause_key": "c1",
        "span": {"start": 0, "end": len(quote), "quote": quote},
        "confidence_ppm": 900000,
        "rule_type": "min_cash_ratio",
        "threshold": {"value": "0.05", "scale": 2},
        "threshold_max": None,
        "sample_min": 3,
        "rule_params": None,
        "explanation": "现金比例下限",
    }


def _payload() -> dict[str, Any]:
    return {
        "schema_version": "strategy_extract.v1",
        "clauses": [_clause()],
        "ambiguities": [],
    }


class _FakeLlm:
    def __init__(self, content: str) -> None:
        self.content = content
        self.calls: list[dict[str, Any]] = []

    async def complete(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        return SimpleNamespace(
            content=self.content,
            provider="fake",
            model="fake-extract",
            prompt_tokens=3,
            completion_tokens=4,
            latency_ms=5,
        )


def test_build_messages_keeps_json_braces_and_rule_catalog() -> None:
    system, user = build_messages(_CONTENT)

    assert user == _CONTENT
    assert '"enum": ["strategy_extract.v1"]' in system
    assert '"schema_version"' in system
    assert "{rule_types}" not in system
    assert "sample_min" in system and "填 1" in system
    assert "rule_type 必须逐字取自清单" in system
    for spec in RULE_TYPES:
        assert spec.rule_type in system


async def test_extract_parses_fenced_json_and_meta() -> None:
    llm = _FakeLlm("```json\n" + json.dumps(_payload(), ensure_ascii=False) + "\n```")
    adapter = StrategyExtractionAdapter(llm=llm, settings=_settings(LLM_PROVIDER="auto"))

    response = await adapter.extract(content_md=_CONTENT)
    parsed = parse_extraction(response.payload, content_md=_CONTENT)

    assert len(llm.calls) == 1
    assert llm.calls[0]["purpose"] == "strategy.extract"
    assert response.meta.provider == "fake"
    assert response.meta.model == "fake-extract"
    assert response.meta.prompt_version == EXTRACTION_PROMPT_VERSION
    assert parsed.summary["accepted"] == 1
    assert parsed.clauses[0].rule_type == "min_cash_ratio"


async def test_extract_non_object_raises_bad_response() -> None:
    adapter = StrategyExtractionAdapter(llm=_FakeLlm("[]"), settings=_settings(LLM_PROVIDER="auto"))

    with pytest.raises(StrategyExtractionError) as exc_info:
        await adapter.extract(content_md=_CONTENT)

    assert exc_info.value.code == EXTRACTION_ERROR_BAD_RESPONSE


async def test_extract_invalid_schema_rejected_by_core() -> None:
    payload = _payload()
    payload["schema_version"] = "strategy_extract.v2"
    adapter = StrategyExtractionAdapter(
        llm=_FakeLlm(json.dumps(payload, ensure_ascii=False)),
        settings=_settings(LLM_PROVIDER="auto"),
    )

    response = await adapter.extract(content_md=_CONTENT)
    with pytest.raises(ValueError):
        parse_extraction(response.payload, content_md=_CONTENT)


async def test_extract_maps_non_retryable_failure_to_llm_unavailable() -> None:
    class _Boom:
        retryable = False

        async def complete(self, **kwargs: Any) -> SimpleNamespace:
            raise _BoomError("upstream boom")

    class _BoomError(Exception):
        retryable = False

    adapter = StrategyExtractionAdapter(llm=_Boom(), settings=_settings(LLM_PROVIDER="auto"))

    with pytest.raises(StrategyExtractionError) as exc_info:
        await adapter.extract(content_md=_CONTENT)

    assert exc_info.value.code == EXTRACTION_ERROR_LLM_UNAVAILABLE
