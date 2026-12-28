"""通用提示词模板契约单测（设计 §8.5/§8.7）：hash 金标与占位符校验。"""

from __future__ import annotations

import hashlib

import pytest
from stock_contracts.errors import ApiError, ErrorCode
from stock_contracts.prompts import (
    PERSONA_COMMENT_DEFAULT_USER_PROMPT,
    PERSONA_COMMENT_PROMPT_VERSION,
    PERSONA_COMMENT_SYSTEM_PROMPT,
    PERSONA_PROMPT_MAX_CHARS,
    compute_prompt_hash,
    validate_prompt_content,
)
from stock_contracts.reports import REPORT_TEMPLATE_MAX_CHARS

pytestmark = pytest.mark.no_db

_DEFAULT_HASH_HEX = "803d8ecfad9c8d323c567a06a9f6f86d58c1df0edf626e1e0499cbcaea1db4ef"


def test_default_prompt_hash_golden() -> None:
    digest = hashlib.sha256(PERSONA_COMMENT_DEFAULT_USER_PROMPT.encode("utf-8")).hexdigest()
    assert digest == _DEFAULT_HASH_HEX
    assert compute_prompt_hash(PERSONA_COMMENT_DEFAULT_USER_PROMPT) == (
        f"sha256:{_DEFAULT_HASH_HEX}"
    )
    assert compute_prompt_hash("abc") == ("sha256:" + hashlib.sha256(b"abc").hexdigest())
    assert PERSONA_COMMENT_PROMPT_VERSION == "persona_comment@1"


def test_system_prompt_is_fixed_text() -> None:
    assert "只使用用户消息中提供的画像上下文" in PERSONA_COMMENT_SYSTEM_PROMPT
    assert "禁止评分、排名" in PERSONA_COMMENT_SYSTEM_PROMPT
    assert "样本不足" in PERSONA_COMMENT_SYSTEM_PROMPT
    assert "不超过 200 字" in PERSONA_COMMENT_SYSTEM_PROMPT


def test_report_validation() -> None:
    validate_prompt_content("report", "monthly", "# 月报\n正文")
    with pytest.raises(ApiError) as exc:
        validate_prompt_content("report", "monthly", "   ")
    assert exc.value.code is ErrorCode.VALIDATION_ERROR
    with pytest.raises(ApiError) as exc:
        validate_prompt_content("report", "annual", "x" * (REPORT_TEMPLATE_MAX_CHARS + 1))
    assert exc.value.code is ErrorCode.VALIDATION_ERROR
    validate_prompt_content("report", "annual", "x" * REPORT_TEMPLATE_MAX_CHARS)


def test_invalid_combo_rejected() -> None:
    for purpose, key in (
        ("report", "comment"),
        ("persona", "monthly"),
        ("report", "weekly"),
        ("other", "comment"),
    ):
        with pytest.raises(ApiError) as exc:
            validate_prompt_content(purpose, key, "正文 {{tags}}")
        assert exc.value.code is ErrorCode.VALIDATION_ERROR


def test_persona_validation_accepts_valid_placeholders() -> None:
    validate_prompt_content("persona", "comment", PERSONA_COMMENT_DEFAULT_USER_PROMPT)
    validate_prompt_content("persona", "comment", "只写证据：{{ evidence }}")
    validate_prompt_content("persona", "comment", "{{  period  }}{{missing}}")
    # 上限边界
    prefix = "{{tags}}"
    validate_prompt_content(
        "persona", "comment", prefix + "a" * (PERSONA_PROMPT_MAX_CHARS - len(prefix))
    )


@pytest.mark.parametrize(
    "content",
    [
        "",
        "   \n ",
        "没有占位符的纯文本",
        "{{period}}",  # 仅期间不算上下文占位符
        "{{tags}}{{unknown}}",
        "{{unknown}}{{sample}}",
        "{{tags",  # 未闭合
        "{{tags}}{{foo",
        "{{tags}}{{}}",
        "a" * (PERSONA_PROMPT_MAX_CHARS + 1) + "{{tags}}",
    ],
)
def test_persona_validation_rejects_bad_content(content: str) -> None:
    with pytest.raises(ApiError) as exc:
        validate_prompt_content("persona", "comment", content)
    assert exc.value.code is ErrorCode.VALIDATION_ERROR
