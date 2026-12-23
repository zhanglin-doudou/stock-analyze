from __future__ import annotations

from datetime import date

import pytest
from stock_contracts.chat.dto import Citation, Claim
from stock_delivery.chat.validator import validate

pytestmark = pytest.mark.no_db


def _citation() -> Citation:
    return Citation(
        citation_id="c1_1",
        label="收益",
        value_display="-1,234.56",
        source_endpoint="GET /api/v1/dashboard",
        definition_version="1.0",
        data_as_of=date(2026, 11, 18),
        number=1,
    )


def test_valid_answer_with_marker_and_number() -> None:
    result = validate(
        answer="本月收益 -1,234.56 元 [[1]]",
        claims=[Claim(claim_id="k1", text="本月收益 -1,234.56 元", citation_ids=("c1_1",))],
        citations=[_citation()],
        allow_tokens=["2026-11"],
    )
    assert result.ok, result.errors


def test_unknown_number_and_banned_advice_rejected() -> None:
    result = validate(
        answer="建议买入，目标价 99 元 [[1]]",
        claims=[],
        citations=[_citation()],
    )
    assert not result.ok
    assert any(item.startswith("unknown_number") for item in result.errors)
    assert "banned_advice" in result.errors


def test_number_precision_is_normalized() -> None:
    citation = Citation(
        citation_id="c1_1",
        label="成交价",
        value_display="215.300000",
        source_endpoint="GET /api/v1/trades",
        number=1,
    )
    result = validate(
        answer="成交价 215.30 元 [[1]]",
        claims=[],
        citations=[citation],
    )
    assert result.ok, result.errors


def test_integer_and_decimal_forms_match() -> None:
    citation = Citation(
        citation_id="c1_1",
        label="现金",
        value_display="78000.00",
        source_endpoint="GET /api/v1/dashboard",
        number=1,
    )
    result = validate(answer="现金 78000 元 [[1]]", claims=[], citations=[citation])
    assert result.ok, result.errors


def test_sign_magnitude_is_warning_not_error() -> None:
    citation = Citation(
        citation_id="c1_1",
        label="银行转取",
        value_display="-78000.00",
        source_endpoint="GET /api/v1/trades",
        number=1,
    )
    result = validate(answer="银行转取 78000 元 [[1]]", claims=[], citations=[citation])
    assert result.ok, result.errors
    assert any(item.startswith("sign_relaxed") for item in result.warnings)


def test_ordinals_dates_and_counts_do_not_blocks() -> None:
    result = validate(answer="第 3 笔，11 月 17 日，共 20 笔。", claims=[], citations=[])
    assert result.ok, result.errors
    assert any(item.startswith("nonfinancial_number") for item in result.warnings)


def test_markdown_ordered_list_ordinals_are_not_financial_numbers() -> None:
    """有序列表/小标题的序号（1. 2) 3、）不是业务数字，不能触发 unknown_number。"""
    answer = (
        "当前证据包没有可用数据。\n"
        "1. 请补充时间范围\n"
        "2. 或改问资产概览\n"
        "3、也可以问绩效指标\n"
        "## 3. 小结\n"
    )
    result = validate(answer=answer, claims=[], citations=[])
    assert result.ok, result.errors
    assert any(item.startswith("nonfinancial_number") for item in result.warnings)


def test_line_start_business_number_still_rejected() -> None:
    """放宽只针对列表序号：行首的真实金额仍必须命中白名单。"""
    result = validate(answer="99.99 元是编造的金额。", claims=[], citations=[_citation()])
    assert not result.ok
    assert any(item.startswith("unknown_number") for item in result.errors)


def _ratio_citation(value: str) -> Citation:
    return Citation(
        citation_id="c1_10",
        label="指标 timing.drawdown",
        value_display=value,
        source_endpoint="GET /api/v1/metrics",
        number=1,
    )


def test_rounded_ratio_passes_with_warning() -> None:
    """0.16164708 被模型写成 0.1616（四舍五入）不应整条 fallback。"""
    result = validate(
        answer="今年最大回撤为 0.1616 [[1]]",
        claims=[],
        citations=[_ratio_citation("0.16164708")],
    )
    assert result.ok, result.errors
    assert any(item.startswith("rounded_number") for item in result.warnings)


def test_percent_form_passes_with_warning() -> None:
    """ratio 证据被模型换算成百分比（16.16%）应放行。"""
    result = validate(
        answer="今年最大回撤为 16.16% [[1]]",
        claims=[],
        citations=[_ratio_citation("0.16164708")],
    )
    assert result.ok, result.errors
    assert any(item.startswith("unit_converted_number") for item in result.warnings)


def test_percent_display_evidence_accepts_ratio_form() -> None:
    """证据已是百分比展示值（16.16%），模型写回 0.1616 也应命中。"""
    result = validate(
        answer="今年最大回撤为 0.1616 [[1]]",
        claims=[],
        citations=[_ratio_citation("16.16%")],
    )
    assert result.ok, result.errors


def test_rounding_does_not_admit_wrong_magnitude() -> None:
    """放宽只针对同一个真实数字的写法：量级错误的编造值仍拒。"""
    for answer in ("今年最大回撤为 20.00% [[1]]", "今年最大回撤为 0% [[1]]"):
        result = validate(
            answer=answer,
            claims=[],
            citations=[_ratio_citation("0.16164708")],
        )
        assert not result.ok, answer
        assert any(item.startswith("unknown_number") for item in result.errors)


def test_docs_only_skips_number_and_citation_checks() -> None:
    """仅 RAG 检索的轮次：文档原话里的数字与编号不做白名单校验。"""
    result = validate(
        answer="导入分 3 步，先准备 2024 年 1 月的账单 [[9]]。",
        claims=[Claim(claim_id="k1", text="导入共 3 步", citation_ids=())],
        citations=[],
        check_numbers=False,
        check_citations=False,
    )
    assert result.ok, result.errors
    assert result.warnings == []


def test_docs_only_downgrades_banned_advice_to_warning() -> None:
    """帮助文档的否认句（不提供目标价/不构成买卖建议）在 RAG 轮次只记 warning。"""
    result = validate(
        answer="本工具不提供买入或卖出指令、目标价，也不是投资建议。",
        claims=[],
        citations=[],
        check_numbers=False,
        check_citations=False,
        check_advice=False,
    )
    assert result.ok, result.errors
    assert any(item.startswith("banned_advice_word") for item in result.warnings)
