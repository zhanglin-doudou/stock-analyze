"""LLM 策略抽取适配器（P1，T-CS-16b，设计 §6.2）：本包唯一实现抽取端口的类。

边界：
- 只依赖 `stock_contracts`（DTO/端口/规则目录）与 `stock_platform.config`；
  不 import `stock_review`，不建 DB 会话、不拼 SSE、不复用 chat 会话或工具。
- 供应商/模型来自既有 `LlmProvider`（由 worker 按用户偏好解析后注入）；本类只负责
  「一次抽取调用 + 原始 JSON 解析」，schema/span/目录校验在 core，落库在 review。
- 超时/429/5xx 重试一次（适配器内），仍失败抛 `StrategyExtractionError`，由 job 收口。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from json_repair import loads as repair_loads
from stock_contracts.strategy import (
    EXTRACTION_ERROR_BAD_RESPONSE,
    EXTRACTION_ERROR_LLM_TIMEOUT,
    EXTRACTION_ERROR_LLM_UNAVAILABLE,
    EXTRACTION_PROMPT_VERSION,
    ExtractionMeta,
    ExtractionResponse,
    StrategyExtractionError,
)
from stock_contracts.strategy_rules import RULE_TYPES
from stock_platform.config import Settings

_SYSTEM_PROMPT = """你是 A 股交易策略文档的规则抽取器。只输出一个 JSON 对象，不要解释、不要 Markdown 代码块。

输出必须是单个 JSON 对象，严格遵守以下 JSON Schema（additionalProperties=false，required 全必填）：
{
  "type": "object",
  "additionalProperties": false,
  "required": ["schema_version", "clauses", "ambiguities"],
  "properties": {
    "schema_version": {"type": "string", "enum": ["strategy_extract.v1"]},
    "clauses": {"type": "array", "items": {
      "type": "object",
      "additionalProperties": false,
      "required": ["clause_key", "span", "confidence_ppm", "rule_type", "threshold",
                   "threshold_max", "sample_min", "rule_params", "explanation"],
      "properties": {
        "clause_key": {"type": "string", "description": "如 c1"},
        "span": {"type": "object", "additionalProperties": false,
          "required": ["start", "end", "quote"],
          "properties": {
            "start": {"type": "integer", "minimum": 0,
              "description": "NFC 正文 Unicode code point 偏移（左闭）"},
            "end": {"type": "integer", "minimum": 0, "description": "右开"},
            "quote": {"type": "string", "description": "原文连续逐字切片，一般不超过 40 字"}
          }},
        "confidence_ppm": {"type": "integer", "minimum": 0, "maximum": 1000000},
        "rule_type": {"type": "string", "description": "必须逐字取自下方目录"},
        "threshold": {"type": "object", "additionalProperties": false,
          "required": ["value", "scale"],
          "properties": {
            "value": {"type": "string", "description": "十进制字符串，如 0.15"},
            "scale": {"type": "integer", "minimum": 0, "maximum": 8,
              "description": "小数位数"}
          }},
        "threshold_max": {"type": ["object", "null"],
          "description": "仅 R04（position_ratio_range）需要，结构同 threshold；其余为 null"},
        "sample_min": {"type": "integer", "minimum": 1,
          "description": "原文没有明确样本要求时填 1"},
        "rule_params": {"type": ["object", "null"],
          "description": "仅 R08 使用：stop_pct（负数）/target_pct（正数）/horizon_bars（正整数）；其余为 null"},
        "explanation": {"type": "string", "description": "一句话中文解释"}
      }
    }},
    "ambiguities": {"type": "array", "items": {
      "type": "object",
      "additionalProperties": false,
      "required": ["span", "reason"],
      "properties": {
        "span": {"type": "object", "additionalProperties": false,
          "required": ["start", "end"],
          "properties": {
            "start": {"type": "integer", "minimum": 0},
            "end": {"type": "integer", "minimum": 0}
          },
          "description": "不接受 quote"},
        "reason": {"type": "string", "description": "口径不明确的原因"}
      }
    }}
  }
}
输出示例：
{"schema_version": "strategy_extract.v1", "clauses": [{"clause_key": "c1",
 "span": {"start": 0, "end": 10, "quote": "原文精确切片"}, "confidence_ppm": 900000,
 "rule_type": "stop_loss", "threshold": {"value": "0.15", "scale": 2},
 "threshold_max": null, "sample_min": 10, "rule_params": null,
 "explanation": "一句话中文解释"}], "ambiguities": []}

硬约束：
1. 只能抽取下列 rule_type：rule_type 必须逐字取自清单，禁止输出 feature_key/operator/scope
   或任何字段名；不属于清单的条款（纯声明、流程说明、基准比较）不要输出 clause，放进 ambiguities：
{rule_types}
2. 每条 clause 必须包含 schema 中的全部 9 个字段（clause_key、span、confidence_ppm、
   rule_type、threshold、threshold_max、sample_min、rule_params、explanation），
   即使取值为 null 也必须保留键，禁止省略任何字段。
3. span.quote 必须是原文的连续逐字切片（含标点、括号与百分号，禁止截断、省略、
   改写或用「…」），并且只截取包含阈值/参数的最小片段（一般不超过 40 字），
   不要整行复制。span.start/span.end 必须与该 quote 对应（NFC 规范化后正文的
   Unicode code point 偏移，左闭右开）。若无法准确计数，可填 start=0、end=quote
   字符数——后端会按 quote 重新定位，但 quote 本身必须逐字一致。
4. threshold.value 是十进制字符串，threshold.scale 是 0~8 的小数位数；
   R04（position_ratio_range）必须同时给 threshold_max，其余规则 threshold_max 为 null。
5. sample_min 是正整数：原文没有明确的样本要求时填 1，有明确要求时按原文填写。
6. rule_params 只允许 stop_loss_execution（R08）使用；R08 必须同时给出 threshold
   （止损触达后允许的交易日数，按原文；无明确要求填 1）与 rule_params：
   stop_pct（负数）、target_pct（正数）、horizon_bars（正整数）；其他规则 rule_params 必须为 null。
7. 没有把握的条款放进 ambiguities，不要编造阈值；无法抽取时 clauses 返回空数组。
8. 只输出 JSON，不要调用任何工具、不要访问链接、不要执行代码。"""


def build_messages(content_md: str) -> tuple[str, str]:
    """渲染 system/user 提示词；规则目录来自 `stock_contracts.strategy_rules`。"""
    catalog = "\n".join(
        f"- {spec.rule_type}（{spec.rule_id}，{spec.unit}/scale={spec.scale}，{spec.scope}）：{spec.label}"
        for spec in RULE_TYPES
    )
    # 提示词正文含字面 JSON 大括号，不能用 str.format（会把 `{` 当占位符）。
    return _SYSTEM_PROMPT.replace("{rule_types}", catalog), content_md


def _parse_payload(content: str) -> Mapping[str, Any]:
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        raw = repair_loads(text)
    if not isinstance(raw, dict):
        raise StrategyExtractionError(
            EXTRACTION_ERROR_BAD_RESPONSE, "模型输出不是 JSON 对象"
        )
    return raw


class StrategyExtractionAdapter:
    """`StrategyExtractionPort` 的 LLM 实现；provider/model 由注入的 `llm` 决定。"""

    def __init__(self, *, llm: Any, settings: Settings) -> None:
        self._llm = llm
        self._settings = settings

    async def extract(self, *, content_md: str) -> ExtractionResponse:
        system, user = build_messages(content_md)
        result = await self._complete(system=system, user=user)
        payload = _parse_payload(result.content)
        return ExtractionResponse(
            payload=payload,
            meta=ExtractionMeta(
                provider=result.provider,
                model=result.model,
                prompt_version=EXTRACTION_PROMPT_VERSION,
                prompt_tokens=result.prompt_tokens,
                completion_tokens=result.completion_tokens,
                latency_ms=result.latency_ms,
            ),
        )

    async def _complete(self, *, system: str, user: str) -> Any:
        last_error: Exception | None = None
        for _ in range(2):
            try:
                return await self._llm.complete(
                    purpose="strategy.extract",
                    system=system,
                    user=user,
                    max_tokens=min(self._settings.llm_max_output_tokens, 4096),
                    json_mode=True,
                )
            except Exception as exc:  # LlmError 由 delivery.chat 定义，这里只按可重试性分流
                last_error = exc
                if not getattr(exc, "retryable", False):
                    break
        reason = str(getattr(last_error, "reason", ""))
        code = (
            EXTRACTION_ERROR_LLM_TIMEOUT
            if "TIMEOUT" in reason
            else EXTRACTION_ERROR_LLM_UNAVAILABLE
        )
        raise StrategyExtractionError(code, str(last_error)[:300]) from last_error


__all__ = ["StrategyExtractionAdapter", "build_messages"]
