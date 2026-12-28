"""通用提示词模板默认注册表单测（2026-12-28 通用化）+ 报告模板内容约束。"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest
from stock_contracts.prompts import (
    PERSONA_COMMENT_DEFAULT_USER_PROMPT,
    PERSONA_COMMENT_PLACEHOLDERS,
    PERSONA_COMMENT_SYSTEM_PROMPT,
    PERSONA_PROMPT_MAX_CHARS,
    compute_prompt_hash,
)
from stock_contracts.reports import REPORT_TEMPLATE_MAX_CHARS
from stock_platform.prompt_templates import (
    DEFAULT_RELATIVE_DIR,
    TEMPLATE_FILENAMES,
    prompt_template_descriptor,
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

#: 首屏固定段（固定顺序）；正文标题不必带序号。年报第三节标题为「未来动作」。
_FIRST_SCREEN_HEADINGS = {
    "monthly": ("## 一句话结论", "## 做得好与要改进", "## 下月动作"),
    "annual": ("## 一句话结论", "## 做得好与要改进", "## 未来动作"),
}
_APPENDIX_HEADING = "## 附录：数据来源与口径"


def _default_dir() -> Path:
    return REPO_ROOT / DEFAULT_RELATIVE_DIR


def _report_default(report_type: str, directory: Path | None = None):
    return prompt_template_descriptor(
        directory=directory or _default_dir(),
        purpose="report",
        template_key=report_type,
    )


def _split_sections(content: str) -> tuple[str, str]:
    """按显式标记拆出「取数指令区」与「写作规范区」；标记缺失/重复即失败。"""
    for marker in (_CALL_BEGIN, _CALL_END, _WRITE_BEGIN, _WRITE_END):
        assert content.count(marker) == 1, f"模板分区标记缺失或重复：{marker}"
    call_start = content.index(_CALL_BEGIN) + len(_CALL_BEGIN)
    call = content[call_start : content.index(_CALL_END, call_start)]
    write_start = content.index(_WRITE_BEGIN) + len(_WRITE_BEGIN)
    write = content[write_start : content.index(_WRITE_END, write_start)]
    return call, write


def _split_body_and_appendix(write: str) -> tuple[str, str]:
    """写作区再拆「正文（首屏+正文小节）」与「附录」：附录是字段路径/截断的唯一落点。"""
    assert write.count(_APPENDIX_HEADING) == 1, "附录标题缺失或重复"
    index = write.index(_APPENDIX_HEADING)
    return write[:index], write[index:]


def test_default_templates_exist_and_are_non_empty() -> None:
    templates = {key: _report_default(key) for key in ("monthly", "annual")}
    assert set(templates) == {"monthly", "annual"}
    for template in templates.values():
        assert template.default_content.strip()
        call, write = _split_sections(template.default_content)
        assert "load_report" in call
        assert "不得写进正文" in call
        assert write.strip()
        assert template.variables == ()
        assert template.system_prompt is None
        assert template.max_length == REPORT_TEMPLATE_MAX_CHARS


def test_default_templates_instruct_comparison() -> None:
    monthly = _report_default("monthly")
    annual = _report_default("annual")
    monthly_call, _ = _split_sections(monthly.default_content)
    annual_call, _ = _split_sections(annual.default_content)
    assert "last_month" in monthly_call
    assert "prev_year" in annual_call


def test_write_section_forbids_internal_identifiers() -> None:
    for report_type in ("monthly", "annual"):
        _, write = _split_sections(_report_default(report_type).default_content)
        for phrase in ("不得出现工具名", "字段路径", "英文小写标识", "反引号"):
            assert phrase in write, f"{report_type} 写作规范缺少约束：{phrase}"
        assert "中文业务名" in write
        assert "口径说明" in write


def test_body_examples_have_no_internal_identifiers() -> None:
    """正文（首屏+正文小节）不得出现工具名/字段路径/下划线/点号/反引号。"""
    for report_type in ("monthly", "annual"):
        _, write = _split_sections(_report_default(report_type).default_content)
        body, _ = _split_body_and_appendix(write)
        for tool_id in _TOOL_IDS:
            assert tool_id not in body, f"{report_type} 正文泄露工具名：{tool_id}"
        assert _DOTTED_IDENTIFIER_RE.search(body) is None, f"{report_type} 正文含点号标识"
        assert _SNAKE_IDENTIFIER_RE.search(body) is None, f"{report_type} 正文含下划线标识"
        assert "`" not in body, f"{report_type} 正文含反引号取值字段"
        assert "全历史最大回撤修复 399 天" in write
        assert "最大回撤修复 399 天" in write
        assert "滚动窗口 60 交易日" in write
        assert "区间口径" in write
        assert "历史口径" in write


def test_first_screen_sections_in_order() -> None:
    """首屏固定段顺序不可变，位于收益/回合等正文之前。"""
    for report_type in ("monthly", "annual"):
        _, write = _split_sections(_report_default(report_type).default_content)
        body, _ = _split_body_and_appendix(write)
        positions = [body.find(heading) for heading in _FIRST_SCREEN_HEADINGS[report_type]]
        assert all(index >= 0 for index in positions), f"{report_type} 首屏缺段：{positions}"
        assert positions == sorted(positions), f"{report_type} 首屏顺序不对：{positions}"
        assert body.find("## 收益表现") > positions[-1], f"{report_type} 正文早于首屏"
        assert "净收益" in body
        assert "区间 TWR" in body
        assert "本期最大回撤" in body
        assert "做得好：2 条" in body
        assert "要改进：2 条" in body
        assert "3 条可执行动作" in body
        assert "不超过 60 字" in body


def test_appendix_collects_sources_and_truncation() -> None:
    """附录集中放数据来源、截断/缺失与口径细节。"""
    for report_type in ("monthly", "annual"):
        _, write = _split_sections(_report_default(report_type).default_content)
        _, appendix = _split_body_and_appendix(write)
        for phrase in ("数据来源", "截断与缺失", "口径细节", "数据截止日期", "交易日与休市日"):
            assert phrase in appendix, f"{report_type} 附录缺少：{phrase}"
        body, _ = _split_body_and_appendix(write)
        assert "period_summary." not in body
        assert "nav_summary." not in body


def test_write_section_summarizes_sources_in_chinese() -> None:
    for report_type in ("monthly", "annual"):
        _, write = _split_sections(_report_default(report_type).default_content)
        assert "资产与持仓来自期间资产汇总" in write, report_type
        assert "收益与回撤来自净值区间统计" in write, report_type
        assert "回合与流水来自交易统计" in write, report_type
        assert "交易日与休市日" in write, report_type
        assert "数据截止日期" in write, report_type
        assert "降级或缺失项" in write, report_type


def test_content_hash_is_stable_sha256() -> None:
    monthly = _report_default("monthly")
    expected = "sha256:" + hashlib.sha256(monthly.default_content.encode("utf-8")).hexdigest()
    assert monthly.content_hash == expected
    assert _report_default("monthly").content_hash == expected
    assert compute_prompt_hash("abc") == "sha256:" + hashlib.sha256(b"abc").hexdigest()


def test_persona_comment_default_descriptor() -> None:
    descriptor = prompt_template_descriptor(
        directory=_default_dir(), purpose="persona", template_key="comment"
    )
    assert descriptor.default_content == PERSONA_COMMENT_DEFAULT_USER_PROMPT
    assert descriptor.content_hash == (
        "sha256:494054b833fc81c0ef16a994995a46b96ad0da15cda8f8ae5b5330a5c1cecf4e"
    )
    assert descriptor.system_prompt == PERSONA_COMMENT_SYSTEM_PROMPT
    assert descriptor.variables == PERSONA_COMMENT_PLACEHOLDERS
    assert descriptor.max_length == PERSONA_PROMPT_MAX_CHARS


def test_unknown_type_fails_fast() -> None:
    from stock_contracts.errors import ApiError, ErrorCode

    with pytest.raises(ApiError) as exc:
        prompt_template_descriptor(
            directory=_default_dir(), purpose="report", template_key="weekly"
        )
    assert exc.value.code is ErrorCode.VALIDATION_ERROR


def test_missing_file_fails_fast(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        prompt_template_descriptor(directory=tmp_path, purpose="report", template_key="monthly")


def test_empty_file_fails_fast(tmp_path: Path) -> None:
    (tmp_path / TEMPLATE_FILENAMES["annual"]).write_text("   \n", encoding="utf-8")
    with pytest.raises(ValueError):
        prompt_template_descriptor(directory=tmp_path, purpose="report", template_key="annual")
