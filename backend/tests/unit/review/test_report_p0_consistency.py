"""P0 一致性门禁：报告模板引用工具、工具参数契约、期间覆盖判定。

三个断言目标：
1. 模板里引用的工具都在 `BUILTIN_SPECS` 且未 disabled（attributes/sector 这类下线工具
   不得再被模板引用）；
2. `portfolio_snapshot` 只表示当前快照，契约与 schema 都不接受 `period`；
   `period_summary` 的 period 参数在契约与 schema 中一致；
3. 覆盖闸门的纯函数语义：账单未覆盖本期 → `period_covered=false` + 可执行的 what_to_do。
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from stock_contracts.chat.catalog import TOOL_CONTRACTS, is_tool_enabled
from stock_contracts.chat.tools import ToolContext
from stock_delivery.chat.tools import ToolRegistry
from stock_review.application.chat.provider import BUILTIN_SPECS, BuiltinToolProvider
from stock_review.application.chat.quality import evaluate_period_coverage
from stock_review.metrics.context import parse_period_label

pytestmark = pytest.mark.no_db

_REPO_ROOT = Path(__file__).resolve().parents[4]
_TEMPLATE_DIR = _REPO_ROOT / "config" / "report_templates"
_NON_TOOL_BACKTICKS = frozenset(
    {
        "data_as_of",
        "skill.md",
        "not_found",
        # 模板里的字段/口径标签（不是工具名）。
        "error_code",
        "truncated",
        "non_trading_days",
        "timing.drawdown",
        "window.label_zh",
    }
)
_BACKTICK_RE = re.compile(r"`([a-z][a-z0-9_.]+)`")


def _referenced_tools(text: str) -> set[str]:
    names = {spec.name for spec in BUILTIN_SPECS}
    referenced: set[str] = set()
    for token in _BACKTICK_RE.findall(text):
        if token in _NON_TOOL_BACKTICKS:
            continue
        # `nav_summary.summary.max_drawdown_pct` 这类字段路径不是工具名。
        if "." in token and token.split(".", 1)[0] in names:
            continue
        referenced.add(token)
    return referenced


async def _enabled_tool_names() -> set[str]:
    provider = BuiltinToolProvider(None)  # type: ignore[arg-type]
    registry = ToolRegistry()
    for spec in BUILTIN_SPECS:
        registry.register(spec, provider)
    ctx = ToolContext(
        user_id=uuid4(),
        request_id="consistency-test",
        turn_id=None,
        scopes=frozenset({"read"}),
        deadline=0.0,
    )
    catalog = await registry.snapshot(ctx)
    return {item.spec.name for item in catalog.all()}


@pytest.mark.parametrize("report_type", ["monthly", "annual"])
async def test_report_templates_only_reference_enabled_tools(report_type: str) -> None:
    text = (_TEMPLATE_DIR / f"{report_type}.md").read_text(encoding="utf-8")
    referenced = _referenced_tools(text)
    names = {spec.name for spec in BUILTIN_SPECS}
    enabled = await _enabled_tool_names()

    assert referenced <= names, f"模板引用了未注册工具：{sorted(referenced - names)}"
    assert referenced <= enabled, f"模板引用了已下线工具：{sorted(referenced - enabled)}"
    # 期间口径必须走 period_summary，不再把 period 传给 portfolio_snapshot。
    assert "period_summary" in referenced
    assert not re.search(r"`portfolio_snapshot`（period=", text)


def test_portfolio_snapshot_contract_and_schema_have_no_period() -> None:
    spec = next(item for item in BUILTIN_SPECS if item.name == "portfolio_snapshot")
    properties = spec.input_schema.get("properties") or {}
    # 允许 `view`（证据视图），但仍不接受 period：期间口径只能用 period_summary。
    assert set(properties) == {"view"}
    assert [item.name for item in TOOL_CONTRACTS[spec.id].params] == ["view"]


def test_period_summary_contract_and_schema_agree() -> None:
    spec = next(item for item in BUILTIN_SPECS if item.name == "period_summary")
    assert "period" in (spec.input_schema.get("properties") or {})
    assert spec.input_schema.get("required", []) == []
    contract = TOOL_CONTRACTS[spec.id]
    assert [item.name for item in contract.params] == ["period"]
    assert contract.params[0].required is False
    assert is_tool_enabled(spec)


def _period(label: str = "2026-10"):
    return parse_period_label(label, today=date(2026, 12, 15))


def test_coverage_rejects_bill_ending_before_period() -> None:
    """复现缺陷：2026-10 月报在账单止于 2026-09-23 时不得判为覆盖。"""
    coverage = evaluate_period_coverage(
        period=_period(),
        effective_end=date(2026, 10, 31),
        bill_start=date(2026, 1, 1),
        bill_end=date(2026, 9, 23),
        first_trade_date=date(2026, 1, 5),
        last_trade_date=date(2026, 9, 23),
    )
    assert coverage["period_covered"] is False
    assert coverage["status"] == "insufficient"
    assert "2026-09-23" in str(coverage["reason"])
    assert "2026-10" in str(coverage["what_to_do"])


def test_coverage_requires_bill_to_reach_effective_end() -> None:
    coverage = evaluate_period_coverage(
        period=_period(),
        effective_end=date(2026, 10, 31),
        bill_start=date(2026, 1, 1),
        bill_end=date(2026, 10, 15),
        first_trade_date=date(2026, 1, 5),
        last_trade_date=date(2026, 10, 15),
    )
    assert coverage["period_covered"] is False
    assert "2026-10-31" in str(coverage["reason"])


def test_coverage_rejects_bill_starting_after_period_start() -> None:
    coverage = evaluate_period_coverage(
        period=_period(),
        effective_end=date(2026, 10, 31),
        bill_start=date(2026, 10, 10),
        bill_end=date(2026, 10, 31),
        first_trade_date=date(2026, 10, 10),
        last_trade_date=date(2026, 10, 31),
    )
    assert coverage["period_covered"] is False
    assert "2026-10-10" in str(coverage["reason"])


def test_coverage_ok_when_full_period_covered() -> None:
    coverage = evaluate_period_coverage(
        period=_period(),
        effective_end=date(2026, 10, 31),
        bill_start=date(2026, 1, 1),
        bill_end=date(2026, 11, 5),
        first_trade_date=date(2026, 1, 5),
        last_trade_date=date(2026, 10, 31),
    )
    assert coverage["period_covered"] is True
    assert coverage["status"] == "ok"
    assert coverage["what_to_do"] is None


def test_coverage_marks_partial_period_with_data_cutoff() -> None:
    """年报部分覆盖：本期仍有账单 → 不判失败，给出账单止日作为数据截止。"""
    coverage = evaluate_period_coverage(
        period=parse_period_label("2026", today=date(2026, 12, 15)),
        effective_end=date(2026, 12, 15),
        bill_start=date(2026, 1, 1),
        bill_end=date(2026, 9, 23),
        first_trade_date=date(2026, 1, 5),
        last_trade_date=date(2026, 9, 23),
    )
    assert coverage["period_covered"] is False
    assert coverage["has_period_data"] is True
    assert coverage["data_cutoff"] == "2026-09-23"


def test_coverage_rejects_period_without_any_data() -> None:
    coverage = evaluate_period_coverage(
        period=parse_period_label("2026", today=date(2026, 12, 15)),
        effective_end=date(2026, 12, 15),
        bill_start=date(2025, 1, 1),
        bill_end=date(2025, 12, 31),
        first_trade_date=date(2025, 1, 5),
        last_trade_date=date(2025, 12, 31),
    )
    assert coverage["period_covered"] is False
    assert coverage["has_period_data"] is False
    assert coverage["data_cutoff"] is None


def test_coverage_unknown_without_period() -> None:
    coverage = evaluate_period_coverage(
        period=None,
        effective_end=None,
        bill_start=date(2026, 1, 1),
        bill_end=date(2026, 9, 23),
        first_trade_date=date(2026, 1, 5),
        last_trade_date=date(2026, 9, 23),
    )
    assert coverage["period_covered"] is None
    assert coverage["status"] == "unknown"
    assert coverage["bill_start"] == "2026-01-01"
    assert coverage["bill_end"] == "2026-09-23"
