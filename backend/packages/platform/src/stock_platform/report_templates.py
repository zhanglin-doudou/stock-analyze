"""默认报告 skill.md 模板加载（2026-12-13 报告设计）。

从 `config/report_templates/{monthly,annual}.md` 读取内置默认模板，并计算
sha256 内容哈希 `skill_hash`（模板乐观锁与报告快照共用同一算法）。

约定：
- 文件缺失 / 为空 / 未知类型一律 fail-fast（`ValueError`），绝不静默返回空模板，
  否则会生成「看似成功实则空正文」的报告。
- 目录默认 `config/report_templates/`，`REPORT_TEMPLATES_DIR` 可覆盖。
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from stock_platform.config import REPO_ROOT, Settings

DEFAULT_RELATIVE_DIR = Path("config") / "report_templates"
TEMPLATE_FILENAMES: Mapping[str, str] = MappingProxyType(
    {"monthly": "monthly.md", "annual": "annual.md"}
)


@dataclass(frozen=True, slots=True)
class ReportTemplate:
    """一份生效模板：类型、正文与内容哈希。"""

    type: str
    content: str
    skill_hash: str


def compute_skill_hash(content: str) -> str:
    """skill.md 内容哈希：`sha256:<hex>`（与 API-Catalog 的 skill_hash 格式一致）。"""
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def report_templates_dir(settings: Settings) -> Path:
    """默认模板目录：显式配置优先，否则仓库根 `config/report_templates/`。"""
    return settings.report_templates_dir or (REPO_ROOT / DEFAULT_RELATIVE_DIR)


def load_default_template(directory: Path, report_type: str) -> ReportTemplate:
    filename = TEMPLATE_FILENAMES.get(report_type)
    if filename is None:
        raise ValueError(f"未知报告类型：{report_type!r}（可选 {sorted(TEMPLATE_FILENAMES)}）")
    path = directory / filename
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"默认报告模板缺失或不可读：{path}（{exc}）") from exc
    if not content.strip():
        raise ValueError(f"默认报告模板为空：{path}")
    return ReportTemplate(
        type=report_type,
        content=content,
        skill_hash=compute_skill_hash(content),
    )


def load_default_templates(directory: Path) -> dict[str, ReportTemplate]:
    """加载全部默认模板（monthly / annual）；任一缺失即抛 `ValueError`。"""
    return {
        report_type: load_default_template(directory, report_type)
        for report_type in TEMPLATE_FILENAMES
    }


__all__ = [
    "DEFAULT_RELATIVE_DIR",
    "TEMPLATE_FILENAMES",
    "ReportTemplate",
    "compute_skill_hash",
    "load_default_template",
    "load_default_templates",
    "report_templates_dir",
]
