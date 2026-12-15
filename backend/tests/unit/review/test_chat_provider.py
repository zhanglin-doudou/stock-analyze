from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Mapping
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
from stock_contracts.chat.dto import ToolResult
from stock_contracts.chat.enums import ChatStatus, ToolName, ToolSource, ToolTrust
from stock_contracts.chat.tools import ToolCall, ToolContext
from stock_review.application.chat.provider import BUILTIN_SPECS, BuiltinToolProvider

pytestmark = pytest.mark.no_db


class _Data:
    def __init__(self) -> None:
        self.calls: list[tuple[ToolName, Mapping[str, Any]]] = []

    async def invoke(self, tool: ToolName, args: Mapping[str, Any]) -> ToolResult:
        self.calls.append((tool, args))
        return ToolResult(
            tool=tool,
            status=ChatStatus.OK,
            data={"items": []},
            row_count=0,
        )


def _ctx() -> ToolContext:
    return ToolContext(
        user_id=uuid.uuid4(),
        request_id="req_1",
        turn_id="trn_1",
        scopes=frozenset({"read"}),
        deadline=10_000.0,
    )


def test_metric_display_uses_percent_for_percent_metrics() -> None:
    """证据展示值：百分比语义 ratio 渲染为 16.16%，无量纲 ratio 保持原始小数。"""
    from stock_review.application.chat.metrics import _display

    assert _display("timing.drawdown", 16_164_708, "ratio", 8) == "16.16%"
    assert _display("perf.win_rate", 55_813_953, "ratio", 8) == "55.81%"
    assert _display("timing.beta", 163_621_923, "ratio", 8) == "1.63621923"
    assert _display("perf.holding_days", 12, "days", 0) == "12"
    assert _display("timing.drawdown", None, "ratio", 8) is None


def test_builtin_specs_are_unique_and_read_only() -> None:
    ids = [spec.id for spec in BUILTIN_SPECS]
    names = [spec.name for spec in BUILTIN_SPECS]
    assert len(ids) == 13
    assert len(set(ids)) == 13
    assert len(set(names)) == 13
    assert all(spec.side_effect == "read" for spec in BUILTIN_SPECS)
    assert all(spec.source is ToolSource.BUILTIN for spec in BUILTIN_SPECS)
    assert all(spec.trust is ToolTrust.LOCAL for spec in BUILTIN_SPECS)
    assert all(spec.mcp_exposed for spec in BUILTIN_SPECS)


def test_trades_query_exposes_flag_enum() -> None:
    """LLM / 执行器都要看到旗标枚举，避免自造 flag code。"""
    spec = next(item for item in BUILTIN_SPECS if item.name == "trades_query")
    flags = spec.input_schema["properties"]["flags"]
    assert flags["type"] == "array"
    assert {"addon_dip", "instant_bottom"} <= set(flags["items"]["enum"])
    contract = spec.contract
    assert contract is not None
    param = next(item for item in contract.params if item.name == "flags")
    assert {"addon_dip", "instant_bottom"} <= set(param.enum)


def test_trades_query_mode_schema_and_contract_are_consistent() -> None:
    """mode 在 input_schema 与 Tool Data Contract 中同源：summary 默认、full 可选。"""
    spec = next(item for item in BUILTIN_SPECS if item.name == "trades_query")
    mode = spec.input_schema["properties"]["mode"]
    assert mode["enum"] == ["summary", "full"]
    assert mode["default"] == "summary"

    contract = spec.contract
    assert contract is not None
    param = next(item for item in contract.params if item.name == "mode")
    assert param.enum == ("summary", "full")
    assert param.default == "summary"

    paths = {field.path for field in contract.outputs}
    assert "items[].amount" in paths
    assert "category_label_summary[].count" in paths


def test_detail_tools_no_longer_expose_limit() -> None:
    """回合/流水/资产表不再暴露 limit，避免模型少取数据导致分析口径不全。"""
    for name in ("assets_query", "trades_query", "rounds_query"):
        spec = next(item for item in BUILTIN_SPECS if item.name == name)
        properties = spec.input_schema.get("properties") or {}
        assert "limit" not in properties, name


async def test_builtin_provider_invokes_facade() -> None:
    data = _Data()
    provider = BuiltinToolProvider(data)
    call = ToolCall(
        call_id="call_1",
        tool_id="builtin.trades_query",
        args={"period": "2026-11"},
    )
    result = await provider.invoke(call, _ctx())
    assert data.calls == [(ToolName.TRADES_QUERY, {"period": "2026-11"})]
    assert result.tool_id == "builtin.trades_query"
    assert result.tool == "trades_query"
    assert result.title == "流水查询"
    assert result.source is ToolSource.BUILTIN
    assert result.trust is ToolTrust.LOCAL


async def test_builtin_provider_rejects_unknown_tool() -> None:
    provider = BuiltinToolProvider(_Data())
    result = await provider.invoke(
        ToolCall(call_id="call_1", tool_id="builtin.nope", args={}),
        _ctx(),
    )
    assert result.status is ChatStatus.ERROR
    assert result.error_code == "TOOL_NOT_ALLOWED"


def test_disabled_builtin_specs_keep_implementation() -> None:
    """板块/归因工具临时下线：spec 仍在（实现保留），但 enabled=False。"""
    disabled = {spec.id for spec in BUILTIN_SPECS if not spec.enabled}
    assert disabled == {"builtin.attribution_summary", "builtin.sector_exposure"}
    assert len(BUILTIN_SPECS) == 13


def test_trades_flag_glossary_is_minimal() -> None:
    from stock_review.application.chat.trades import _flag_glossary

    entries = [
        SimpleNamespace(
            code="instant_bottom",
            label_zh="即时抄底",
            description_zh="盘中低点买入",
            lookahead=True,
        ),
        SimpleNamespace(
            code="first_entry", label_zh="首次建仓", description_zh="首次买入", lookahead=False
        ),
    ]
    assert _flag_glossary(entries) == [
        {
            "code": "instant_bottom",
            "label_zh": "即时抄底",
            "description_zh": "盘中低点买入",
            "lookahead": True,
        },
        {"code": "first_entry", "label_zh": "首次建仓", "description_zh": "首次买入"},
    ]


def test_trades_items_flags_are_code_strings() -> None:
    from stock_review.application.chat.trades import _hit_flag_codes
    from stock_review.trade_flags.service import TradeFlagRecord

    counts: Counter[str] = Counter()
    records = [
        TradeFlagRecord(code="addon_dip", status="hit", reason=None, lookahead=True),
        TradeFlagRecord(code="chase", status="miss", reason=None, lookahead=False),
    ]
    assert _hit_flag_codes(records, counts) == ["addon_dip"]
    assert counts == {"addon_dip": 1}


async def test_rounds_query_uses_index_and_minimal_glossary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回合列表：items 用 index 取代 round_id，flag_glossary 只留中文字段，引用来源同步。"""
    from stock_review.application.chat import rounds as rounds_module
    from stock_review.application.chat._common import ToolContext as ReviewToolContext

    page = SimpleNamespace(
        items=[
            SimpleNamespace(
                round_id="rnd_1",
                security_code="600000",
                security_name="浦发银行",
                status="closed",
                open_date=date(2026, 11, 3),
                close_date=date(2026, 11, 10),
                holding_trading_days=6,
                bucket="short",
                pnl_units=12345,
                return_rate_units=1_234_567,
                flags=["first_entry"],
                status_counts={"hit": 1},
                quality=None,
                rank=1,
            )
        ],
        period="2026-11",
        definition_version="v1",
        bucket_basis="days",
        data_as_of=date(2026, 11, 30),
        flag_glossary=[
            SimpleNamespace(
                code="first_entry",
                label_zh="首次建仓",
                label_en="First entry",
                description_zh="首次买入",
                description_en="First buy",
                kind="item_flag",
            )
        ],
        flag_config=None,
        summary=None,
        next_cursor=None,
        has_more=False,
        missing=[],
    )

    async def _fake_page(*args: Any, **kwargs: Any) -> Any:
        return page

    monkeypatch.setattr(rounds_module, "get_insights_page", _fake_page)
    ctx = ReviewToolContext(
        session=None,  # type: ignore[arg-type]
        user_id=uuid.uuid4(),
        clock=None,  # type: ignore[arg-type]
        market_data=None,  # type: ignore[arg-type]
        sector_data=None,  # type: ignore[arg-type]
        settings=None,  # type: ignore[arg-type]
    )
    result = await rounds_module.run_list(ctx, {"period": "2026-11"}, prefix="c1_")

    data = result.data
    item = data["items"][0]
    assert "round_id" not in item
    assert item["index"] == 0
    assert data["flag_glossary"] == [
        {"code": "first_entry", "label_zh": "首次建仓", "description_zh": "首次买入"}
    ]
    assert result.citations[0].citation_id == "c1_1"
    assert result.citations[0].source_params == {"period": "2026-11", "index": 0}
