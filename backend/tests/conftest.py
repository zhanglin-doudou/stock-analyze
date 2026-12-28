"""公共夹具：真实 PostgreSQL + 无网络端口的 ASGI 客户端。

硬约束：不 mock 数据库（RLS 必须真连库）；每个用例自造数据自清理，不依赖执行顺序。
清库目标守卫：TRUNCATE 只许打到 Docker 开发库（127.0.0.1:5433）；本机 5432 拒绝，
清本机库只走人工 `make db-reset`（`stock_api.cli db-truncate`）。
契约角色分工：
  * ``stock_owner``（owner DSN）：DDL/TRUNCATE/系统行写入，绕过 RLS；
  * ``stock_app``（app DSN，非 owner、NOBYPASSRLS）：应用运行时，受 RLS 约束。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from stock_api.app import create_app
from stock_api.version import API_PREFIX
from stock_ledger.models import LEDGER_TABLES
from stock_platform.config import Settings, get_settings
from stock_platform.security import hasher_for

# ── 常量 ────────────────────────────────────────────────────

DEFAULT_PASSWORD = "Str0ng-Passw0rd!"

# 开发账号：每个用例清空后默认插入，避免每次测试都要手工造账号。
DEV_EMAIL = "1234@dev.com"
DEV_PASSWORD = "1234"

# 需要清空的业务表（不含 platform.schema_version，避免破坏“启动即校验”）。
_PLATFORM_TABLES = (
    "chat_tool_call",
    "chat_llm_call",
    "chat_turn",
    "chat_message",
    "chat_conversation",
    "user",
    "refresh_token",
    "api_token",
    "job",
    "job_event",
    "idempotency_key",
    "outbox_event",
    "audit_log",
    "user_setting",
    "config_release",
    "rate_limit_bucket",
    "login_attempt",
    "email_verification_code",
    "email_code_send_throttle",
    "backup_run",
    # 2026-12-22：帮助中心文档索引（迁移 0039，公共数据无 RLS；逐用例清空）
    "kb_chunk",
    "kb_document",
    "kb_ingest_run",
)
_LEDGER_TABLES = LEDGER_TABLES
# review 表由迁移 0003/0004/0006 建立（Period2-02/03/16）；都带 RLS，按 user 级联清理。
_REVIEW_TABLES = (
    "round",
    "round_fill",
    "round_build_state",
    "nav_daily",
    "asset_daily",
    "asset_build_state",
    # Period2-05（迁移 0007）
    "metric_result",
    "metric_dependency",
    # Period2-09（迁移 0012）
    "trade_reason",
    "trade_forward_return",
    # 2026-11-09：账单级旗标（迁移 0013）
    "trade_flag",
    # 2026-12-13：LLM 可定制报告（迁移 0029）；2026-12-28 模板表改名 prompt_template（迁移 0040）
    "report",
    "prompt_template",
    "report_schedule_event",
    # 2026-12-18：报告分享（能力表，无 RLS；仍需逐用例清空）
    "report_share",
    # 2026-12-28：人物画像分享（能力表，无 RLS；仍需逐用例清空）
    "persona_share",
    # 2026-12-18：认知策略 P0（迁移 0033/0034）
    "holding_daily",
    "portfolio_exposure_daily",
    "trade_position_snapshot",
    "trade_context",
    # 2026-12-18：认知策略 P1（迁移 0035）
    "strategy_document",
    "strategy_document_version",
    "strategy_rule",
    # 2026-12-19：认知策略 P1 评估（迁移 0036）
    "strategy_eval_run",
    "strategy_eval_result",
    "strategy_eval_evidence",
    # 2026-12-19：认知策略 P1 画像（迁移 0037）
    "persona_snapshot",
)
# market schema（迁移 0005）是公共行情缓存：跨用例共享、跨全量测试保留，
# 避免重复拉取。测试缓存本身的用例（unit/platform/test_market_cache.py）自清理。

_TRUNCATE_SQL = (
    "TRUNCATE TABLE "
    + ", ".join(f'platform."{name}"' for name in _PLATFORM_TABLES)
    + ", "
    + ", ".join(f'ledger."{name}"' for name in _LEDGER_TABLES)
    + ", "
    + ", ".join(f'review."{name}"' for name in _REVIEW_TABLES)
    + " RESTART IDENTITY CASCADE"
)

# ── 清库目标守卫 ─────────────────────────────────────────────
# 自动化测试的 TRUNCATE 只许发生在 Docker 开发库（compose 把容器 5432 映射到宿主 5433）。
# `.env` 指向本机 5432（Homebrew PG，存真实开发数据）时直接拒绝整个测试会话，
# 防止 `make test-*` 误清开发库；本机清库只走显式的 `make db-reset`（人工动作）。
_TEST_DB_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_TEST_DB_ALLOWED_PORTS = frozenset({5433})


def _assert_docker_test_db(settings: Settings) -> None:
    url = make_url(settings.owner_dsn())
    if url.host in _TEST_DB_ALLOWED_HOSTS and url.port in _TEST_DB_ALLOWED_PORTS:
        return
    pytest.exit(
        reason=(
            f"测试将 TRUNCATE 目标库 {url.host}:{url.port}/{url.database}，"
            "但自动化测试只允许清空 Docker 开发库（127.0.0.1:5433）。\n"
            "→ 修复：`make db-up` 后以 `STOCK_DB_PORT=5433 make test-*` 跑测试\n"
            "→ 本机 5432 如需清库，请显式执行 `make db-reset`（人工动作）"
        ),
        returncode=2,
    )


# ── 基础设施夹具 ────────────────────────────────────────────


@pytest.fixture
def settings() -> Settings:
    """读取根 .env 的真实配置（库名/角色/密码），并强制 `MARKET_MODE=replay`。

    每个用例返回独立副本：单元用例会就地改写 `llm_provider/chat_planner_mode`
    等字段，会话级共享会把状态泄漏到后续 API 用例（已知测试隔离坑）。

    `.env` 被手工改成 live（端到端验证）时，测试套件必须仍然走确定性回放，否则
    全量 API 测试会触发外网取数。联网用例（`@pytest.mark.live`）自己构造 live Settings。
    """
    return get_settings().model_copy(
        update={
            "market_mode": "replay",
            "sector_mode": "replay",
            "email_verification_enabled": False,
            "password_reset_enabled": False,
            "email_provider": "none",
            # 进程内 ASGI 走 http://testserver，Secure cookie 不会被回送。
            "auth_cookie_secure": False,
        }
    )


@pytest_asyncio.fixture
async def owner_engine(
    request: pytest.FixtureRequest, settings: Settings
) -> AsyncIterator[AsyncEngine | None]:
    """owner 引擎：脚手架（造用户 / TRUNCATE / 系统行）。

    与默认的函数级事件循环同域，避免跨 loop 复用 asyncpg 连接。
    创建前先校验目标库：非 Docker 开发库（5433）直接拒绝，保护本机 5432 数据。
    `@pytest.mark.no_db` 用例返回 None，不建立连接。
    """
    if request.node.get_closest_marker("no_db") is not None:
        yield None
        return
    _assert_docker_test_db(settings)
    engine = create_async_engine(settings.owner_dsn(), pool_pre_ping=True)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def app_engine(settings: Settings) -> AsyncIterator[AsyncEngine]:
    """应用角色引擎：用于 RLS 双层隔离直连验证（非 owner、NOBYPASSRLS）。"""
    engine = create_async_engine(settings.app_dsn(), pool_pre_ping=True)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture(autouse=True)
async def _clean_db(
    request: pytest.FixtureRequest, owner_engine: AsyncEngine | None
) -> AsyncIterator[None]:
    """每个用例前清空业务表并重置自增；插入开发账号 DEV_EMAIL/DEV_PASSWORD。

    `@pytest.mark.no_db` 标记的静态/架构用例不连库（例如只读迁移文件的版本守卫），
    此时 owner_engine 为 None，直接跳过。

    market schema 不在清空范围（公共行情缓存，跨用例共享）。
    """
    if request.node.get_closest_marker("no_db") is not None:
        yield
        return
    assert owner_engine is not None
    async with owner_engine.begin() as conn:
        await conn.execute(text(_TRUNCATE_SQL))
    await _insert_user(owner_engine, email=DEV_EMAIL, password=DEV_PASSWORD)
    yield


@pytest.fixture
def app(settings: Settings) -> Any:
    """真实 FastAPI 应用（不跑 lifespan：schema 校验已由迁移保证）。"""
    return create_app(settings)


@pytest_asyncio.fixture
async def client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    """进程内 ASGI 客户端（ASGITransport，不起网络端口）。"""
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver", follow_redirects=False
    ) as ac:
        yield ac


# ── 账号 / 登录辅助 ─────────────────────────────────────────


@dataclass(slots=True)
class TestAccount:
    """测试账号：已注册、已登录，携带可直接使用的 Authorization 头。"""

    user_id: uuid.UUID
    email: str
    password: str
    access_token: str
    role: str
    headers: dict[str, str] = field(default_factory=dict)


async def _insert_user(
    engine: AsyncEngine, *, email: str, password: str, role: str = "user"
) -> uuid.UUID:
    """以 owner 身份直插用户行（绕过注册接口，便于 admin/前置场景）。"""
    user_id = uuid.uuid4()
    password_hash = hasher_for(1).hash(password)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "insert into platform.user (id, email, password_hash, role, status) "
                "values (:id, :email, :hash, :role, 'active')"
            ),
            {"id": user_id, "email": email, "hash": password_hash, "role": role},
        )
    return user_id


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest_asyncio.fixture
async def account_factory(
    client: httpx.AsyncClient, owner_engine: AsyncEngine
) -> Callable[..., Awaitable[TestAccount]]:
    """造账号并登录，返回可用凭证。

    用法::

        acc = await account_factory(role="admin")
        r = await client.get(f"{API_PREFIX}/trades", headers=acc.headers)
    """

    async def _make(
        *,
        email: str | None = None,
        password: str = DEFAULT_PASSWORD,
        role: str = "user",
    ) -> TestAccount:
        resolved_email = email or f"user-{uuid.uuid4().hex[:12]}@example.com"
        user_id = await _insert_user(
            owner_engine, email=resolved_email, password=password, role=role
        )
        resp = await client.post(
            f"{API_PREFIX}/auth/login",
            json={"email": resolved_email, "password": password},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        return TestAccount(
            user_id=user_id,
            email=resolved_email,
            password=password,
            access_token=body["access_token"],
            role=role,
            headers=_auth(body["access_token"]),
        )

    return _make


@pytest_asyncio.fixture
async def user(account_factory: Callable[..., Awaitable[TestAccount]]) -> TestAccount:
    """默认普通用户账号。"""
    return await account_factory()


@pytest_asyncio.fixture
async def admin(account_factory: Callable[..., Awaitable[TestAccount]]) -> TestAccount:
    """默认管理员账号。"""
    return await account_factory(role="admin")


@pytest.fixture
def api_prefix() -> str:
    return API_PREFIX
