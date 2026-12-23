from __future__ import annotations

import json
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
    assert len(ids) == 15
    assert len(set(ids)) == 15
    assert len(set(names)) == 15
    assert all(spec.side_effect == "read" for spec in BUILTIN_SPECS)
    assert all(spec.source is ToolSource.BUILTIN for spec in BUILTIN_SPECS)
    assert all(spec.trust is ToolTrust.LOCAL for spec in BUILTIN_SPECS)
    # docs_search 仅内置（D-1），不对 MCP 暴露；其余内置工具仍对外暴露。
    exposed = {spec.name: spec.mcp_exposed for spec in BUILTIN_SPECS}
    assert exposed.pop("docs_search") is False
    assert all(exposed.values())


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
    """板块/归因工具临时下线：spec 仍在（实现保留），但 enabled=False。

    docs_search（帮助文档）已启用，不再属于下线集合。
    """
    disabled = {spec.id for spec in BUILTIN_SPECS if not spec.enabled}
    assert disabled == {"builtin.attribution_summary", "builtin.sector_exposure"}
    assert len(BUILTIN_SPECS) == 15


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


ROUND_ITEM_KEYS = {
    "pnl",
    "rank",
    "index",
    "open_date",
    "security_name",
    "return_rate_pct",
    "holding_trading_days",
}


def _round_page(items: list[Any]) -> SimpleNamespace:
    return SimpleNamespace(
        items=items,
        period="2026-05",
        definition_version="v1",
        bucket_basis="days",
        data_as_of=date(2026, 5, 31),
        flag_glossary=[
            SimpleNamespace(
                code="chase",
                label_zh="追涨",
                label_en="Chase",
                description_zh="盘中追高买入",
                description_en="Buy high",
                kind="item_flag",
            ),
            SimpleNamespace(
                code="first_entry",
                label_zh="首次建仓",
                label_en="First entry",
                description_zh="首次买入",
                description_en="First buy",
                kind="item_flag",
            ),
        ],
        flag_config=None,
        summary=None,
        next_cursor=None,
        has_more=False,
        missing=[],
    )


def _round_item(**overrides: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "round_id": "rnd_1",
        "security_code": "600201",
        "security_name": "N惠康",
        "status": "closed",
        "open_date": date(2026, 5, 18),
        "close_date": date(2026, 5, 22),
        "holding_trading_days": 4,
        "bucket": "scalp",
        "pnl_units": 4_082_781,
        "return_rate_units": 153_320_000,
        "flags": ["chase", "first_entry"],
        "status_counts": {"chase": 1},
        "quality": None,
        "rank": 2,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _review_ctx() -> Any:
    from stock_review.application.chat._common import ToolContext as ReviewToolContext

    return ReviewToolContext(
        session=None,  # type: ignore[arg-type]
        user_id=uuid.uuid4(),
        clock=None,  # type: ignore[arg-type]
        market_data=None,  # type: ignore[arg-type]
        sector_data=None,  # type: ignore[arg-type]
        settings=None,  # type: ignore[arg-type]
    )


async def test_rounds_query_items_have_exactly_seven_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回合列表：items 严格 7 字段，index 为 0 基下标、rank 保持排名、展示格式不变。"""
    from stock_review.application.chat import rounds as rounds_module

    page = _round_page(
        [
            _round_item(),
            _round_item(
                round_id="rnd_2",
                security_code="600000",
                security_name="浦发银行",
                open_date=date(2026, 5, 6),
                close_date=None,
                holding_trading_days=None,
                bucket="short",
                pnl_units=-50_000,
                return_rate_units=-1_000_000,
                flags=[],
                status_counts={},
                rank=1,
            ),
        ]
    )

    async def _fake_page(*args: Any, **kwargs: Any) -> Any:
        return page

    monkeypatch.setattr(rounds_module, "get_insights_page", _fake_page)
    result = await rounds_module.run_list(_review_ctx(), {"period": "2026-05"}, prefix="c1_")

    items = result.data["items"]
    assert [set(item) for item in items] == [ROUND_ITEM_KEYS, ROUND_ITEM_KEYS]
    first, second = items
    assert first == {
        "pnl": "40827.81",
        "rank": 2,
        "index": 0,
        "open_date": "2026-05-18",
        "security_name": "N惠康",
        "return_rate_pct": "153.32%",
        "holding_trading_days": 4,
    }
    assert second["index"] == 1
    assert second["rank"] == 1
    assert second["return_rate_pct"] == "-1.00%"

    # 聚合统计仍从内部完整回合数据计算，不随 items 收敛而丢失。
    assert result.data["flag_glossary"] == [
        {"code": "chase", "label_zh": "追涨", "description_zh": "盘中追高买入"},
        {"code": "first_entry", "label_zh": "首次建仓", "description_zh": "首次买入"},
    ]
    assert [citation.citation_id for citation in result.citations] == ["c1_1", "c1_2"]
    assert [citation.source_params["index"] for citation in result.citations] == [0, 1]


async def test_rounds_query_empty_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """空结果：items/flag_glossary/citations 都为空，不报错。"""
    from stock_review.application.chat import rounds as rounds_module

    async def _fake_page(*args: Any, **kwargs: Any) -> Any:
        return _round_page([])

    monkeypatch.setattr(rounds_module, "get_insights_page", _fake_page)
    result = await rounds_module.run_list(_review_ctx(), {"period": "2026-05"}, prefix="c1_")

    assert result.data["items"] == []
    assert result.data["flag_glossary"] == []
    assert result.citations == ()
    assert result.row_count == 0


async def test_rounds_query_items_are_smaller_than_legacy_projection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """输出字符数下降：7 字段投影明显小于旧版逐回合全字段。"""
    from stock_review.application.chat import rounds as rounds_module

    page = _round_page([_round_item(), _round_item(round_id="rnd_2", rank=1)])

    async def _fake_page(*args: Any, **kwargs: Any) -> Any:
        return page

    monkeypatch.setattr(rounds_module, "get_insights_page", _fake_page)
    result = await rounds_module.run_list(_review_ctx(), {"period": "2026-05"}, prefix="c1_")

    legacy_items = [
        {
            "index": index,
            "security_code": item.security_code,
            "security_name": item.security_name,
            "status": item.status,
            "open_date": item.open_date.isoformat(),
            "close_date": item.close_date.isoformat() if item.close_date else None,
            "holding_trading_days": item.holding_trading_days,
            "bucket": item.bucket,
            "pnl": "40827.81",
            "return_rate_pct": "153.32%",
            "flags": item.flags,
            "status_counts": item.status_counts,
            "quality": item.quality,
            "rank": item.rank,
        }
        for index, item in enumerate(page.items)
    ]
    new_chars = len(json.dumps(result.data["items"], ensure_ascii=False))
    legacy_chars = len(json.dumps(legacy_items, ensure_ascii=False))
    assert new_chars < legacy_chars
