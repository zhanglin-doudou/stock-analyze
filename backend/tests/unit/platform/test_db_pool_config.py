"""DB 连接池配置：显式 pool_timeout（默认 5s）与池大小透传到引擎（B1）。"""

from __future__ import annotations

import pytest
from stock_platform.config import Settings
from stock_platform.db import Database

pytestmark = pytest.mark.no_db


def test_pool_timeout_default_and_engine_wiring() -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        STOCK_DB_POOL_SIZE=30,
        STOCK_DB_MAX_OVERFLOW=30,
    )
    assert settings.db_pool_timeout == 5
    db = Database(settings, role="app")
    pool = db.engine.sync_engine.pool
    assert pool.size() == 30
    assert pool._max_overflow == 30  # type: ignore[attr-defined]
    assert pool._timeout == 5  # type: ignore[attr-defined]


def test_pool_timeout_env_override() -> None:
    settings = Settings(_env_file=None, STOCK_DB_POOL_TIMEOUT=3)  # type: ignore[call-arg]
    assert settings.db_pool_timeout == 3
