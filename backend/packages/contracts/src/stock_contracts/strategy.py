"""认知策略抽取契约（P1，T-CS-16b，设计 §6.2/§6.3）。

零依赖、零 I/O：
- `strategy_extract.v1` 的 DTO 与 LLM 端口 `StrategyExtractionPort` 由本模块冻结；
  适配器在 `stock_delivery.strategy`，业务落库在 `stock_review`，两侧只认这里的形状。
- LLM **不输出** `feature_key/operator/scope`；映射由 `stock_contracts.strategy_rules`
  按 `rule_type` 固定，抽取层只校验「rule_type + 阈值 + span」。
- 端口返回原始 payload + `ExtractionMeta`；schema/span/目录校验由 core 的纯函数完成，
  端口实现不得替调用方「修正」模型输出。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Protocol, runtime_checkable

EXTRACTION_SCHEMA_VERSION: Final[str] = "strategy_extract.v1"
EXTRACTION_PROMPT_VERSION: Final[str] = "strategy.extract.v5"

#: 单次抽取最多接受多少条 clause（防模型无限输出）；超出整批拒绝。
EXTRACTION_MAX_CLAUSES: Final[int] = 200

#: 置信度低于该值只进人工复核，不自动确认（设计 §6.2）。
EXTRACTION_REVIEW_CONFIDENCE_PPM: Final[int] = 850_000

#: `source_quote` 落库截断（code points），完整 quote 只存哈希（设计 §6.3）。
EXTRACTION_QUOTE_MAX_CODEPOINTS: Final[int] = 120

#: 抽取失败码（写入 `strategy_document_version.extraction_error_code`）。
EXTRACTION_ERROR_LLM_TIMEOUT: Final[str] = "LLM_TIMEOUT"
EXTRACTION_ERROR_LLM_UNAVAILABLE: Final[str] = "LLM_UNAVAILABLE"
EXTRACTION_ERROR_BAD_RESPONSE: Final[str] = "EXTRACTION_BAD_RESPONSE"
EXTRACTION_ERROR_INVALID_SCHEMA: Final[str] = "EXTRACTION_INVALID_SCHEMA"
EXTRACTION_ERROR_VERSION_MISSING: Final[str] = "EXTRACTION_VERSION_MISSING"


class StrategyExtractionError(Exception):
    """端口失败（超时/不可用/非 JSON）；`code` 落版本 `extraction_error_code`。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ExtractionSpan:
    """NFC 规范化文本上的 Unicode code point 区间 `[start, end)`；ambiguity 无 quote。"""

    start: int
    end: int
    quote: str = ""


@dataclass(frozen=True, slots=True)
class ExtractedClause:
    """通过 schema/span/目录校验的候选规则（尚未落库、尚未确认）。"""

    clause_key: str
    span: ExtractionSpan
    confidence_ppm: int | None
    rule_type: str
    threshold_units: int
    threshold_scale: int
    threshold_max_units: int | None
    threshold_max_scale: int | None
    sample_min: int
    rule_params: Mapping[str, Any] | None
    explanation: str | None


@dataclass(frozen=True, slots=True)
class ExtractionAmbiguity:
    span: ExtractionSpan
    reason: str


@dataclass(frozen=True, slots=True)
class ExtractionMeta:
    """`extraction_meta` 落库内容：provider/model/prompt/tokens/latency/特征版本。"""

    provider: str
    model: str
    prompt_version: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int | None = None
    features_version: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "prompt_version": self.prompt_version,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "latency_ms": self.latency_ms,
            "features_version": self.features_version,
        }


@dataclass(frozen=True, slots=True)
class ExtractionResponse:
    """端口返回值：原始模型 payload + 调用元数据（不在这里校验 schema）。"""

    payload: Mapping[str, Any]
    meta: ExtractionMeta = field(
        default_factory=lambda: ExtractionMeta(
            provider="unknown", model="unknown", prompt_version=EXTRACTION_PROMPT_VERSION
        )
    )


@runtime_checkable
class StrategyExtractionPort(Protocol):
    """策略正文 → 候选规则（零 I/O 端口；实现由 worker 注入 delivery adapter）。"""

    async def extract(self, *, content_md: str) -> ExtractionResponse: ...


__all__ = [
    "EXTRACTION_ERROR_BAD_RESPONSE",
    "EXTRACTION_ERROR_INVALID_SCHEMA",
    "EXTRACTION_ERROR_LLM_TIMEOUT",
    "EXTRACTION_ERROR_LLM_UNAVAILABLE",
    "EXTRACTION_ERROR_VERSION_MISSING",
    "EXTRACTION_MAX_CLAUSES",
    "EXTRACTION_PROMPT_VERSION",
    "EXTRACTION_QUOTE_MAX_CODEPOINTS",
    "EXTRACTION_REVIEW_CONFIDENCE_PPM",
    "EXTRACTION_SCHEMA_VERSION",
    "ExtractedClause",
    "ExtractionAmbiguity",
    "ExtractionMeta",
    "ExtractionResponse",
    "ExtractionSpan",
    "StrategyExtractionError",
    "StrategyExtractionPort",
]
