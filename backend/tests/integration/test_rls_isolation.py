"""双层隔离直连库验证（Architecture §14.3）。

用 `stock_app`（非 owner、NOBYPASSRLS）角色 + `SET LOCAL app.user_id`，验证 RLS 真正生效：
  (a) A 的租户会话读不到 B 的行；
  (b) 未设置 `app.user_id` 时读到 0 行（默认拒绝）；
  (c) 连接归还连接池后再取出的连接无残留 `app.user_id`（防串号）；
  (d) `stock_app` 不能执行 DDL（最小权限）。
"""

from __future__ import annotations

import uuid
from datetime import date

import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from stock_platform.config import Settings

pytestmark = [pytest.mark.integration, pytest.mark.isolation]


async def _seed_trade(engine: AsyncEngine, user_id: uuid.UUID, code: str) -> None:
    """以 owner 直插一条明细（owner 不受 RLS 约束，用于准备两侧数据）。"""
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into ledger.trade (id, user_id, trade_date, security_code, "
                "security_name, side, quantity_units, price_units, amount_units, "
                "commission_units, stamp_tax_units, other_fee_units, "
                "cash_balance_available, occurrence_idx, source, version, dedupe_key) "
                "values (:id, :uid, :d, :code, :name, 'buy', 1000000, 1000000, 1000000, "
                "0, 0, 0, false, 0, 'import', 1, :dk)"
            ),
            {
                "id": f"trd_{uuid.uuid4().hex[:12]}",
                "uid": user_id,
                "d": date(2026, 6, 30),
                "code": code,
                "name": code,
                "dk": f"{code}:{uuid.uuid4().hex[:8]}",
            },
        )


async def _scalar(engine: AsyncEngine, sql: str, params: dict[str, object]) -> object:
    async with engine.begin() as conn:
        return await conn.scalar(text(sql), params)


async def _count_visible(engine: AsyncEngine, user_id: uuid.UUID | None) -> int:
    """在租户会话内统计可见明细行数。"""
    async with engine.begin() as conn:
        if user_id is not None:
            await conn.execute(
                text("select set_config('app.user_id', :uid, true)"), {"uid": str(user_id)}
            )
        return int(
            await conn.scalar(text("select count(*) from ledger.trade"))  # type: ignore[arg-type]
        )


@pytest.fixture
async def two_users(owner_engine: AsyncEngine) -> tuple[uuid.UUID, uuid.UUID]:
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    # 用户行本身在 platform.user，RLS 也开着；owner 直插两条用户
    async with owner_engine.begin() as conn:
        for uid in (user_a, user_b):
            await conn.execute(
                text(
                    "insert into platform.user (id, email, password_hash, role, status) "
                    "values (:id, :email, 'x', 'user', 'active')"
                ),
                {"id": uid, "email": f"{uid.hex[:12]}@example.com"},
            )
    await _seed_trade(owner_engine, user_a, "600519")
    await _seed_trade(owner_engine, user_a, "000001")
    await _seed_trade(owner_engine, user_b, "300750")
    return user_a, user_b


async def test_a_session_cannot_see_b_rows(
    app_engine: AsyncEngine, two_users: tuple[uuid.UUID, uuid.UUID]
) -> None:
    user_a, user_b = two_users
    assert await _count_visible(app_engine, user_a) == 2
    assert await _count_visible(app_engine, user_b) == 1


async def test_unset_tenant_reads_zero_rows(
    app_engine: AsyncEngine, two_users: tuple[uuid.UUID, uuid.UUID]
) -> None:
    assert await _count_visible(app_engine, None) == 0


async def test_pool_checkout_has_no_leftover_tenant(settings: Settings) -> None:
    """串号测试：pool_size=1 强制复用同一物理连接。"""
    engine = create_async_engine(settings.app_dsn(), pool_size=1, max_overflow=0)
    try:
        first = uuid.uuid4()
        async with engine.begin() as conn:
            await conn.execute(
                text("select set_config('app.user_id', :uid, true)"), {"uid": str(first)}
            )
            assert await conn.scalar(text("select current_setting('app.user_id', true)")) == str(
                first
            )
        # 归还后再次取出同一连接：SET LOCAL 已随事务结束失效
        async with engine.begin() as conn:
            leftover = await conn.scalar(text("select current_setting('app.user_id', true)"))
        assert leftover in (None, "")
    finally:
        await engine.dispose()


async def test_app_role_cannot_execute_ddl(app_engine: AsyncEngine) -> None:
    with pytest.raises(ProgrammingError):
        async with app_engine.begin() as conn:
            await conn.execute(text("create table ledger.ddl_probe (id int)"))


# ── review 八表 RLS（Period2-02/03/16/05，迁移 0003/0004/0006/0007；gate 要求 review 8/8）──

_REVIEW_TABLES = (
    "round",
    "round_fill",
    "round_build_state",
    "nav_daily",
    "asset_daily",
    "asset_build_state",
    "metric_result",
    "metric_dependency",
)

_INSERT_ROUND_SQL = """
insert into review.round (
    id, user_id, security_code, security_name, status, open_trade_id, close_trade_id,
    open_date, close_date, quantity_units, cost_units, proceeds_units, dividend_units,
    pnl_units, return_rate_units, holding_days, data_error, oversell_units,
    fills_count, rebuilt_at
) values (
    :id, :uid, '600519', '贵州茅台', 'closed', :open_trade_id, :close_trade_id,
    :open_date, :close_date, 1000000, 1000000, 1200000, 0,
    200000, 20000000, 5, false, 0,
    1, now()
)
"""

_INSERT_FILL_SQL = """
insert into review.round_fill (
    user_id, round_id, sequence, buy_trade_id, sell_trade_id,
    quantity_units, buy_cost_units, sell_proceeds_units, dividend_units, pnl_units,
    open_date, close_date, holding_days
) values (
    :uid, :round_id, 1, :buy_trade_id, :sell_trade_id,
    1000000, 1000000, 1200000, 0, 200000,
    :open_date, :close_date, 5
)
"""

_INSERT_BUILD_STATE_SQL = """
insert into review.round_build_state
    (user_id, last_rebuilt_at, last_scope, rounds_count, version)
values (:uid, now(), 'full', 1, 1)
"""

_INSERT_NAV_DAILY_SQL = """
insert into review.nav_daily (
    id, user_id, trade_date, nav_units, return_units, total_value_units,
    cashflow_units, shares_units, status, blocked_reason, rebuilt_at
) values (
    :nav_id, :uid, :open_date, 1000000, 0, 1000000,
    0, 100000000, 'ok', null, now()
)
"""

_INSERT_ASSET_DAILY_SQL = """
insert into review.asset_daily (
    id, user_id, trade_date, cash_units, market_value_units, total_assets_units,
    holding_cost_units, unrealized_pnl_units, holding_count, cashflow_units,
    prev_total_assets_units, daily_pnl_units, daily_return_units, status,
    status_reason, definition_version, rebuilt_at
) values (
    :asset_id, :uid, :open_date, 1000000, 0, 1000000,
    0, 0, 0, 0,
    1000000, 0, 0, 'ok',
    null, '1.0', now()
)
"""

_INSERT_METRIC_RESULT_SQL = """
insert into review.metric_result (
    id, user_id, metric_id, definition_version, params_hash, params, domain, period, scope,
    status, sample_status, value_units, unit, precision, n, n_pending, ci_low_units,
    ci_high_units, decomposition, assumptions, reason, inputs_hash, data_as_of, computed_at
) values (
    :metric_result_id, :uid, 'perf.placeholder', '1.0', repeat('a', 64), '{}'::jsonb,
    'perf', '2026-01', '{"unit":"month","cohort":"all","period":"month"}'::jsonb,
    'ok', 'ok', 100000000, 'ratio', 8, 1, 0, null,
    null, null, '{}'::jsonb, null, 'sha256:' || repeat('c', 64), :open_date, now()
)
"""

_INSERT_METRIC_DEPENDENCY_SQL = """
insert into review.metric_dependency (
    id, user_id, metric_id, period, definition_version, dep_kind, dep_id, dep_hash,
    metric_result_id
) values (
    :dep_id, :uid, 'perf.placeholder', '2026-01', '1.0', 'dataset', 'rounds',
    'sha256:' || repeat('b', 64), :metric_result_id
)
"""

_INSERT_ASSET_BUILD_STATE_SQL = """
insert into review.asset_build_state (
    user_id, start_date, last_built_through, last_built_at, last_trade_updated_at,
    last_trade_count, last_trade_version_sum, data_as_of, assumption, last_status,
    last_fifo_error, status_reason, last_mode, last_rebuild_from, last_rows_written,
    definition_version, rows_count, version
) values (
    :uid, :open_date, :open_date, now(), now(),
    1, 1, :open_date, 'back_solved', 'ok',
    false, null, 'full', :open_date, 1,
    '1.0', 1, 1
)
"""


async def _seed_review_rows(engine: AsyncEngine, user_id: uuid.UUID) -> str:
    """以 owner 直插 review 六表各一行（绕过 RLS，为两侧租户准备数据）。"""
    round_id = f"rnd_{uuid.uuid4().hex[:32]}"
    trade_ids = {
        "id": round_id,
        "uid": user_id,
        "open_trade_id": f"trd_{uuid.uuid4().hex[:12]}",
        "close_trade_id": f"trd_{uuid.uuid4().hex[:12]}",
        "open_date": date(2026, 1, 5),
        "close_date": date(2026, 1, 7),
        "buy_trade_id": f"trd_{uuid.uuid4().hex[:12]}",
        "sell_trade_id": f"trd_{uuid.uuid4().hex[:12]}",
        "round_id": round_id,
    }
    async with engine.begin() as conn:
        await conn.execute(text(_INSERT_ROUND_SQL), trade_ids)
        await conn.execute(text(_INSERT_FILL_SQL), trade_ids)
        await conn.execute(text(_INSERT_BUILD_STATE_SQL), {"uid": user_id})
        await conn.execute(
            text(_INSERT_NAV_DAILY_SQL),
            {"nav_id": f"nav_{uuid.uuid4().hex[:32]}", "uid": user_id, **trade_ids},
        )
        await conn.execute(
            text(_INSERT_ASSET_DAILY_SQL),
            {"asset_id": f"ast_{uuid.uuid4().hex[:32]}", "uid": user_id, **trade_ids},
        )
        await conn.execute(text(_INSERT_ASSET_BUILD_STATE_SQL), {"uid": user_id, **trade_ids})
        metric_result_id = f"mtr_{uuid.uuid4().hex[:32]}"
        await conn.execute(
            text(_INSERT_METRIC_RESULT_SQL),
            {
                "metric_result_id": metric_result_id,
                "uid": user_id,
                "open_date": trade_ids["open_date"],
            },
        )
        await conn.execute(
            text(_INSERT_METRIC_DEPENDENCY_SQL),
            {
                "dep_id": f"mdd_{uuid.uuid4().hex[:32]}",
                "uid": user_id,
                "metric_result_id": metric_result_id,
            },
        )
    return round_id


async def _count_table_visible(engine: AsyncEngine, user_id: uuid.UUID | None, table: str) -> int:
    """在租户会话内统计 review 表可见行数（table 来自测试常量，无注入面）。"""
    assert table in _REVIEW_TABLES
    async with engine.begin() as conn:
        if user_id is not None:
            await conn.execute(
                text("select set_config('app.user_id', :uid, true)"), {"uid": str(user_id)}
            )
        return int(
            await conn.scalar(text(f"select count(*) from review.{table}"))  # type: ignore[arg-type]
        )


@pytest.fixture
async def review_seeded(
    owner_engine: AsyncEngine, two_users: tuple[uuid.UUID, uuid.UUID]
) -> tuple[uuid.UUID, uuid.UUID]:
    user_a, user_b = two_users
    await _seed_review_rows(owner_engine, user_a)
    await _seed_review_rows(owner_engine, user_b)
    return user_a, user_b


async def test_review_tables_are_tenant_isolated(
    app_engine: AsyncEngine, review_seeded: tuple[uuid.UUID, uuid.UUID]
) -> None:
    user_a, user_b = review_seeded
    for table in _REVIEW_TABLES:
        assert await _count_table_visible(app_engine, user_a, table) == 1, table
        assert await _count_table_visible(app_engine, user_b, table) == 1, table


async def test_unset_tenant_reads_zero_review_rows(
    app_engine: AsyncEngine, review_seeded: tuple[uuid.UUID, uuid.UUID]
) -> None:
    for table in _REVIEW_TABLES:
        assert await _count_table_visible(app_engine, None, table) == 0, table


async def test_cross_tenant_review_write_rejected(
    app_engine: AsyncEngine, review_seeded: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """A 的租户会话不能写入 user_id=B 的回合（WITH CHECK 谓词拒绝）。"""
    user_a, user_b = review_seeded
    with pytest.raises(ProgrammingError, match="row-level security"):
        async with app_engine.begin() as conn:
            await conn.execute(
                text("select set_config('app.user_id', :uid, true)"), {"uid": str(user_a)}
            )
            await conn.execute(
                text(_INSERT_ROUND_SQL),
                {
                    "id": f"rnd_{uuid.uuid4().hex[:32]}",
                    "uid": user_b,
                    "open_trade_id": f"trd_{uuid.uuid4().hex[:12]}",
                    "close_trade_id": f"trd_{uuid.uuid4().hex[:12]}",
                    "open_date": date(2026, 1, 5),
                    "close_date": date(2026, 1, 7),
                },
            )


# ── 导入映射 v2 三表 RLS（迁移 0015）─────────────────────────

_IMPORT_MAPPING_TABLES = ("import_template", "import_bill_type", "import_column_rule")
_IMPORT_MAPPING_INSERTS = {
    "import_template": """
insert into ledger.import_template (
    id, user_id, broker, signature, header_count, items, ignored
) values (:id, :uid, 'generic', :signature, 1, '[]'::jsonb, '[]'::jsonb)
""",
    "import_bill_type": """
insert into ledger.import_bill_type (
    id, user_id, type_key, type_label, category, discarded, broker
) values (:id, :uid, :type_key, '证券买入', 'stock', false, 'generic')
""",
    "import_column_rule": """
insert into ledger.import_column_rule (
    id, user_id, broker, header_norm, target_field, is_system
) values (:id, :uid, 'generic', :header_norm, 'note', :is_system)
""",
}


def _import_mapping_params(table: str, user_id: uuid.UUID | None) -> dict[str, object]:
    suffix = uuid.uuid4().hex
    prefix = {"import_template": "imt", "import_bill_type": "ibt", "import_column_rule": "icr"}[
        table
    ]
    return {
        "id": f"{prefix}_{suffix}",
        "uid": user_id,
        "signature": suffix * 2,
        "type_key": f"type:{suffix}",
        "header_norm": f"自定义列:{suffix}",
        "is_system": user_id is None,
    }


async def _seed_import_mapping_rows(
    engine: AsyncEngine, user_id: uuid.UUID, *, include_global: bool = False
) -> None:
    async with engine.begin() as conn:
        for table in _IMPORT_MAPPING_TABLES:
            await conn.execute(
                text(_IMPORT_MAPPING_INSERTS[table]), _import_mapping_params(table, user_id)
            )
        if include_global:
            await conn.execute(
                text(_IMPORT_MAPPING_INSERTS["import_column_rule"]),
                _import_mapping_params("import_column_rule", None),
            )


@pytest.fixture
async def import_mapping_seeded(
    owner_engine: AsyncEngine, two_users: tuple[uuid.UUID, uuid.UUID]
) -> tuple[uuid.UUID, uuid.UUID]:
    user_a, user_b = two_users
    await _seed_import_mapping_rows(owner_engine, user_a, include_global=True)
    await _seed_import_mapping_rows(owner_engine, user_b)
    return user_a, user_b


async def _count_import_mapping_visible(
    engine: AsyncEngine, user_id: uuid.UUID | None, table: str
) -> int:
    assert table in _IMPORT_MAPPING_TABLES
    async with engine.begin() as conn:
        if user_id is not None:
            await conn.execute(
                text("select set_config('app.user_id', :uid, true)"), {"uid": str(user_id)}
            )
        return int(
            await conn.scalar(text(f"select count(*) from ledger.{table}"))  # type: ignore[arg-type]
        )


async def test_import_mapping_tables_are_tenant_isolated(
    app_engine: AsyncEngine, import_mapping_seeded: tuple[uuid.UUID, uuid.UUID]
) -> None:
    user_a, user_b = import_mapping_seeded
    for user_id in (user_a, user_b):
        assert await _count_import_mapping_visible(app_engine, user_id, "import_template") == 1
        assert await _count_import_mapping_visible(app_engine, user_id, "import_bill_type") == 1
        # 每个租户只看到自己的规则与一条全局规则，看不到另一租户的用户规则。
        assert await _count_import_mapping_visible(app_engine, user_id, "import_column_rule") == 2


async def test_unset_tenant_reads_only_global_import_rules(
    app_engine: AsyncEngine, import_mapping_seeded: tuple[uuid.UUID, uuid.UUID]
) -> None:
    assert await _count_import_mapping_visible(app_engine, None, "import_template") == 0
    assert await _count_import_mapping_visible(app_engine, None, "import_bill_type") == 0
    assert await _count_import_mapping_visible(app_engine, None, "import_column_rule") == 1


@pytest.mark.parametrize("table", _IMPORT_MAPPING_TABLES)
async def test_cross_tenant_import_mapping_insert_rejected(
    app_engine: AsyncEngine,
    import_mapping_seeded: tuple[uuid.UUID, uuid.UUID],
    table: str,
) -> None:
    user_a, user_b = import_mapping_seeded
    with pytest.raises(ProgrammingError, match="row-level security"):
        async with app_engine.begin() as conn:
            await conn.execute(
                text("select set_config('app.user_id', :uid, true)"), {"uid": str(user_a)}
            )
            await conn.execute(
                text(_IMPORT_MAPPING_INSERTS[table]), _import_mapping_params(table, user_b)
            )


# ── 认知策略 P1 三表 RLS（迁移 0035）────────────────────────
_STRATEGY_TABLES = ("strategy_document", "strategy_document_version", "strategy_rule")


async def _seed_strategy_rows(engine: AsyncEngine, user_id: uuid.UUID) -> None:
    """owner 直插一条文档/版本/规则，用于验证 0035 三表的租户隔离。"""
    strategy_id = uuid.uuid4()
    version_id = uuid.uuid4()
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into review.strategy_document "
                "(id, user_id, title, status, current_version_no, current_version_id, "
                " content_sha256, version) "
                "values (:id, :uid, '隔离测试', 'draft', 1, :vid, repeat('a', 64), 1)"
            ),
            {"id": strategy_id, "uid": user_id, "vid": version_id},
        )
        await conn.execute(
            text(
                "insert into review.strategy_document_version "
                "(id, user_id, strategy_id, version_no, content_md, content_sha256, content_bytes) "
                "values (:id, :uid, :sid, 1, '# 隔离测试', repeat('a', 64), 12)"
            ),
            {"id": version_id, "uid": user_id, "sid": strategy_id},
        )
        await conn.execute(
            text(
                "insert into review.strategy_rule "
                "(id, user_id, strategy_id, source_version_id, clause_key, rule_key, "
                " rule_type, threshold_units, threshold_scale, unit, sample_min, status) "
                "values (:id, :uid, :sid, :vid, 'c1', :rk, 'max_single_position_weight', "
                " 1500000000, 8, 'ratio', 10, 'draft')"
            ),
            {
                "id": uuid.uuid4(),
                "uid": user_id,
                "sid": strategy_id,
                "vid": version_id,
                "rk": f"rk_{uuid.uuid4().hex[:16]}",
            },
        )


async def _count_strategy_visible(
    engine: AsyncEngine, user_id: uuid.UUID | None, table: str
) -> int:
    assert table in _STRATEGY_TABLES
    async with engine.begin() as conn:
        if user_id is not None:
            await conn.execute(
                text("select set_config('app.user_id', :uid, true)"), {"uid": str(user_id)}
            )
        return int(await conn.scalar(text(f"select count(*) from review.{table}")))  # type: ignore[arg-type]


async def test_strategy_tables_are_tenant_isolated(
    app_engine: AsyncEngine, owner_engine: AsyncEngine, two_users: tuple[uuid.UUID, uuid.UUID]
) -> None:
    user_a, user_b = two_users
    await _seed_strategy_rows(owner_engine, user_a)
    for table in _STRATEGY_TABLES:
        assert await _count_strategy_visible(app_engine, user_a, table) == 1, table
        assert await _count_strategy_visible(app_engine, user_b, table) == 0, table
        assert await _count_strategy_visible(app_engine, None, table) == 0, table
