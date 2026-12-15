"""默认报告模板加载器单测（TR-4.1）+ 输出命名规范（AC-16）。"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest
from stock_platform.report_templates import (
    DEFAULT_RELATIVE_DIR,
    TEMPLATE_FILENAMES,
    compute_skill_hash,
    load_default_template,
    load_default_templates,
)

REPO_ROOT = Path(__file__).resolve().parents[4]

pytestmark = pytest.mark.no_db

_CALL_BEGIN = "<!-- report-skill:call-instructions:begin -->"
_CALL_END = "<!-- report-skill:call-instructions:end -->"
_WRITE_BEGIN = "<!-- report-skill:writing-rules:begin -->"
_WRITE_END = "<!-- report-skill:writing-rules:end -->"

#: 报告正文不得出现的工具标识（取数指令区允许）。
_TOOL_IDS = (
    "portfolio_snapshot",
    "performance_metrics",
    "nav_summary",
    "rounds_query",
    "trades_query",
    "attribution_summary",
    "sector_exposure",
    "data_quality",
    "load_report",
)
_DOTTED_IDENTIFIER_RE = re.compile(r"\b[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+\b")
_SNAKE_IDENTIFIER_RE = re.compile(r"\b[a-z]+_[a-z0-9_]+\b")


def _default_dir() -> Path:
    return REPO_ROOT / DEFAULT_RELATIVE_DIR


def _split_sections(content: str) -> tuple[str, str]:
    """按显式标记拆出「取数指令区」与「写作规范区」；标记缺失/重复即失败。"""
    for marker in (_CALL_BEGIN, _CALL_END, _WRITE_BEGIN, _WRITE_END):
        assert content.count(marker) == 1, f"模板分区标记缺失或重复：{marker}"
    call_start = content.index(_CALL_BEGIN) + len(_CALL_BEGIN)
    call = content[call_start : content.index(_CALL_END, call_start)]
    write_start = content.index(_WRITE_BEGIN) + len(_WRITE_BEGIN)
    write = content[write_start : content.index(_WRITE_END, write_start)]
    return call, write


def test_default_templates_exist_and_are_non_empty() -> None:
    templates = load_default_templates(_default_dir())
    assert set(templates) == {"monthly", "annual"}
    for template in templates.values():
        assert template.content.strip()
        call, write = _split_sections(template.content)
        assert "load_report" in call
        assert "不得写进正文" in call
        assert write.strip()


def test_default_templates_instruct_comparison() -> None:
    monthly = load_default_template(_default_dir(), "monthly")
    annual = load_default_template(_default_dir(), "annual")
    monthly_call, _ = _split_sections(monthly.content)
    annual_call, _ = _split_sections(annual.content)
    assert "last_month" in monthly_call
    assert "prev_year" in annual_call


def test_write_section_forbids_internal_identifiers() -> None:
    for report_type, template in load_default_templates(_default_dir()).items():
        _, write = _split_sections(template.content)
        for phrase in ("不得出现工具名", "字段路径", "英文小写标识", "反引号"):
            assert phrase in write, f"{report_type} 写作规范缺少约束：{phrase}"
        assert "中文业务名" in write
        assert "口径说明" in write


def test_write_section_examples_have_no_internal_identifiers() -> None:
    for report_type, template in load_default_templates(_default_dir()).items():
        _, write = _split_sections(template.content)
        for tool_id in _TOOL_IDS:
            assert tool_id not in write, f"{report_type} 写作规范泄露工具名：{tool_id}"
        assert _DOTTED_IDENTIFIER_RE.search(write) is None, f"{report_type} 写作规范含点号标识"
        assert _SNAKE_IDENTIFIER_RE.search(write) is None, f"{report_type} 写作规范含下划线标识"
        assert "`" not in write, f"{report_type} 写作规范含反引号取值字段"
        assert "全历史最大回撤修复 399 天" in write
        assert "最大回撤修复 399 天" in write
        assert "滚动窗口 60 交易日" in write
        assert "区间口径" in write
        assert "历史口径" in write


def test_write_section_summarizes_sources_in_chinese() -> None:
    for report_type, template in load_default_templates(_default_dir()).items():
        _, write = _split_sections(template.content)
        assert "资产与持仓来自期间资产汇总" in write, report_type
        assert "收益与回撤来自净值区间统计" in write, report_type
        assert "回合与流水来自交易统计" in write, report_type
        assert "交易日与休市日" in write, report_type
        assert "数据截止日期" in write, report_type
        assert "降级或缺失项" in write, report_type


def test_skill_hash_is_stable_sha256() -> None:
    monthly = load_default_template(_default_dir(), "monthly")
    expected = "sha256:" + hashlib.sha256(monthly.content.encode("utf-8")).hexdigest()
    assert monthly.skill_hash == expected
    # 再次加载 hash 稳定
    assert load_default_template(_default_dir(), "monthly").skill_hash == expected
    assert compute_skill_hash("abc") == "sha256:" + hashlib.sha256(b"abc").hexdigest()


def test_unknown_type_fails_fast() -> None:
    with pytest.raises(ValueError):
        load_default_template(_default_dir(), "weekly")


def test_missing_file_fails_fast(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        load_default_template(tmp_path, "monthly")


def test_empty_file_fails_fast(tmp_path: Path) -> None:
    (tmp_path / TEMPLATE_FILENAMES["annual"]).write_text("   \n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_default_template(tmp_path, "annual")
