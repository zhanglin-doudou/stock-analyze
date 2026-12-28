"""通用提示词模板默认描述符注册表（2026-12-28 人物画像重构设计 §3.3）。

- `report/monthly`、`report/annual`：读 `config/report_templates/{monthly,annual}.md`
  （原 `report_templates.py` 的加载逻辑通用化；文件缺失/为空仍 fail-fast）。
- `persona/comment`：取自 `stock_contracts.prompts` 常量（固定系统提示词 + 默认用户提示词），
  带 5 个占位符与 4000 字上限。
- 统一提供 `default_content` / `content_hash` / `variables` / `system_prompt` / `max_length`。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from stock_contracts.prompts import (
    PERSONA_COMMENT_DEFAULT_USER_PROMPT,
    PERSONA_COMMENT_PLACEHOLDERS,
    PERSONA_COMMENT_SYSTEM_PROMPT,
    PERSONA_PROMPT_MAX_CHARS,
    compute_prompt_hash,
    ensure_prompt_combo,
)
from stock_contracts.reports import REPORT_TEMPLATE_MAX_CHARS

from stock_platform.config import REPO_ROOT, Settings

DEFAULT_RELATIVE_DIR = Path("config") / "report_templates"
TEMPLATE_FILENAMES: Mapping[str, str] = MappingProxyType(
    {"monthly": "monthly.md", "annual": "annual.md"}
)


@dataclass(frozen=True, slots=True)
class PromptTemplateDescriptor:
    """一份默认提示词模板的完整描述。"""

    purpose: str
    template_key: str
    default_content: str
    content_hash: str
    variables: tuple[str, ...]
    system_prompt: str | None
    max_length: int


def prompt_templates_dir(settings: Settings) -> Path:
    """默认报告模板目录：显式配置优先，否则仓库根 `config/report_templates/`。"""
    return settings.report_templates_dir or (REPO_ROOT / DEFAULT_RELATIVE_DIR)


def _load_report_default(directory: Path, template_key: str) -> str:
    filename = TEMPLATE_FILENAMES.get(template_key)
    if filename is None:  # pragma: no cover - ensure_prompt_combo 已先校验
        raise ValueError(f"未知报告模板类型：{template_key!r}")
    path = directory / filename
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"默认报告模板缺失或不可读：{path}（{exc}）") from exc
    if not content.strip():
        raise ValueError(f"默认报告模板为空：{path}")
    return content


def prompt_template_descriptor(
    *, directory: Path, purpose: str, template_key: str
) -> PromptTemplateDescriptor:
    """按 `(purpose, template_key)` 构造默认描述符；非法组合抛 `ApiError`。"""
    ensure_prompt_combo(purpose, template_key)
    if purpose == "report":
        content = _load_report_default(directory, template_key)
        return PromptTemplateDescriptor(
            purpose=purpose,
            template_key=template_key,
            default_content=content,
            content_hash=compute_prompt_hash(content),
            variables=(),
            system_prompt=None,
            max_length=REPORT_TEMPLATE_MAX_CHARS,
        )
    return PromptTemplateDescriptor(
        purpose=purpose,
        template_key=template_key,
        default_content=PERSONA_COMMENT_DEFAULT_USER_PROMPT,
        content_hash=compute_prompt_hash(PERSONA_COMMENT_DEFAULT_USER_PROMPT),
        variables=PERSONA_COMMENT_PLACEHOLDERS,
        system_prompt=PERSONA_COMMENT_SYSTEM_PROMPT,
        max_length=PERSONA_PROMPT_MAX_CHARS,
    )


__all__ = [
    "DEFAULT_RELATIVE_DIR",
    "TEMPLATE_FILENAMES",
    "PromptTemplateDescriptor",
    "prompt_template_descriptor",
    "prompt_templates_dir",
]
