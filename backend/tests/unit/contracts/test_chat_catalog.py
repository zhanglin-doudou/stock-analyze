from __future__ import annotations

import pytest
from stock_contracts.chat.catalog import (
    CAPABILITY_CATALOG,
    CONSTRAINT_KEYS,
    CONSTRAINTS_SCHEMA,
    DOMAIN_CATALOG,
    INTENT_CATALOG,
    SUGGESTION_CASES,
    TOOL_CONTRACTS,
    MetricCatalogEntry,
    attach_contracts,
    get_capability,
    get_constraint,
    get_intent,
    get_tool_contract,
    intent_capabilities,
    normalize_constraints,
    render_capability_catalog,
    render_constraints_for_prompt,
    render_intent_catalog_for_prompt,
    render_metric_catalog,
)
from stock_contracts.chat.enums import ToolSource
from stock_contracts.chat.tools import ToolSpec

pytestmark = pytest.mark.no_db


def test_catalog_cardinalities() -> None:
    """设计 §1/§2/§3/§4：15 意图（含 unknown）/ 14 能力 / 15 约束 / 15 工具契约。"""
    assert len(INTENT_CATALOG) == 15
    assert len(CAPABILITY_CATALOG) == 14
    assert len(CONSTRAINTS_SCHEMA) == 15
    assert len(CONSTRAINT_KEYS) == 15
    assert len(TOOL_CONTRACTS) == 15
    # 编码唯一
    assert len({s.code for s in INTENT_CATALOG}) == 15
    assert len({s.code for s in CAPABILITY_CATALOG}) == 14
    assert len({s.key for s in CONSTRAINTS_SCHEMA}) == 15


def test_intent_catalog_invariants() -> None:
    capability_codes = {s.code for s in CAPABILITY_CATALOG}
    domain_codes = {s.code for s in DOMAIN_CATALOG}
    intent_codes = {s.code for s in INTENT_CATALOG}
    for spec in INTENT_CATALOG:
        assert spec.label and spec.definition and spec.when_to_use
        assert set(spec.capabilities) <= capability_codes, spec.code
        assert spec.domain in domain_codes, spec.code
        # 易混问题的目标意图必须存在
        for _question, target in spec.counter_examples:
            assert target in intent_codes, (spec.code, target)


def test_capability_catalog_invariants() -> None:
    capability_codes = {s.code for s in CAPABILITY_CATALOG}
    tool_ids = set(TOOL_CONTRACTS)
    for spec in CAPABILITY_CATALOG:
        assert spec.label and spec.definition and spec.unit_of_data
        for provider in spec.providers:
            # 内置能力的提供方必须有数据契约；外部（空 providers，如行情）由 MCP 提供
            assert provider in tool_ids, (spec.code, provider)
        if spec.fallback is not None:
            assert spec.fallback in capability_codes, (spec.code, spec.fallback)


def test_render_helpers_emit_expected_tokens() -> None:
    intent_text = render_intent_catalog_for_prompt()
    assert "portfolio" in intent_text
    assert "胜率怎么算" in intent_text  # metric_explain 正例
    assert "易混" in intent_text

    constraint_text = render_constraints_for_prompt()
    assert "sort" in constraint_text
    assert "limit" not in constraint_text  # 2026-12-15：明细工具取消 limit，约束同步下线
    assert "taxonomy" in constraint_text
    # 枚举必须下发具体取值，避免模型自造参数值。
    assert "flags" in constraint_text
    assert "addon_dip" in constraint_text
    assert "instant_bottom" in constraint_text


def test_normalize_constraints_whitelist_and_value_range() -> None:
    raw = {
        "sort": "pnl",  # 合法枚举
        "sort_dir": "sideways",  # 非法枚举 → 丢弃
        "taxonomy": "industry",  # 合法
        "evil_key": "injected",  # 非白名单 → 丢弃
        "empty": "",  # 空值 → 丢弃
        "none": None,  # None → 丢弃
        "metric_id": "perf.win_rate",  # 自由字符串，保留
    }
    out = normalize_constraints(raw)
    assert out == {
        "sort": "pnl",
        "taxonomy": "industry",
        "metric_id": "perf.win_rate",
    }


def test_normalize_constraints_flags_array() -> None:
    # 数组 / 逗号串都接受；非法 code 丢弃；去重由调用侧决定。
    assert normalize_constraints({"flags": ["addon_dip", "instant_bottom"]}) == {
        "flags": ["addon_dip", "instant_bottom"]
    }
    assert normalize_constraints({"flags": "addon_dip,nope"}) == {"flags": ["addon_dip"]}
    assert normalize_constraints({"flags": []}) == {}
    assert normalize_constraints({"flags": "nope"}) == {}


def test_trade_flag_constants_mirror_core() -> None:
    """contracts 层不能依赖 core，故镜像一份旗标枚举；防止两处漂移。"""
    from stock_contracts.chat.catalog import (
        TRADE_FLAG_FILTER_LABELS,
        TRADE_FLAG_FILTER_VALUES,
    )
    from stock_core.trade_flags.definitions import TRADE_FLAG_DEFINITIONS

    core_codes = tuple(item.code for item in TRADE_FLAG_DEFINITIONS)
    core_labels = {item.code: item.label_zh for item in TRADE_FLAG_DEFINITIONS}
    assert core_codes == TRADE_FLAG_FILTER_VALUES
    assert core_labels == TRADE_FLAG_FILTER_LABELS


def test_normalize_constraints_drops_removed_limit() -> None:
    # 2026-12-15：limit 不再是约束白名单键，任何来源的 limit 都必须被丢弃。
    assert normalize_constraints({"limit": "50"}) == {}
    assert normalize_constraints({"limit": 5}) == {}


def test_help_docs_catalog_wiring() -> None:
    """帮助文档检索（T-HC-01）：意图→能力→工具契约→建议问法四处同源。"""
    intent = get_intent("help_docs")
    assert intent is not None
    assert intent.capabilities == ("docs.read",)

    capability = get_capability("docs.read")
    assert capability is not None
    assert capability.providers == ("builtin.docs_search",)

    contract = get_tool_contract("builtin.docs_search")
    assert contract is not None
    params = {param.name: param for param in contract.params}
    assert params["query"].type == "string" and params["query"].required
    assert params["top_n"].type == "integer" and params["top_n"].default == 5
    paths = {field.path for field in contract.outputs}
    assert {"hits[].heading_path", "hits[].snippet", "missing", "data_as_of"} <= paths
    assert "账单导入第三步怎么选类型？" in SUGGESTION_CASES


def test_getters() -> None:
    assert get_intent("portfolio") is not None
    assert get_intent("nope") is None
    assert get_capability("metrics.read") is not None
    assert get_constraint("limit") is None
    assert get_tool_contract("builtin.portfolio_snapshot") is not None
    assert get_tool_contract("builtin.does_not_exist") is None
    assert "portfolio.read" in intent_capabilities("portfolio")
    assert intent_capabilities("unknown_intent") == ()


def test_attach_contracts_mounts_by_id() -> None:
    def _spec(tool_id: str) -> ToolSpec:
        return ToolSpec(
            id=tool_id,
            name=tool_id.removeprefix("builtin."),
            title=tool_id,
            description=tool_id,
            when_to_use=tool_id,
            input_schema={"type": "object"},
            capabilities=("portfolio.read",),
            source=ToolSource.BUILTIN,
        )

    matched = _spec("builtin.portfolio_snapshot")
    unmatched = _spec("builtin.unknown_tool")
    attached = attach_contracts((matched, unmatched))
    assert attached[0].contract is get_tool_contract("builtin.portfolio_snapshot")
    assert attached[1].contract is None  # 无契约的 spec 原样保留


def test_render_metric_catalog() -> None:
    assert render_metric_catalog(()) == ""
    entries = (
        MetricCatalogEntry(
            id="perf.win_rate", label="胜率", unit="pct", domain="perf", meaning="盈利回合占比"
        ),
        MetricCatalogEntry(id="perf.max_drawdown", label="最大回撤", unit="pct", domain="perf"),
    )
    text = render_metric_catalog(entries)
    assert "perf.win_rate" in text
    assert "盈利回合占比" in text  # meaning 渲染
    assert "## 可选指标 id" in text


def test_rounds_query_contract_items_are_minimal() -> None:
    """rounds_query 契约与实现同源：items[] 只声明 7 个展示字段，聚合字段保留。"""
    contract = get_tool_contract("builtin.rounds_query")
    assert contract is not None
    item_paths = {field.path for field in contract.outputs if field.path.startswith("items[].")}
    assert item_paths == {
        "items[].pnl",
        "items[].rank",
        "items[].index",
        "items[].open_date",
        "items[].security_name",
        "items[].return_rate_pct",
        "items[].holding_trading_days",
    }
    summary_paths = {field.path for field in contract.outputs if field.path.startswith("summary.")}
    assert {"summary.closed", "summary.win_rate_pct"} <= summary_paths


def test_render_capability_catalog_consistency() -> None:
    """API-120：建议提问 → 意图示例、工具 → 数据契约，三份 catalog 同源一致。"""
    payload = render_capability_catalog(())
    assert payload["suggestions"] == list(SUGGESTION_CASES)
    assert payload["limits"]["can_advice"] is False
    assert payload["limits"]["advice_note"]

    examples = {
        example
        for domain in payload["domains"]
        for intent in domain["intents"]
        for example in intent["examples"]
    }
    for suggestion in SUGGESTION_CASES:
        assert suggestion in examples, suggestion

    # unknown 是兜底，不对用户展示；advice 显示但标记不可用。
    intent_codes = {intent["code"] for domain in payload["domains"] for intent in domain["intents"]}
    assert "unknown" not in intent_codes
    assert "advice" in intent_codes
    advice = next(
        intent
        for domain in payload["domains"]
        for intent in domain["intents"]
        if intent["code"] == "advice"
    )
    assert advice["available"] is False

    # 未传 specs 时仍可从 TOOL_CONTRACTS 输出内置工具，且都有示例问法。
    # 2026-12-15：板块/归因工具下线，不再出现在能力目录；契约保留便于恢复。
    tool_ids = {tool["tool_id"] for tool in payload["tools"]}
    assert len(TOOL_CONTRACTS) == 15
    assert "builtin.sector_exposure" not in tool_ids
    assert "builtin.attribution_summary" not in tool_ids
    # docs_search 在 T-HC-01 只预注册契约（enabled=False），尚未进 API 能力目录。
    assert "builtin.docs_search" in tool_ids
    assert len(payload["tools"]) == 13
    for tool in payload["tools"]:
        assert tool["answers"] and tool["user_examples"]
