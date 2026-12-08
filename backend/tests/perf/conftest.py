"""Pf-10 microbench 的夹具覆盖：纯函数耗时基准不连库。

根 `backend/tests/conftest.py` 的 `_clean_db` 是 autouse（每个用例前 TRUNCATE +
插开发账号），用于 API/集成/越权用例。而本目录只测 `MetricDef.compute` 纯函数的
耗时中位数（§8.10），夹具在计时外于内存中构建一次，既不需要清库，也不该在无数据
库环境下失败——nightly 任务（`make mutation-full` → `make test-perf`）与变异测试
一样，在 CI 里没有 PostgreSQL 服务。

同名夹具在本目录优先级更高，因此根 conftest 的 autouse 版本不会对这里生效，
`owner_engine` 也不会被实例化（守卫 `_assert_docker_test_db` 不触发）。
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _clean_db() -> None:
    """空实现：覆盖根 conftest 的清库夹具（不连库、不清库）。"""
