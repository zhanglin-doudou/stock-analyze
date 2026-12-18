"""逐笔入场/退出上下文只读查询（认知策略 P0，API-135/136，T-CS-11）。

设计 `docs/architecture/2026-12-18-cognitive-strategy-data-design.md` §3.9/§5.2：

- API-135 先校验流水归属（跨账号 404），再按场景返回上下文；无上下文行时 200 +
  `status="missing"` + `HOLDINGS_NOT_BUILT`，不伪造数值。
- API-136 按期间/证券/方向分页，默认排除 `orphan`（软删/撤销）行。
- 读路径不写库、不联网、不补拉。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.errors import NotFoundError
from stock_ledger.models import Trade
from stock_ledger.repositories.trades import TradeRepository

from stock_review.application.trade_context import DEFAULT_SCENARIO_HASH
from stock_review.models import TradeContext
from stock_review.repositories.trade_context import TradeContextRepository

HOLDINGS_NOT_BUILT = "HOLDINGS_NOT_BUILT"


@dataclass(frozen=True, slots=True)
class ContextDetail:
    """API-135 单笔上下文（`context=None` 表示尚未构建）。"""

    trade: Trade
    scenario_hash: str
    context: TradeContext | None

    @property
    def missing(self) -> list[dict[str, object]]:
        if self.context is not None:
            return list(self.context.missing)
        return [{"field": "context", "code": HOLDINGS_NOT_BUILT}]


async def get_trade_context_detail(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    trade_id: str,
    scenario_hash: str | None = None,
) -> ContextDetail:
    """按 trade_id 读上下文；流水不存在/跨账号 → 404 `NOT_FOUND`。"""
    trade = await TradeRepository(session).by_id(user_id, trade_id)
    if trade is None:
        raise NotFoundError(detail=f"流水 {trade_id} 不存在")
    resolved_scenario = scenario_hash or DEFAULT_SCENARIO_HASH
    rows = await TradeContextRepository(session).load_for_trade(user_id, trade_id=trade_id)
    matched = next(
        (row for row in rows if row.scenario_hash == resolved_scenario),
        None,
    )
    return ContextDetail(trade=trade, scenario_hash=resolved_scenario, context=matched)


@dataclass(frozen=True, slots=True)
class ContextPage:
    items: list[TradeContext]
    next_cursor: str | None


async def list_trade_contexts(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    date_from: date | None,
    date_to: date | None,
    security_code: str | None,
    side: str | None,
    scenario_hash: str | None,
    status: str | None,
    limit: int,
    cursor: str | None,
) -> ContextPage:
    """API-136 列表；默认不返回 orphan（软删/撤销）行。"""
    rows, next_cursor = await TradeContextRepository(session).page(
        user_id,
        date_from=date_from,
        date_to=date_to,
        security_code=security_code,
        side=side,
        scenario_hash=scenario_hash,
        status=status,
        limit=limit,
        cursor=cursor,
    )
    return ContextPage(items=rows, next_cursor=next_cursor)


__all__ = [
    "HOLDINGS_NOT_BUILT",
    "ContextDetail",
    "ContextPage",
    "get_trade_context_detail",
    "list_trade_contexts",
]
