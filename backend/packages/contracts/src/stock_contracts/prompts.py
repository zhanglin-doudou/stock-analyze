"""通用提示词模板契约（2026-12-28 人物画像重构设计 §3.3）。

零依赖纯函数（stdlib + errors + reports 常量）：
- 用途与模板键白名单（`report/monthly|annual`、`persona/comment`）；
- 人物画像短评固定系统提示词、默认用户提示词、占位符与长度上限；
- 内容哈希 `sha256:<hex>`（沿用原 `compute_skill_hash` 算法改名，结果不变）；
- 纯校验 `validate_prompt_content`（失败抛 `ApiError(VALIDATION_ERROR)`）。
"""

from __future__ import annotations

import hashlib
import re
from typing import Final, Literal

from stock_contracts.errors import ApiError, ErrorCode, FieldError
from stock_contracts.reports import REPORT_TEMPLATE_MAX_CHARS

PromptPurpose = Literal["report", "persona"]
PromptTemplateKey = Literal["monthly", "annual", "comment"]

#: 合法 `(purpose, template_key)` 组合（唯一来源）。
PROMPT_TEMPLATE_COMBOS: Final[tuple[tuple[str, str], ...]] = (
    ("report", "monthly"),
    ("report", "annual"),
    ("persona", "comment"),
)
PROMPT_TEMPLATE_COMBOS_BY_PURPOSE: Final[dict[str, tuple[str, ...]]] = {
    "report": ("monthly", "annual"),
    "persona": ("comment",),
}

#: 人物画像短评提示词常量。
PERSONA_COMMENT_PROMPT_VERSION: Final[str] = "persona_comment@3"
PERSONA_COMMENT_PLACEHOLDERS: Final[tuple[str, ...]] = (
    "period",
    "tags",
    "sample",
    "evidence",
    "missing",
)
#: 至少需包含一个「上下文占位符」（period 只是期间说明，不算上下文）。
PERSONA_CONTEXT_PLACEHOLDERS: Final[tuple[str, ...]] = (
    "tags",
    "sample",
    "evidence",
    "missing",
)
PERSONA_COMMENT_MAX_CHARS: Final[int] = 300
PERSONA_PROMPT_MAX_CHARS: Final[int] = 4000
#: 用户消息渲染总长上限（超过时截断证据块）。
PERSONA_COMMENT_USER_MESSAGE_MAX_CHARS: Final[int] = 3000
#: 证据单块最大字符数（超过追加 `…`）。
PERSONA_EVIDENCE_BLOCK_MAX_CHARS: Final[int] = 800

PERSONA_COMMENT_SYSTEM_PROMPT: Final[str] = (
    "你是交易行为复盘助手，负责把本期人物画像的确定性标签、样本与证据，写成一段像老练复盘搭档当面聊天的口语化解读。\n"
    "必须遵守：\n"
    "1. 只使用用户消息中提供的画像上下文，不得编造未给出的数字、标签或结论；\n"
    "2. 禁止评分、排名、风格好坏评价、人格评价、买卖建议、目标价、收益预测或承诺；\n"
    "3. 样本不足的维度必须明确说明“本期样本不足，暂不判断”；\n"
    "4. 语气自然、生动、口语化，可以用“你”称呼本人：先用一句人话点出本期最突出的交易特点，再用关键标签或数字作证，必要时打个贴切的比方，不要逐项复述数据或照抄标签列表；\n"
    "5. 不输出 Markdown 标题、列表或链接；不超过 300 字。"
)

PERSONA_COMMENT_DEFAULT_USER_PROMPT: Final[str] = (
    "请基于以下本期画像信息，写一段像老友复盘聊天一样的口语化中性短评（不超过 300 字）。\n"
    "开头先用一句有画面感的人话点出本期最突出的交易特点；"
    "中间挑 1~2 个最有代表性的维度，用标签或关键数字自然带出，不要把全部维度挨个报一遍；"
    "最后可以轻轻提一句样本不足或值得注意的反差，但不要下好坏评价，也不要给操作建议。"
    "请用“你”来称呼本人，避免写成数据汇报或标签清单：\n"
    "【期间】{{period}}\n"
    "【状态与样本】{{sample}}\n"
    "【中性标签】{{tags}}\n"
    "【证据】{{evidence}}\n"
    "【缺失与样本不足】{{missing}}"
)

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")


def compute_prompt_hash(content: str) -> str:
    """提示词内容哈希：`sha256:<hex>`（与既有 `skill_hash` 算法一致，列宽 80）。"""
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def is_valid_prompt_combo(purpose: str, template_key: str) -> bool:
    return (purpose, template_key) in PROMPT_TEMPLATE_COMBOS


def _invalid_combination(purpose: str, template_key: str) -> ApiError:
    combos = "、".join(f"{p}/{k}" for p, k in PROMPT_TEMPLATE_COMBOS)
    return ApiError(
        ErrorCode.VALIDATION_ERROR,
        detail=f"非法提示词用途/模板组合: {purpose}/{template_key}（合法组合：{combos}）",
        errors=[FieldError("template_key", "invalid", f"合法组合：{combos}")],
    )


def ensure_prompt_combo(purpose: str, template_key: str) -> None:
    """校验 `(purpose, template_key)` 合法；非法抛 `ApiError(VALIDATION_ERROR)`。"""
    if not is_valid_prompt_combo(purpose, template_key):
        raise _invalid_combination(purpose, template_key)


def _validate_persona_placeholders(content: str) -> None:
    names = [match.strip() for match in _PLACEHOLDER_RE.findall(content)]
    remainder = _PLACEHOLDER_RE.sub("", content)
    if "{{" in remainder or "}}" in remainder:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="提示词占位符未闭合（必须形如 {{name}}）",
            errors=[FieldError("content", "invalid_placeholder", "存在未闭合的 {{ 或 }}")],
        )
    unknown = sorted({name for name in names if name not in PERSONA_COMMENT_PLACEHOLDERS})
    if unknown:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail=(
                "提示词包含未知占位符："
                f"{', '.join(unknown)}（允许：{', '.join(PERSONA_COMMENT_PLACEHOLDERS)}）"
            ),
            errors=[
                FieldError("content", "unknown_placeholder", f"未知占位符：{', '.join(unknown)}")
            ],
        )
    if not any(name in PERSONA_CONTEXT_PLACEHOLDERS for name in names):
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail=(
                f"提示词至少需要包含一个上下文占位符：{', '.join(PERSONA_CONTEXT_PLACEHOLDERS)}"
            ),
            errors=[FieldError("content", "missing_context_placeholder", "缺少上下文占位符")],
        )


def validate_prompt_content(purpose: str, template_key: str, content: str) -> None:
    """按 `(purpose, template_key)` 校验正文；非法一律抛 `ApiError(VALIDATION_ERROR)`。"""
    if not is_valid_prompt_combo(purpose, template_key):
        raise _invalid_combination(purpose, template_key)
    if not isinstance(content, str) or not content.strip():
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="模板内容不能为空",
            errors=[FieldError("content", "empty", "模板内容不能为空")],
        )
    if purpose == "report":
        if len(content) > REPORT_TEMPLATE_MAX_CHARS:
            raise ApiError(
                ErrorCode.VALIDATION_ERROR,
                detail=f"模板内容超长（最多 {REPORT_TEMPLATE_MAX_CHARS} 字符）",
                errors=[
                    FieldError("content", "too_long", f"最多 {REPORT_TEMPLATE_MAX_CHARS} 字符")
                ],
            )
        return
    # persona/comment
    if len(content) > PERSONA_PROMPT_MAX_CHARS:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail=f"提示词超长（最多 {PERSONA_PROMPT_MAX_CHARS} 字符）",
            errors=[FieldError("content", "too_long", f"最多 {PERSONA_PROMPT_MAX_CHARS} 字符")],
        )
    _validate_persona_placeholders(content)


__all__ = [
    "PERSONA_COMMENT_DEFAULT_USER_PROMPT",
    "PERSONA_COMMENT_MAX_CHARS",
    "PERSONA_COMMENT_PLACEHOLDERS",
    "PERSONA_COMMENT_PROMPT_VERSION",
    "PERSONA_COMMENT_SYSTEM_PROMPT",
    "PERSONA_COMMENT_USER_MESSAGE_MAX_CHARS",
    "PERSONA_CONTEXT_PLACEHOLDERS",
    "PERSONA_EVIDENCE_BLOCK_MAX_CHARS",
    "PERSONA_PROMPT_MAX_CHARS",
    "PROMPT_TEMPLATE_COMBOS",
    "PROMPT_TEMPLATE_COMBOS_BY_PURPOSE",
    "PromptPurpose",
    "PromptTemplateKey",
    "compute_prompt_hash",
    "ensure_prompt_combo",
    "is_valid_prompt_combo",
    "validate_prompt_content",
]
