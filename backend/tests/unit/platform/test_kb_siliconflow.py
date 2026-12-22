"""SiliconFlow embedding / rerank 客户端单测（T-HC-04）。"""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest
from stock_platform.config import Settings
from stock_platform.kb.siliconflow import (
    KbCircuitOpenError,
    KbEmbeddingError,
    KbNotConfiguredError,
    KbRerankUnavailableError,
    SiliconFlowClient,
)

_DIM = 1024
_VECTOR = [0.1] * _DIM
_KEY = "sk-test-secret"


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "siliconflow_api_key": _KEY,
        "siliconflow_base_url": "https://api.test/v1",
        "kb_embed_batch": 16,
        "kb_max_retries": 1,
        "kb_rate_limit_per_second": 1000.0,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def _client(
    handler: Callable[[httpx.Request], httpx.Response], settings: Settings
) -> SiliconFlowClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return SiliconFlowClient(settings, http=http)


async def test_embed_success() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        payload = json.loads(request.content)
        assert request.url.path.endswith("/embeddings")
        assert request.headers["authorization"] == f"Bearer {_KEY}"
        assert payload["model"] == "BAAI/bge-m3"
        return httpx.Response(
            200,
            json={"data": [{"embedding": _VECTOR} for _ in payload["input"]]},
        )

    client = _client(handler, _settings())
    result = await client.embed(["账单导入", "认知策略"])
    assert len(result) == 2
    assert len(result[0]) == _DIM and result[0][0] == pytest.approx(0.1)
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_embed_batches_and_keeps_order() -> None:
    batches: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        batches.append(len(payload["input"]))
        return httpx.Response(
            200, json={"data": [{"embedding": _VECTOR} for _ in payload["input"]]}
        )

    client = _client(handler, _settings(kb_embed_batch=2))
    result = await client.embed(["a", "b", "c"])
    assert batches == [2, 1]
    assert len(result) == 3


@pytest.mark.asyncio
async def test_embed_rejects_dimension_mismatch() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"embedding": [0.1, 0.2]}]})

    client = _client(handler, _settings())
    with pytest.raises(KbEmbeddingError, match="维度"):
        await client.embed(["a"])


@pytest.mark.asyncio
async def test_embed_rejects_count_mismatch() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"embedding": _VECTOR}]})

    client = _client(handler, _settings())
    with pytest.raises(KbEmbeddingError, match="条数"):
        await client.embed(["a", "b"])


@pytest.mark.asyncio
async def test_4xx_is_not_retried_and_key_never_leaks() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(401, json={"message": "invalid api key"})

    client = _client(handler, _settings(kb_max_retries=3))
    with pytest.raises(KbEmbeddingError) as excinfo:
        await client.embed(["a"])
    assert len(calls) == 1
    assert _KEY not in str(excinfo.value)


@pytest.mark.asyncio
async def test_429_retries_then_succeeds() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(429, json={"message": "rate limit"})
        return httpx.Response(200, json={"data": [{"embedding": _VECTOR}]})

    client = _client(handler, _settings(kb_max_retries=2))
    result = await client.embed(["a"])
    assert len(calls) == 3
    assert len(result) == 1


@pytest.mark.asyncio
async def test_consecutive_429_opens_breaker() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429, json={"message": "rate limit"})

    client = _client(handler, _settings(kb_max_retries=2))
    with pytest.raises(KbCircuitOpenError):
        await client.embed(["a"])
    assert len(calls) == 3
    # 熔断后下一次调用直接失败，不再打上游。
    with pytest.raises(KbCircuitOpenError):
        await client.embed(["b"])
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_transport_error_is_retried_then_fails() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ConnectError("boom")

    client = _client(handler, _settings(kb_max_retries=1))
    with pytest.raises(KbEmbeddingError, match="传输失败"):
        await client.embed(["a"])
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_missing_key_fails_without_http() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - 不应被调用
        calls.append(1)
        return httpx.Response(500)

    client = _client(handler, _settings(siliconflow_api_key=None))
    with pytest.raises(KbNotConfiguredError):
        await client.embed(["a"])
    assert calls == []


@pytest.mark.asyncio
async def test_rerank_success_sorts_and_scales() -> None:
    payloads: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        payloads.append(payload)
        assert request.url.path.endswith("/rerank")
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 0, "relevance_score": 0.2},
                    {"index": 1, "relevance_score": 0.9},
                ]
            },
        )

    client = _client(handler, _settings())
    hits = await client.rerank("怎么导入账单", ["a" * 3000, "b"], top_n=2)
    assert [(hit.index, hit.score_bp) for hit in hits] == [(1, 9000), (0, 2000)]
    assert len(str(payloads[0]["documents"][0])) == 2000


@pytest.mark.asyncio
async def test_rerank_failure_is_degradable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"message": "busy"})

    client = _client(handler, _settings(kb_max_retries=0))
    with pytest.raises(KbRerankUnavailableError):
        await client.rerank("q", ["a"], top_n=5)


@pytest.mark.asyncio
async def test_rerank_rejects_bad_payload() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [{"index": 9, "relevance_score": 0.5}]})

    client = _client(handler, _settings())
    with pytest.raises(KbRerankUnavailableError):
        await client.rerank("q", ["a"], top_n=5)


@pytest.mark.asyncio
async def test_empty_inputs_do_not_call_upstream() -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - 不应被调用
        raise AssertionError("不应调用上游")

    client = _client(handler, _settings())
    assert await client.embed([]) == []
    assert await client.rerank("q", [], top_n=5) == []
