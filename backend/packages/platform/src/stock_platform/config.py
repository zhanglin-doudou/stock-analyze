"""配置（NFR-14）：全部来自环境变量 / `.env`，生产由密钥管理注入。"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, computed_field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from stock_contracts.constants import (
    ACCESS_TOKEN_TTL_SECONDS,
    DEFAULT_REFRESH_TTL_SECONDS,
    EMAIL_CODE_MAX_ATTEMPTS,
    EMAIL_CODE_RESEND_SECONDS,
    EMAIL_CODE_TTL_SECONDS,
    RF_ANNUAL_DEFAULT,
)

REPO_ROOT = Path(__file__).resolve().parents[5]
DEV_JWT_SECRET = "dev-only-insecure-secret-change-me"
DEFAULT_EMAIL_CODE_PEPPER = "dev-only-email-code-pepper-change-me"
#: 与迁移 `0039_kb_helpdocs` / ORM `KbChunk.embedding` 的 `vector(1024)` 绑定；
#: 换模型必须重建索引（设计 §9）。不一致时配置校验直接失败。
KB_VECTOR_DIM = 1024


def build_dsn(user: str, password: str, host: str, port: int, database: str) -> str:
    """统一 DSN 构造（asyncpg 方言）。"""
    return f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{database}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
        case_sensitive=False,
    )

    env: Literal["local", "test", "prod"] = Field("local", alias="STOCK_ENV")
    log_level: str = Field("INFO", alias="STOCK_LOG_LEVEL")

    # ── DB ────────────────────────────────────────────────
    db_host: str = Field("127.0.0.1", alias="STOCK_DB_HOST")
    db_port: int = Field(5433, alias="STOCK_DB_PORT")
    db_name: str = Field("stock_analyze", alias="STOCK_DB_NAME")
    db_owner_user: str = Field("stock_owner", alias="STOCK_DB_OWNER_USER")
    db_owner_password: str = Field("stock_owner_pw", alias="STOCK_DB_OWNER_PASSWORD")
    db_app_user: str = Field("stock_app", alias="STOCK_DB_APP_USER")
    db_app_password: str = Field("stock_app_pw", alias="STOCK_DB_APP_PASSWORD")
    db_owner_dsn_override: str | None = Field(None, alias="STOCK_DB_OWNER_DSN")
    db_app_dsn_override: str | None = Field(None, alias="STOCK_DB_APP_DSN")
    db_pool_size: int = Field(10, alias="STOCK_DB_POOL_SIZE")
    db_max_overflow: int = Field(10, alias="STOCK_DB_MAX_OVERFLOW")
    # 取连接等待上限（秒）：默认 30s 会把排队放大成客户端 30s 超时级联，改为快速失败。
    db_pool_timeout: int = Field(5, alias="STOCK_DB_POOL_TIMEOUT")
    db_echo: bool = Field(False, alias="STOCK_DB_ECHO")

    # ── 认证 ──────────────────────────────────────────────
    jwt_secret: str = Field(DEV_JWT_SECRET, alias="STOCK_JWT_SECRET")
    jwt_algorithm: str = "HS256"
    access_ttl_seconds: int = Field(ACCESS_TOKEN_TTL_SECONDS, alias="STOCK_ACCESS_TTL_SECONDS")
    refresh_ttl_seconds: int = Field(DEFAULT_REFRESH_TTL_SECONDS, alias="STOCK_REFRESH_TTL_SECONDS")
    argon2_time_cost: int = Field(2, alias="STOCK_ARGON2_TIME_COST")
    # refresh token 走 HttpOnly cookie（2026-12-04）。显式配置优先；
    # 缺省只有 prod 加 Secure，本地 http 开发与进程内测试仍能收发 cookie。
    auth_cookie_secure: bool | None = Field(None, alias="STOCK_AUTH_COOKIE_SECURE")

    # ── 邮箱验证码 / 忘记密码（2026-11-22 设计）──────────────
    # 两个开关独立：注册是否要求验证码 / 是否开放邮箱找回密码。
    email_verification_enabled: bool = Field(False, alias="EMAIL_VERIFICATION_ENABLED")
    password_reset_enabled: bool = Field(False, alias="PASSWORD_RESET_ENABLED")
    email_provider: Literal["none", "aliyun", "log"] = Field("none", alias="EMAIL_PROVIDER")
    email_dm_account_name: str = Field("", alias="EMAIL_DM_ACCOUNT_NAME")
    email_brand: str = Field("星星助手", alias="EMAIL_BRAND")
    email_site_host: str = Field("xingst.site", alias="EMAIL_SITE_HOST")
    email_dm_from_alias: str = Field("星星助手【xingst.site】", alias="EMAIL_DM_FROM_ALIAS")
    email_dm_endpoint: str = Field("dm.aliyuncs.com", alias="EMAIL_DM_ENDPOINT")
    email_dm_timeout_seconds: float = Field(5.0, alias="EMAIL_DM_TIMEOUT_SECONDS")
    email_code_pepper: str = Field(
        DEFAULT_EMAIL_CODE_PEPPER,
        alias="EMAIL_CODE_PEPPER",
        repr=False,
    )
    email_code_ttl_seconds: int = Field(EMAIL_CODE_TTL_SECONDS, alias="EMAIL_CODE_TTL_SECONDS")
    email_code_max_attempts: int = Field(EMAIL_CODE_MAX_ATTEMPTS, alias="EMAIL_CODE_MAX_ATTEMPTS")
    email_code_resend_seconds: int = Field(
        EMAIL_CODE_RESEND_SECONDS, alias="EMAIL_CODE_RESEND_SECONDS"
    )
    email_code_ip_hourly_limit: int = Field(30, alias="EMAIL_CODE_IP_HOURLY_LIMIT")
    email_code_ip_daily_limit: int = Field(100, alias="EMAIL_CODE_IP_DAILY_LIMIT")
    email_code_email_hourly_limit: int = Field(5, alias="EMAIL_CODE_EMAIL_HOURLY_LIMIT")
    email_code_email_daily_limit: int = Field(10, alias="EMAIL_CODE_EMAIL_DAILY_LIMIT")
    trusted_proxy_cidrs: str = Field("127.0.0.1/32,::1/128", alias="TRUSTED_PROXY_CIDRS")

    @computed_field  # type: ignore[prop-decorator]
    @property
    def email_enabled(self) -> bool:
        return self.email_verification_enabled or self.password_reset_enabled

    @computed_field  # type: ignore[prop-decorator]
    @property
    def cookie_secure(self) -> bool:
        if self.auth_cookie_secure is not None:
            return self.auth_cookie_secure
        return self.env == "prod"

    # ── 报告分享（2026-12-18）──────────────────────────────
    # 分享链接的前端基址：后端返回 f"{public_web_base_url}/s/{token}"。
    # 留空时回退 `STOCK_PUBLIC_URL`（部署侧同源域名，web 构建期也在用），
    # 两者都缺省才用本地 Vite dev server；解析在 `_resolve_public_web_base_url`。
    public_web_base_url: str = Field("", alias="PUBLIC_WEB_BASE_URL")
    stock_public_url: str = Field("", alias="STOCK_PUBLIC_URL")
    # 匿名分享读限流（每 token / 每 IP 各一个窗口桶）；0 表示关闭（仅离线排障）。
    report_share_rate_limit: int = Field(60, alias="REPORT_SHARE_RATE_LIMIT")
    report_share_ip_rate_limit: int = Field(120, alias="REPORT_SHARE_IP_RATE_LIMIT")
    report_share_rate_window_seconds: int = Field(60, alias="REPORT_SHARE_RATE_WINDOW_SECONDS")
    # 分享页截图（API-172，Playwright）：单次页面加载/截图超时（秒）。
    share_screenshot_timeout_seconds: float = Field(20.0, alias="SHARE_SCREENSHOT_TIMEOUT_SECONDS")
    # 截图按用户限流（窗口桶）；0 表示关闭（仅离线排障）。
    share_screenshot_user_rate_limit: int = Field(10, alias="SHARE_SCREENSHOT_USER_RATE_LIMIT")
    share_screenshot_rate_window_seconds: int = Field(
        60, alias="SHARE_SCREENSHOT_RATE_WINDOW_SECONDS"
    )
    # 截图并发上限与排队等待上限（秒）：等不到信号量快速失败 429，避免请求无限挂起。
    share_screenshot_max_concurrency: int = Field(1, alias="SHARE_SCREENSHOT_MAX_CONCURRENCY")
    share_screenshot_wait_timeout_seconds: float = Field(
        10.0, alias="SHARE_SCREENSHOT_WAIT_TIMEOUT_SECONDS"
    )

    # ── 外部依赖 ──────────────────────────────────────────
    market_mode: Literal["replay", "live"] = Field("replay", alias="MARKET_MODE")
    # 行情 live 模式（设计见 docs/architecture/2026-10-22-live-market-data-source.md §7）
    market_live_source: Literal["akshare"] = Field("akshare", alias="MARKET_LIVE_SOURCE")
    # v1 只落不复权日线（真实市价）：估值口径需要真实成交价，qfq 时变且会重复计入分红。
    market_live_adjust: Literal[""] = Field("", alias="MARKET_LIVE_ADJUST")
    market_live_timeout_seconds: float = Field(10.0, alias="MARKET_LIVE_TIMEOUT_SECONDS")
    market_live_cache_enabled: bool = Field(True, alias="MARKET_LIVE_CACHE_ENABLED")
    # 默认只读本地 market.daily_bar：读路径绝不触发第三方行情；收盘后用
    # `make sync-market` 显式补缺口/当日。调试可设 false 恢复旧 read-through。
    market_live_cache_read_only: bool = Field(True, alias="MARKET_LIVE_CACHE_READ_ONLY")
    market_live_cache_ttl_days: int = Field(30, alias="MARKET_LIVE_CACHE_TTL_DAYS")
    market_live_negative_ttl_days: int = Field(1, alias="MARKET_LIVE_NEGATIVE_TTL_DAYS")
    market_live_tail_refetch_days: int = Field(5, alias="MARKET_LIVE_TAIL_REFETCH_DAYS")
    market_live_max_concurrency: int = Field(2, alias="MARKET_LIVE_MAX_CONCURRENCY")
    market_live_retry_attempts: int = Field(2, alias="MARKET_LIVE_RETRY_ATTEMPTS")
    market_live_retry_backoff_seconds: float = Field(1.5, alias="MARKET_LIVE_RETRY_BACKOFF_SECONDS")
    # replay 日线能力声明（C-28）：显式配置日线夹具；未配置时 replay 仅月频序列。
    market_bars_file: Path | None = Field(None, alias="MARKET_BARS_FILE")
    # ── 板块数据（2026-10-31 sector-data 设计）──────────────
    # replay/live；live 才允许 `make sync-sectors` 外呼，读路径恒只读缓存。
    sector_mode: Literal["replay", "live"] = Field("replay", alias="SECTOR_MODE")
    sector_fixtures_file: Path | None = Field(None, alias="SECTOR_FIXTURES_FILE")
    sector_cache_read_only: bool = Field(True, alias="SECTOR_CACHE_READ_ONLY")
    sector_live_max_concurrency: int = Field(6, alias="SECTOR_LIVE_MAX_CONCURRENCY")
    sector_live_timeout_seconds: float = Field(30.0, alias="SECTOR_LIVE_TIMEOUT_SECONDS")
    sector_live_retry_attempts: int = Field(2, alias="SECTOR_LIVE_RETRY_ATTEMPTS")
    sector_industry_level_default: int = Field(1, alias="SECTOR_INDUSTRY_LEVEL_DEFAULT")
    sector_coverage_ok_min_units: int = Field(95_000_000, alias="SECTOR_COVERAGE_OK_MIN_UNITS")
    sector_coverage_degraded_min_units: int = Field(
        90_000_000, alias="SECTOR_COVERAGE_DEGRADED_MIN_UNITS"
    )
    sector_benchmark_id: str = Field("hs300", alias="SECTOR_BENCHMARK_ID")
    sector_benchmark_max_age_days: int = Field(45, alias="SECTOR_BENCHMARK_MAX_AGE_DAYS")
    sector_industry_stale_days: int = Field(35, alias="SECTOR_INDUSTRY_STALE_DAYS")
    sector_concept_stale_days: int = Field(7, alias="SECTOR_CONCEPT_STALE_DAYS")
    # P0 性能（2026-11-03）：同花顺出站统一走全局限速器；下面两个固定间隔字段
    # 仅保留以兼容旧 .env，同步路径已不再读取（改为 SECTOR_THS_RATE_LIMIT_PER_SECOND）。
    sector_ths_call_interval_seconds: float = Field(0.0, alias="SECTOR_THS_CALL_INTERVAL_SECONDS")
    sector_ths_page_interval_seconds: float = Field(0.0, alias="SECTOR_THS_PAGE_INTERVAL_SECONDS")
    # 全局限速（所有 THS 页面/日线请求与重试共用）：8 req/s 是实测安全区；
    # 撞 403 熔断后按需下调；0 表示不限速（仅单测/离线排障用）。
    sector_ths_rate_limit_per_second: float = Field(8.0, alias="SECTOR_THS_RATE_LIMIT_PER_SECOND")
    # 同花顺登录态：只从环境注入，禁止写入仓库/日志（`repr=False` 防止误打印）。
    # 缺失或失效时同步 fail-fast（整批不落库），不保留匿名半截路径。
    sector_ths_cookie: str | None = Field(None, alias="SECTOR_THS_COOKIE", repr=False)
    sector_ths_ua: str | None = Field(None, alias="SECTOR_THS_UA")
    sector_sync_retry_attempts: int = Field(3, alias="SECTOR_SYNC_RETRY_ATTEMPTS")
    sector_flat_active_units: int = Field(100_000, alias="SECTOR_FLAT_ACTIVE_UNITS")
    # 2026-11-02 五因子归因（§4.3）：classification_lookahead=allow 的部署开关
    # （默认关闭；开启后允许用最早可用分类快照并标 degraded，属人工批准的例外）。
    sector_lookahead_enabled: bool = Field(False, alias="SECTOR_LOOKAHEAD_ENABLED")

    # 指标引擎：无风险利率（C-24，D-14）
    rf_annual: Decimal = Field(RF_ANNUAL_DEFAULT, alias="RF_ANNUAL")

    # ── 智能分析助手（2026-11-20；2026-11-22 供应商目录化）──
    # 供应商/模型/key 环境变量名的唯一来源是 `config/llm_providers.json`
    # （见 docs/architecture/2026-11-22-llm-provider-switching.md）；key 只从
    # 环境注入（`stock_platform.llm_registry` 解析），禁止打印/入库。
    # LLM_PROVIDER：none=关闭 / local=Fake（离线测试）/ auto=目录默认 /
    # 目录内 provider id；旧值 `glm` 是 `auto` 的兼容别名。
    llm_provider: str = Field("auto", alias="LLM_PROVIDER")
    llm_providers_file: Path | None = Field(None, alias="LLM_PROVIDERS_FILE")
    # 默认报告模板目录（2026-12-13 报告设计）：缺省 `config/report_templates/`，
    # 内含 monthly.md / annual.md；缺失或为空一律 fail-fast。
    report_templates_dir: Path | None = Field(None, alias="REPORT_TEMPLATES_DIR")
    # `load_report` 工具返回正文的字符预算（超出截断并标记 truncated）。
    report_load_max_content_chars: int = Field(8000, alias="REPORT_LOAD_MAX_CONTENT_CHARS")
    # 报告生成编排边界（spec NFR-4 / Q1）：独立 ToolExecutor 步数上限与总超时。
    report_generate_max_tool_calls: int = Field(
        12, alias="REPORT_GENERATE_MAX_TOOL_CALLS", ge=1, le=32
    )
    # 2026-12-15 P1：单次 LLM 90s（免费模型长上下文 compose 常接近 60s）+ 总超时 240s，
    # 保证「plan + 至多 2 次 compose」有余量；重试前还会校验剩余预算（见 reports/generator）。
    report_generate_timeout_seconds: float = Field(
        240.0, alias="REPORT_GENERATE_TIMEOUT_SECONDS", gt=0
    )
    # 人物画像 LLM 短评（2026-12-28 画像重构设计 §3.4/§3.7）：kill switch 默认开；
    # 仅重建画像（API-160 use_llm=true）时调用，超时降级不阻断画像构建。
    persona_comment_enabled: bool = Field(True, alias="PERSONA_COMMENT_ENABLED")
    persona_comment_timeout_seconds: float = Field(
        15.0, alias="PERSONA_COMMENT_TIMEOUT_SECONDS", ge=1, le=60
    )
    # ── Worker 车道与统一超时（2026-12-30 资产链路重构）──────
    # 进程角色：all=单进程开发/测试；assets=重计算车道（build_assets 与
    # rebuild_period 各自独立配额）；general=协程通用车道。
    worker_lane: Literal["all", "assets", "general"] = Field("all", alias="WORKER_LANE")
    # 重计算车道每进程协程配额（2+2，两类 kind 互不占槽）；跨进程总并发由
    # compose 副本数 × 每进程配额决定。
    worker_build_assets_concurrency: int = Field(2, alias="WORKER_BUILD_ASSETS_CONCURRENCY", ge=1)
    worker_rebuild_period_concurrency: int = Field(
        2, alias="WORKER_REBUILD_PERIOD_CONCURRENCY", ge=1
    )
    worker_general_concurrency: int = Field(2, alias="WORKER_GENERAL_CONCURRENCY", ge=1)
    # 所有 job kind 统一最大执行时长（秒）；超时终态 failed + JOB_TIMEOUT，不重试。
    worker_job_timeout_seconds: float = Field(300.0, alias="WORKER_JOB_TIMEOUT_SECONDS", gt=0)
    # 自动报告调度（2026-12-13 报告设计 Q2）：worker 独立协程；仅评估上一个已结束
    # period，最后交易日 T 的 `auto_report_trigger_time`（Asia/Shanghai）后入队，
    # 宽限 `auto_report_grace_days` 天内 bars 未到则下个 tick 重试，超窗记 missed。
    auto_report_scheduler_enabled: bool = Field(True, alias="AUTO_REPORT_SCHEDULER_ENABLED")
    auto_report_tick_seconds: int = Field(900, alias="AUTO_REPORT_TICK_SECONDS", ge=10)
    auto_report_grace_days: int = Field(3, alias="AUTO_REPORT_GRACE_DAYS", ge=0, le=30)
    auto_report_trigger_time: str = Field("16:30", alias="AUTO_REPORT_TRIGGER_TIME")
    llm_timeout_seconds: float = Field(90.0, alias="LLM_TIMEOUT_SECONDS")
    llm_max_output_tokens: int = Field(16384, alias="LLM_MAX_OUTPUT_TOKENS")
    llm_understanding_max_tokens: int = Field(2048, alias="LLM_UNDERSTANDING_MAX_TOKENS")
    llm_temperature: float = Field(0.2, alias="LLM_TEMPERATURE")
    llm_thinking: Literal["disabled", "enabled"] = Field("disabled", alias="LLM_THINKING")
    llm_context_window_tokens: int = Field(1_000_000, alias="LLM_CONTEXT_WINDOW_TOKENS")
    llm_context_compress_ratio: float = Field(0.8, alias="LLM_CONTEXT_COMPRESS_RATIO")
    llm_history_turns: int = Field(10, alias="LLM_HISTORY_TURNS")
    llm_max_concurrency: int = Field(2, alias="LLM_MAX_CONCURRENCY")
    # 兼容旧名；当前用于 understanding/answer 的所有可重试失败（超时/429/5xx/坏响应）。
    llm_retry_on_429: int = Field(2, alias="LLM_RETRY_ON_429")
    llm_retry_backoff_seconds: float = Field(2.0, alias="LLM_RETRY_BACKOFF_SECONDS")
    llm_daily_token_budget: int | None = Field(None, alias="LLM_DAILY_TOKEN_BUDGET")
    llm_token_estimator: Literal["approx", "tiktoken"] = Field(
        "approx", alias="LLM_TOKEN_ESTIMATOR"
    )
    chat_rpm: int = Field(3, alias="CHAT_RPM")
    chat_daily_turns: int = Field(50, alias="CHAT_DAILY_TURNS")
    chat_max_inflight: int = Field(1, alias="CHAT_MAX_INFLIGHT", ge=1)
    # 2026-11-21 工具平台 P0：聊天默认永久（0）；时间线单独 180 天。
    chat_retention_days: int = Field(0, alias="CHAT_RETENTION_DAYS")
    chat_timeline_retention_days: int = Field(180, alias="CHAT_TIMELINE_RETENTION_DAYS")
    chat_planner_mode: Literal["auto", "rules", "llm"] = Field("auto", alias="CHAT_PLANNER_MODE")
    chat_planner_llm_max_tokens: int = Field(1024, alias="CHAT_PLANNER_LLM_MAX_TOKENS")
    chat_planner_max_repair: int = Field(1, alias="CHAT_PLANNER_MAX_REPAIR")
    chat_max_steps: int = Field(3, alias="CHAT_MAX_STEPS")
    chat_max_tool_calls: int = Field(6, alias="CHAT_MAX_TOOL_CALLS")
    tool_max_concurrency: int = Field(4, alias="TOOL_MAX_CONCURRENCY")
    chat_turn_deadline_seconds: float = Field(60.0, alias="CHAT_TURN_DEADLINE_SECONDS")
    # 2026-12-17：单轮 LLM 调用次数上限（含理解/规划/作答/重试），防模型异常时无限重试。
    chat_max_llm_calls_per_turn: int = Field(12, alias="CHAT_MAX_LLM_CALLS_PER_TURN", ge=1)
    # 单轮 LLM 墙钟预算（与工具 deadline 解耦）：慢模型单次 8–24s，60s 偏紧，默认 300s；
    # 0 = 关闭该护栏（仅保留次数上限）。
    chat_llm_budget_seconds: float = Field(300.0, alias="CHAT_LLM_BUDGET_SECONDS", ge=0)
    chat_timeline_enabled: bool = Field(True, alias="CHAT_TIMELINE_ENABLED")
    # ── 星星助手暂停/恢复 + 澄清等待（2026-12-07）──────────────
    # 关闭时保持旧行为（图不带 checkpointer，澄清为一次性回答）；开启后
    # 「停止」= 暂停（可恢复），澄清走 interrupt 挂起 + Command(resume) 续跑。
    chat_checkpointer_enabled: bool = Field(True, alias="CHAT_CHECKPOINTER_ENABLED")
    # psycopg 连接串（postgresql://...）；缺省用 owner 角色（checkpoint 表由库自建）。
    chat_checkpointer_dsn: str | None = Field(None, alias="CHAT_CHECKPOINTER_DSN", repr=False)
    # checkpoint 保留 7 天；paused/awaiting_input 超时自动结束为 abort。
    chat_checkpoint_ttl_days: int = Field(7, alias="CHAT_CHECKPOINT_TTL_DAYS", ge=1)
    # 拓扑版本：换图时自增，旧 checkpoint 版本不匹配拒绝恢复（防旧状态套新图）。
    chat_graph_version: int = Field(1, alias="CHAT_GRAPH_VERSION", ge=1)
    # 澄清最多追问轮数（超过则结束本轮，提示用户重新提问）。
    chat_clarify_max_rounds: int = Field(2, alias="CHAT_CLARIFY_MAX_ROUNDS", ge=1)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def llm_enabled(self) -> bool:
        """是否允许出站 LLM：none/local 关闭；auto/目录内 provider id 开启。

        key 是否齐备由 `stock_platform.llm_registry` 解析决定，缺 key 时调用侧
        抛 `LLM_NOT_CONFIGURED` 走降级，不在这里静默关掉。
        """
        return self.llm_provider not in ("none", "local")

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _normalize_llm_provider(cls, value: object) -> object:
        """旧值 `glm` 兼容别名 → `auto`；其余原样（目录 provider id 启动期校验）。"""
        if value == "glm":
            return "auto"
        return value

    @model_validator(mode="after")
    def _resolve_public_web_base_url(self) -> Settings:
        """分享链接基址：`PUBLIC_WEB_BASE_URL` → `STOCK_PUBLIC_URL` → 本地 dev server。

        部署侧通常只配 `STOCK_PUBLIC_URL`（web 构建期的同源域名）；此前未单独配
        `PUBLIC_WEB_BASE_URL` 时后端会生成 `http://localhost:5173/s/<token>` 的死链。
        """
        base = self.public_web_base_url.strip() or self.stock_public_url.strip()
        self.public_web_base_url = (base or "http://localhost:5173").rstrip("/")
        return self

    @model_validator(mode="after")
    def _guard_production_secrets(self) -> Settings:
        """生产 fail-closed：禁止 dev 默认/过短密钥静默上线（DEPLOYMENT P0-3.3）。

        漏注入时宁可启动失败，也不能用仓库里公开的默认值签发 JWT 或计算验证码哈希。
        """
        if self.env != "prod":
            return self
        weak: list[str] = []
        if self.jwt_secret == DEV_JWT_SECRET or len(self.jwt_secret) < 32:
            weak.append("STOCK_JWT_SECRET")
        if self.email_code_pepper == DEFAULT_EMAIL_CODE_PEPPER or len(self.email_code_pepper) < 32:
            weak.append("EMAIL_CODE_PEPPER")
        if weak:
            raise ValueError(
                "生产环境密钥未正确注入（必须覆盖 dev 默认值且 ≥32 字符）: " + ", ".join(weak)
            )
        return self

    # ── 帮助中心文档检索（RAG over pgvector，2026-12-22）────────
    # key 只从环境注入（repr=False 防误打印）；缺失时在线工具降级
    # EMBEDDING_NOT_CONFIGURED、索引 CLI 退出码 4。
    siliconflow_api_key: str | None = Field(None, alias="SILICONFLOW_API_KEY", repr=False)
    siliconflow_base_url: str = Field("https://api.siliconflow.cn/v1", alias="SILICONFLOW_BASE_URL")
    kb_embedding_model: str = Field("BAAI/bge-m3", alias="KB_EMBEDDING_MODEL")
    kb_embedding_dim: int = Field(KB_VECTOR_DIM, alias="KB_EMBEDDING_DIM")
    kb_rerank_model: str = Field("BAAI/bge-reranker-v2-m3", alias="KB_RERANK_MODEL")
    # 向量召回条数与重排后返回条数；`KB_RERANK_MIN_SCORE_BP=3000` 即 0.30（H-1）。
    kb_top_k: int = Field(20, alias="KB_TOP_K", ge=1, le=200)
    kb_rerank_top_n: int = Field(5, alias="KB_RERANK_TOP_N", ge=1, le=8)
    kb_rerank_min_score_bp: int = Field(3000, alias="KB_RERANK_MIN_SCORE_BP", ge=0, le=10_000)
    kb_docs_dir: Path = Field(REPO_ROOT / "docs" / "user-guide", alias="KB_DOCS_DIR")
    kb_chunk_max_chars: int = Field(1200, alias="KB_CHUNK_MAX_CHARS", ge=100)
    kb_chunk_min_chars: int = Field(200, alias="KB_CHUNK_MIN_CHARS", ge=0)
    kb_chunk_overlap_chars: int = Field(120, alias="KB_CHUNK_OVERLAP_CHARS", ge=0)
    kb_embed_batch: int = Field(16, alias="KB_EMBED_BATCH", ge=1, le=64)
    kb_http_timeout_s: float = Field(15.0, alias="KB_HTTP_TIMEOUT_S", gt=0)
    kb_max_retries: int = Field(2, alias="KB_MAX_RETRIES", ge=0, le=5)
    kb_rate_limit_per_second: float = Field(3.0, alias="KB_RATE_LIMIT_PER_SECOND", gt=0)

    @model_validator(mode="after")
    def _guard_kb_settings(self) -> Settings:
        """向量维度与切片参数 fail-fast（不一致会让索引与检索静默错位）。"""
        if self.kb_embedding_dim != KB_VECTOR_DIM:
            raise ValueError(
                f"KB_EMBEDDING_DIM 必须等于 {KB_VECTOR_DIM}"
                "（与 platform.kb_chunk.embedding vector(1024) 绑定）"
            )
        if self.kb_chunk_min_chars > self.kb_chunk_max_chars:
            raise ValueError("KB_CHUNK_MIN_CHARS 不能大于 KB_CHUNK_MAX_CHARS")
        if self.kb_chunk_overlap_chars >= self.kb_chunk_max_chars:
            raise ValueError("KB_CHUNK_OVERLAP_CHARS 必须小于 KB_CHUNK_MAX_CHARS")
        return self

    # ── 运维 ──────────────────────────────────────────────
    readyz_timeout_seconds: float = Field(2.0, alias="STOCK_READYZ_TIMEOUT_SECONDS")
    data_dir: Path = Field(REPO_ROOT / "var", alias="STOCK_DATA_DIR")
    fixtures_dir: Path = Field(REPO_ROOT / "fixtures", alias="STOCK_FIXTURES_DIR")

    # ── 计算得到 ──────────────────────────────────────────
    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_local(self) -> bool:
        return self.env in ("local", "test")

    def app_dsn(self) -> str:
        """应用运行时 DSN（stock_app：非 owner、无 BYPASSRLS）。"""
        if self.db_app_dsn_override:
            return self.db_app_dsn_override
        return build_dsn(
            self.db_app_user, self.db_app_password, self.db_host, self.db_port, self.db_name
        )

    def owner_dsn(self) -> str:
        """迁移/DDL DSN（stock_owner）。"""
        if self.db_owner_dsn_override:
            return self.db_owner_dsn_override
        return build_dsn(
            self.db_owner_user, self.db_owner_password, self.db_host, self.db_port, self.db_name
        )

    def sync_owner_dsn(self) -> str:
        """Alembic 离线/同步场景（psycopg 方言）。"""
        return self.owner_dsn().replace("+asyncpg", "")

    def checkpointer_dsn(self) -> str:
        """LangGraph checkpointer 的 psycopg 连接串。

        优先用显式 `CHAT_CHECKPOINTER_DSN`；缺省用 owner 角色（checkpoint 表由
        `AsyncPostgresSaver.setup()` 自建，不归 Alembic，与业务表物理隔离）。
        """
        raw = self.chat_checkpointer_dsn or self.owner_dsn()
        return raw.replace("+asyncpg", "").replace("+psycopg", "")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
