from __future__ import annotations

from datetime import UTC, datetime

import pytest
from stock_contracts.clock import FrozenClock
from stock_delivery.chat.provider import FakeProvider
from stock_delivery.chat.understanding import UnderstandingService

pytestmark = pytest.mark.no_db


async def test_rule_fallback_period_and_intent() -> None:
    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    result = service.fallback_understanding("本月为什么亏？", {})
    assert result.resolved_query == "本月为什么亏？"
    assert result.period is not None and result.period.value == "2026-11"
    assert result.intents


async def test_parse_resolves_focus_entity() -> None:
    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    result = service.parse(
        '{"intents":["round_detail"],"confidence":0.9,"period":{"kind":"month","value":"2026-11"},'
        '"entities":[{"mention":"它","type":"round","resolved_id":"rnd_1","source":"focus",'
        '"confidence":0.9}],"resolved_query":"2026-11 回合 rnd_1 为什么亏","needs_clarification":false}',
        question="它为什么亏",
        focus={"round_id": "rnd_1"},
    )
    assert result.entities[0].resolved_id == "rnd_1"
    assert result.needs_clarification is False


def test_low_quality_model_output_falls_back_instead_of_clarifying() -> None:
    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    result = service.parse(
        '{"intents":["performance"],"confidence":0.0,"period":{"kind":"month","value":null},'
        '"entities":[],"resolved_query":"","needs_clarification":false}',
        question="本月赚了多少？",
        focus={},
    )
    assert result.needs_clarification is False
    assert result.period is not None and result.period.value == "2026-11"
    assert result.intents[0].value == "portfolio"


def test_profit_question_routes_to_portfolio_assets() -> None:
    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    result = service.fallback_understanding("本月赚了多少？", {})
    assert result.intents[0].value == "portfolio"
    assert result.period is not None and result.period.value == "2026-11"


def test_explicit_portfolio_intent_overrides_model_performance() -> None:
    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    result = service.parse(
        '{"intents":["performance"],"confidence":0.9,"period":{"kind":"month","value":"2026-11"},'
        '"entities":[],"resolved_query":"本月赚了多少","needs_clarification":false}',
        question="本月赚了多少？",
        focus={},
    )
    assert result.intents[0].value == "portfolio"


def test_dip_buying_question_maps_to_flags_and_buy_category() -> None:
    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    result = service.fallback_understanding("今年抄底次数", {})
    assert result.period is not None and result.period.value == "2026"
    assert result.constraints["category"] == "buy"
    assert result.constraints["flags"] == ["addon_dip", "instant_bottom"]


def test_symbolic_period_value_is_replaced_by_rule() -> None:
    """mimo 会返回 value="this_year"；必须纠正成 2026，否则工具参数校验失败。"""
    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    result = service.parse(
        '{"intents":["trades"],"confidence":0.9,'
        '"period":{"kind":"year","value":"this_year","label":"今年"},'
        '"entities":[],"constraints":{},"resolved_query":"今年抄底次数",'
        '"needs_clarification":false}',
        question="今年抄底次数",
        focus={},
    )
    assert result.period is not None and result.period.value == "2026"


def test_model_flags_constraint_is_whitelisted() -> None:
    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    result = service.parse(
        '{"intents":["trades"],"confidence":0.9,"period":{"kind":"year","value":"2026"},'
        '"entities":[],"constraints":{"flags":["addon_dip","made_up_flag"]},'
        '"resolved_query":"今年抄底次数","needs_clarification":false}',
        question="今年抄底次数",
        focus={},
    )
    # 命中「抄底」时以规则映射为准，模型多给的旗标被收敛。
    assert result.constraints["flags"] == ["addon_dip", "instant_bottom"]


def test_top_loss_question_routes_to_rounds() -> None:
    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    result = service.fallback_understanding("这个月亏损最多的股票是哪一个", {})
    assert result.intents[0].value == "rounds"


def test_object_shaped_intents_are_repaired_and_logged() -> None:
    from structlog.testing import capture_logs

    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    with capture_logs() as logs:
        result = service.parse(
            '{"intents":[{"name":"trades","params":{"filter":"loss"}}],'
            '"confidence":0.9,"period":{"kind":"month","value":"2026-11"},'
            '"entities":[],"resolved_query":"本月亏损最多","needs_clarification":false}',
            question="这个月亏损最多的股票是哪一个",
            focus={},
        )
    assert result.intents[0].value == "rounds"
    assert any(
        item.get("event") == "chat.llm.bad_response" and item.get("recovered") is True
        for item in logs
    )


def test_count_only_question_skips_citations() -> None:
    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    result = service.fallback_understanding("今年抄底次数", {})
    assert result.needs_citations is False


def test_amount_question_needs_citations() -> None:
    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    result = service.fallback_understanding("本月赚了多少", {})
    assert result.needs_citations is True


def test_model_needs_citations_hint_is_used() -> None:
    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    result = service.parse(
        '{"intents":["trades"],"confidence":0.9,"period":{"kind":"year","value":"2026"},'
        '"entities":[],"resolved_query":"今年抄底次数","needs_clarification":false,'
        '"needs_citations":true}',
        question="今年抄底次数",
        focus={},
    )
    assert result.needs_citations is True


def test_operations_question_routes_to_trades_with_period() -> None:
    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    result = service.fallback_understanding("我这个月有哪些操作", {})
    assert result.intents[0].value == "trades"
    assert result.period is not None
    assert result.period.value == "2026-11"


def test_model_null_month_period_is_filled_from_question() -> None:
    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    result = service.parse(
        '{"intents":["trades"],"confidence":0.9,"period":{"kind":"month","value":null,"label":"本月"},'
        '"entities":[],"resolved_query":"本月有哪些操作","needs_clarification":false}',
        question="本月有哪些操作",
        focus={},
    )
    assert result.period is not None
    assert result.period.value == "2026-11"


def test_rule_constraints_are_exposed_for_planner() -> None:
    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    result = service.fallback_understanding("这个月亏损最多的前5只股票", {})
    assert result.constraints["sort"] == "pnl"
    assert result.constraints["sort_dir"] == "asc"
    # 2026-12-15：明细工具取消 limit，理解层不再产出该约束。
    assert "limit" not in result.constraints


@pytest.mark.parametrize(
    ("question", "expected"),
    (
        ("本月买入的流水", "buy"),
        ("这个月卖出方向的操作", "sell"),
        ("本月利息有多少", "interest"),
        ("今年分红到账多少", "dividend"),
    ),
)
def test_category_keywords_map_to_bill_category(question: str, expected: str) -> None:
    service = UnderstandingService(FakeProvider(), FrozenClock(datetime(2026, 11, 20, tzinfo=UTC)))
    result = service.fallback_understanding(question, {})
    assert result.constraints["category"] == expected
    assert any(intent.value == "trades" for intent in result.intents)
