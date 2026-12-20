"""重置幂等：seed-reset/db-truncate 不得清掉迁移 0038 的 legacy 基准别名（H-r3-01）。"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from stock_api.cli import _RESET_EXCLUDE, _reset_business_data
from stock_contracts.benchmark import (
    DEFAULT_USER_BENCHMARK_ID,
    LEGACY_BENCHMARK_BAR_SYMBOLS,
    LEGACY_BENCHMARK_IDS,
)


async def _legacy_count(engine: AsyncEngine) -> int:
    async with engine.connect() as conn:
        return int(
            (
                await conn.execute(
                    text("select count(*) from market.instrument where instrument_id = any(:ids)"),
                    {"ids": list(LEGACY_BENCHMARK_IDS)},
                )
            ).scalar_one()
        )


def test_reset_excludes_instrument_tables() -> None:
    assert ("market", "instrument") in _RESET_EXCLUDE
    assert ("market", "instrument_sync_state") in _RESET_EXCLUDE


def test_default_and_legacy_have_bar_symbol_fallback() -> None:
    # H-r3-01「别名永不墓碑」：_sync_benchmark 对默认/历史别名绝不 not_found——
    # 即使目录行缺失也回退内置代理行情键。
    assert DEFAULT_USER_BENCHMARK_ID in LEGACY_BENCHMARK_BAR_SYMBOLS
    assert set(LEGACY_BENCHMARK_IDS) <= set(LEGACY_BENCHMARK_BAR_SYMBOLS)


async def test_reset_twice_preserves_legacy_aliases(owner_engine: AsyncEngine) -> None:
    # 迁移 0038 seed 了 3 条 legacy 别名；清库两次仍应为 3（Alembic 不重跑）。
    assert await _legacy_count(owner_engine) == 3
    await _reset_business_data()
    assert await _legacy_count(owner_engine) == 3
    await _reset_business_data()
    assert await _legacy_count(owner_engine) == 3
