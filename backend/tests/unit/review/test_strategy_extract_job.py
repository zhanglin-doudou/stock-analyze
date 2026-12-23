"""worker `strategy_extract` 收口单测（T-CS-16b）：LLM 关闭、成功落 draft、未知异常不卡 pending。"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from typing import Any, ClassVar, cast

import pytest
from stock_contracts.clock import FrozenClock
from stock_contracts.strategy import (
    EXTRACTION_ERROR_BAD_RESPONSE,
    EXTRACTION_ERROR_LLM_UNAVAILABLE,
)
from stock_platform.config import Settings
from stock_review.application import strategy_rules as app_rules
from stock_worker.handlers import WorkerServices, _strategy_extract

_NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
_CONTENT = "- 现金比例 ≥ 5%（示例/可调）"
_USER_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
_STRATEGY_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
_VERSION_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")


def _settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **overrides)


def _payload() -> dict[str, Any]:
    return {
        "schema_version": "strategy_extract.v1",
        "clauses": [
            {
                "clause_key": "c1",
                "span": {"start": 0, "end": len(_CONTENT), "quote": _CONTENT},
                "confidence_ppm": 900000,
                "rule_type": "min_cash_ratio",
                "threshold": {"value": "0.05", "scale": 2},
                "threshold_max": None,
                "sample_min": 3,
                "rule_params": None,
                "explanation": "现金比例下限",
            }
        ],
        "ambiguities": [],
    }


class _FakeLlm:
    def __init__(self, content: str) -> None:
        self.content = content

    async def complete(self, **kwargs: Any) -> Any:
        return _LlmResult(self.content)


class _LlmResult:
    provider = "fake"
    model = "fake-extract"
    prompt_tokens = 1
    completion_tokens = 1
    latency_ms = 0

    def __init__(self, content: str) -> None:
        self.content = content


class _FakeQueue:
    def __init__(self) -> None:
        self.finished: list[tuple[str, dict[str, Any]]] = []
        self.progresses: list[dict[str, Any]] = []

    async def finish(self, session: Any, job_id: str, **kwargs: Any) -> None:
        self.finished.append((job_id, kwargs))

    async def progress_committed(
        self,
        user_id: uuid.UUID,
        job_id: str,
        *,
        percent: int,
        stage: str,
        message: str | None = None,
    ) -> bool:
        self.progresses.append(
            {
                "user_id": user_id,
                "job_id": job_id,
                "percent": percent,
                "stage": stage,
                "message": message,
            }
        )
        return True


class _FakeRepo:
    state: ClassVar[dict[str, list[Any]]] = {}

    def __init__(self, session: Any) -> None:
        self.session = session

    async def version_by_id(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "version_id": _VERSION_ID,
            "strategy_id": _STRATEGY_ID,
            "content_md": _CONTENT,
            "extraction_status": "pending",
        }

    async def update_version_extraction(self, **kwargs: Any) -> None:
        self.state.setdefault("updates", []).append(kwargs)

    async def rules_for_version(self, *args: Any, **kwargs: Any) -> list[Any]:
        return []

    async def insert_rule(self, **fields: Any) -> dict[str, Any]:
        self.state.setdefault("inserts", []).append(fields)
        return fields

    async def update_rule(self, **kwargs: Any) -> bool:
        return True

    async def delete_rule(self, **kwargs: Any) -> bool:
        return True


async def _noop_record(*args: Any, **kwargs: Any) -> None:
    return None


def _install(monkeypatch: pytest.MonkeyPatch) -> tuple[_FakeQueue, dict[str, list[Any]]]:
    state: dict[str, list[Any]] = {}
    _FakeRepo.state = state
    monkeypatch.setattr("stock_review.repositories.strategy.StrategyRepository", _FakeRepo)
    monkeypatch.setattr(app_rules, "StrategyRepository", _FakeRepo)
    monkeypatch.setattr(app_rules, "record", _noop_record)
    return _FakeQueue(), state


def _job() -> dict[str, Any]:
    return {
        "id": "job-strategy-extract",
        "user_id": str(_USER_ID),
        "params": {"strategy_id": str(_STRATEGY_ID), "version_id": str(_VERSION_ID)},
    }


def _services(settings: Settings, llm: Any) -> WorkerServices:
    return WorkerServices(
        settings=settings,
        market_data=cast(Any, None),
        sector_data=cast(Any, None),
        llm=cast(Any, llm),
        llm_factory=None,
    )


async def test_progress_ticker_emits_llm_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    queue, _state = _install(monkeypatch)
    task = asyncio.create_task(
        app_rules._extraction_progress_ticker(
            cast(Any, queue), _USER_ID, "job-strategy-extract", interval=0.01
        )
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    stages = [item["stage"] for item in queue.progresses]
    assert stages and set(stages) == {"llm"}
    assert all(15 <= item["percent"] <= 70 for item in queue.progresses)
    assert "已等待" in (queue.progresses[-1]["message"] or "")


async def test_worker_llm_disabled_marks_version_and_job_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue, state = _install(monkeypatch)
    services = _services(_settings(LLM_PROVIDER="none"), llm=object())

    result = await _strategy_extract(
        cast(Any, queue), cast(Any, object()), _job(), FrozenClock(_NOW), services
    )

    update = state["updates"][-1]
    assert update["status"] == "failed"
    assert update["error_code"] == EXTRACTION_ERROR_LLM_UNAVAILABLE
    job_id, finished = queue.finished[-1]
    assert job_id == "job-strategy-extract"
    assert finished["status"].value == "failed"
    assert finished["error_code"] == "LLM_UNAVAILABLE"
    assert result["status"] == "failed"


async def test_worker_fake_llm_success_auto_confirms_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue, state = _install(monkeypatch)
    services = _services(
        _settings(LLM_PROVIDER="auto"), llm=_FakeLlm(json.dumps(_payload(), ensure_ascii=False))
    )

    result = await _strategy_extract(
        cast(Any, queue), cast(Any, object()), _job(), FrozenClock(_NOW), services
    )

    insert = state["inserts"][-1]
    # 置信度 900000 ≥ 850000：抽取后直接 confirmed，无需人工再确认。
    assert insert["status"] == "confirmed"
    assert insert["confirmed_at"] == _NOW
    assert insert["reconfirm_required"] is False
    assert insert["rule_type"] == "min_cash_ratio"
    assert insert["source_span"] == {"start": 0, "end": len(_CONTENT)}
    assert insert["source_quote"] == _CONTENT
    update = state["updates"][-1]
    assert update["status"] == "succeeded"
    assert [item["stage"] for item in queue.progresses] == [
        "preparing",
        "validating",
        "persisting",
    ]
    job_id, finished = queue.finished[-1]
    assert job_id == "job-strategy-extract"
    assert finished["status"].value == "succeeded"
    assert result["summary"]["accepted"] == 1


async def test_worker_low_confidence_rule_stays_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """置信度 < 850000 只进人工复核，不自动确认（设计 §6.2）。"""
    queue, state = _install(monkeypatch)
    payload = _payload()
    payload["clauses"][0]["confidence_ppm"] = 600000
    services = _services(
        _settings(LLM_PROVIDER="auto"), llm=_FakeLlm(json.dumps(payload, ensure_ascii=False))
    )

    await _strategy_extract(
        cast(Any, queue), cast(Any, object()), _job(), FrozenClock(_NOW), services
    )

    insert = state["inserts"][-1]
    assert insert["status"] == "draft"
    assert insert["confirmed_at"] is None
    assert insert["confidence_ppm"] == 600000


async def test_worker_unknown_exception_marks_version_failed_not_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue, state = _install(monkeypatch)

    async def _boom(self: Any, *, content_md: str) -> Any:
        raise RuntimeError("prompt format bug")

    monkeypatch.setattr(
        "stock_delivery.strategy.extraction.StrategyExtractionAdapter.extract", _boom
    )
    services = _services(_settings(LLM_PROVIDER="auto"), llm=object())

    result = await _strategy_extract(
        cast(Any, queue), cast(Any, object()), _job(), FrozenClock(_NOW), services
    )

    update = state["updates"][-1]
    assert update["status"] == "failed"
    assert update["error_code"] == EXTRACTION_ERROR_BAD_RESPONSE
    job_id, finished = queue.finished[-1]
    assert job_id == "job-strategy-extract"
    assert finished["status"].value == "failed"
    assert finished["error_code"] == "VALIDATION_ERROR"
    assert result["status"] == "failed"
