"""token 整数近似估算（读时计算，仅用于可观测性，不参与计费/校验）。"""

from __future__ import annotations

import json
from typing import Any


def estimate_tokens(text: str) -> int:
    """粗略估算 token 数（整数近似）。

    口径（不引入 float）：
    - CJK 字符（`\\u4e00`–`\\u9fff`）按 1 token/字；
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
