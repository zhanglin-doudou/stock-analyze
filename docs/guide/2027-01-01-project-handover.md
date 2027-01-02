# stock-analyze 项目交接文档（面向 2 年经验全栈工程师）

> 版本：v1.0 ｜ 日期：2027-01-01 ｜ 维护：接任开发者
> 适用对象：即将接手本仓库的全栈工程师（假设已具备 Python/FastAPI、React/TypeScript、PostgreSQL 基础，但**不了解本项目的业务口径与历史约定**）。
> 定位：**唯一的上手入口**。它不重复所有设计细节，而是告诉你「项目是什么、怎么跑、代码怎么分层、哪些口径不能碰、哪里埋了坑、先读什么后读什么」。
> 事实基准：以当前仓库代码、`contracts/openapi.json`、`make api-check` 为准；文档中标注「需核对」的条目为历史文档与现状可能存在漂移之处（见 §10）。

---

## 0. 怎么用这份文档

| 你的情况 | 建议读法 |
|---|---|
| 只有 30 分钟 | §1 项目是什么 → §8 本地启动 → §12 上手路线 Day 1 |
| 第一天上手 | §1、§2、§3、§8、§12 的 Day 1~Day 2 |
| 准备改代码 | 必读 §3.2 分层铁律、§4 关键设计、§9 开发工作流、根 `AGENTS.md` 与子系统 `AGENTS.md` |
| 准备接需求/排期 | §6 业务口径速查、§10 技术债与风险、§11 后期规划建议 |
| 准备上线/运维 | §5 关键流程、§8.6 部署形态、`docs/DEPLOYMENT.md`、`docs/DATABASE.md` |
| 自测掌握程度 | 配套问答测试：[题目卷](2027-01-01-project-handover-quiz.md) / [答案卷](2027-01-01-project-handover-quiz-answers.md)（答案单独成文件，先做题再对答案） |

**一句话版本**：一个面向个人 A 股投资者的「交易复盘平台」——导入券商对账单，算清 FIFO 回合、净值收益、18 项行为指标、五因子归因与基准三线，再叠加认知策略评估、人物画像、LLM 报告与智能问答助手；单机 Docker Compose 部署，模块化单体（Python 后端 + React SPA），PostgreSQL 单库多租户 + RLS。

---

## 1. 项目是什么

### 1.1 产品与用户价值

个人投资者在券商 App 里只能看到「一笔笔成交」，看不到「这笔卖出到底赚没赚、这笔亏损该归因于选股还是买点、自己的交易习惯有没有重复犯错」。本项目把原始对账单变成可复盘的结论：

1. **看清流水**：多券商对账单导入、解析、去重、对账、撤销、修订；
2. **看清交易**：FIFO 回合配对（哪笔买对应哪笔卖、持有几天、股息归属）、回合洞察（持有期分桶、前瞻收益、追涨/止损卖飞等旗标）；
3. **看清账户**：每日资产快照、净值曲线（TWR / XIRR）、基准三线对比；
4. **看清原因**：18 项指标（核心 10 + 探索 8）、五因子归因（选股/板块/买点/卖点/费用 + 残差）、板块配置与集中度；
5. **看清自己**：认知策略文档与规则评估、人物画像（行为标签）、LLM 可定制月报/年报、匿名分享；
6. **随时提问**：星星助手（LangGraph 编排的只读工具问答 + 帮助文档检索），数字来自后端工具，不靠模型编。

线上地址：<https://www.xingst.site>（只做只读确认，不要在线上做写操作/重置数据）。

### 1.2 当前阶段（交接时点快照）

| 维度 | 现状 |
|---|---|
| 一期 | 已完成：认证/多租户/RLS、导入、任务队列、流水维护、契约链路，30/30 端点有验收 |
| 二期 | 核心已完成验收：回合、净值、资产、18 指标、Dashboard、月度编排 API-083、板块 API-087/088、五因子归因、回合洞察、用户偏好、导入映射 v2、LLM 报告、认知策略、人物画像、基准三线、帮助文档检索、匿名分享 |
| 二期剩余（暂停） | 导出（API-059/060）、隐私 API-057、行为规则 API-058、导出前端页、越权全量（Period2-14；`make verify-p2` 已提供）、前端零口径完整规则（5 项约 5 人日） |
| 三期 | 部分落地：对话子系统（Period3-07）、Playwright 前端 E2E（`frontend/e2e/`，独立 workspace `@sa/e2e`，`make e2e` / `make verify-p3`，未接入 frontend CI）；未开始：交易日志、趋势、提醒、Brinson/Carino、限流实装、性能、可观测性 |
| 交付 | Docker + 宿主 Caddy + web 内 nginx 编排与准入清单已落地，部分项「已落地待运行验收」 |
| 规模 | API-Catalog 登记 **166** 个端点，OpenAPI 已实现 **147** 个；Alembic 迁移 **42** 个（0001~0042）；测试文件数百、含 golden/oracle/隔离矩阵 |
| 许可 | PolyForm Noncommercial 1.0.0（**禁止商用**，商用需联系作者获取书面许可，见 `LICENSE`） |

> 进度的权威口径在 `docs/DEV-PLAN-v2.md §0.6` 与 `CHANGELOG.md`（按时间倒序，最新在顶部）。DEV-PLAN §0.6 是 2026-12-13 快照，之后又交付了归因/策略/画像/分享/RAG/资产链重构等，**看进度先看 CHANGELOG 顶部**。

### 1.3 团队与协作背景（重要）

- 项目由**单人 + AI 编码助手**长期迭代而成，因此仓库里有**大量为 AI 写的约束文档**（`AGENTS.md` 体系）和**为可验收而设计的门禁**。接任后请把这些当作团队约定，而不是可选建议。
- 历史决策记录在 `docs/architecture/v2/ADR.md`（ADR-0013~0027）与 v1 ADR；新决策请新建 ADR 而不是改写旧 ADR。
- 需求基线：`docs/prd/PRD-v2.md`（28 FR + 15 NFR）。
- 线上环境为单台云主机 + Docker Compose + 宿主 Caddy + 云主机本机 PostgreSQL 16（5432，**不在编排内**）。

---

## 2. 技术栈全景

| 层 | 选型 | 备注 |
|---|---|---|
| 后端语言 | Python ≥ 3.12，uv workspace | 根 `pyproject.toml` 聚合 6 个包 + 2 个服务 |
| Web 框架 | FastAPI + Pydantic v2 | Router 统一 `APIRouter(route_class=StrictQueryRoute)`，schema `extra="forbid"` |
| ORM / 迁移 | SQLAlchemy 2.0 async + asyncpg + Alembic | 多 schema：`platform` / `ledger` / `review` / `market` |
| 数据库 | PostgreSQL 16+，多 schema + RLS | dev 镜像 `pgvector/pgvector:pg16`（迁移 0039 需要 `vector` 扩展） |
| 任务队列 | **PostgreSQL 自建队列**（`platform.job`）+ 独立 worker | `FOR UPDATE SKIP LOCKED`、租约/心跳、单飞部分唯一索引、链式 job、按 kind 分车道 |
| 认证 | JWT access（HS256，15min，仅内存）+ refresh opaque（HttpOnly cookie，30d 轮换+复用检测）+ PAT | 密码 Argon2id；邮箱验证码（注册/找回） |
| AI 编排 | LangGraph `StateGraph`（固定拓扑）+ langchain-openai `ChatOpenAI` 兼容层 | 供应商：智谱 GLM（`GLM_API_KEY`）、小米 MiMo（`MIMO_API_KEY`）；测试用 `FakeProvider` |
| 检索（RAG） | pgvector + 硅基流动 `bge-m3` embedding / `bge-reranker-v2-m3` rerank | 只索引 `docs/user-guide`，离线 CLI `make index-docs` |
| 外部数据 | akshare（行情/THS 目录）、同花顺板块详情页抓取、中证指数 csindex（基准权重） | 只在 `*_MODE=live` 下由 CLI 同步进 `market.*` 缓存，**API 读路径不联网** |
| 前端 | Vite 5 + React 18 + TypeScript 5（strict）+ React Router 6 + TanStack Query 5 | 状态/数据请求以 TanStack Query 为主 |
| UI / 图表 | Tailwind 3.4（`tw-` 前缀、`preflight:false`）+ Radix 包装层 + Nivo 0.99 + assistant-ui | 图标走 `@radix-ui/react-icons` 重导出；导航图标自研 |
| 前端测试 | Vitest 2 + Testing Library | `pnpm -r test`；另有构建体积预算（JS ≤220KB gzip / CSS ≤30KB gzip） |
| 质量 | ruff、mypy strict、import-linter（L1–L5）、pytest、vitest、tsc、mutmut、hypothesis | CI：`.github/workflows/frontend.yml`、`p2-metrics.yml` |
| 部署 | Docker 多阶段镜像（api/worker 同镜像不同入口）+ nginx（web 容器内）+ 宿主 Caddy（TLS） | `infra/` 下有 compose/docker/nginx/caddy/postgres/observability |

**明确未引入**（不要假设已安装）：ECharts、Redis/Celery/Kafka、K8s、MSW。
**Playwright 是已引入的**：前端 E2E 在 `frontend/e2e/`（独立 workspace `@sa/e2e`，`@playwright/test ^1.56`，`pnpm e2e` / `make e2e`，默认串行、指向本地 `make dev` 的 5173 或 `E2E_BASE_URL`；不在 `pnpm -r test` 里，也未接入 `.github/workflows/frontend.yml`，靠 `make e2e` / `make verify-p3` 执行）；后端 API-172 分享截图用 Python `playwright`（本地需 `uv run playwright install chromium`，API 镜像已装 Chromium）。

---

## 3. 架构与代码结构

### 3.1 运行时架构

```
浏览器 SPA（React/Vite）
   │ 同源 /api/v1（无 CORS）
   ▼
宿主 Caddy（TLS 终止）→ web 容器 nginx（静态 + /api 反代 + 限流 + 安全头）
   ▼
FastAPI api × N（无状态）：中间件（request_id → 认证 → 租户 → 限流）→ router → 应用层
   ├─ 读路径：review / ledger 用例 → PostgreSQL（RLS）
   ├─ 长任务：写 platform.job → 202 + Location /jobs/{id}
   └─ 助手对话：/chat（SSE）→ LangGraph → LLM（出站 HTTPS）→ 只读工具 → review 应用层
   ▼
worker（按 WORKER_LANE 分车道）：SKIP LOCKED 认领 job，租约/心跳，链式投递
   ▼
PostgreSQL 16（platform / ledger / review / market）+ pgvector
   ▲
CLI（stock_api.cli）：sync-market / sync-sectors / sync-instruments / sync-benchmark / index-docs / seed-*
```

核心原则：
- `core` 是**零 I/O、零 wall-clock** 的纯计算内核，由应用层单向调用；
- 外部行情/板块/基准只经 CLI 同步进 `market.*` 公共缓存（无 RLS、可再生），API 读路径只读缓存；
- 长任务一律异步（202 + JobQueue + SSE/轮询），写操作幂等 + 审计 + RFC 7807 错误体。

### 3.2 后端分层（import-linter 强制，`make typecheck` 即跑）

| 层 | 包 | 职责 | 允许依赖 |
|---|---|---|---|
| L1 | `stock_contracts` | DTO、StrEnum、错误码、常量（标度/容差）、Clock 端口、语义契约 | 无 |
| L2 | `stock_core` | 纯计算：`values`（标度整数）、`fifo`、`nav`、`metrics`、`stats`、`attribution`、`insights`、`sector`、`trade_flags`、`preferences`、`kb`、`strategy_*` | contracts |
| L3 | `stock_platform` | DB/会话、配置、JobQueue、幂等、限流、TenantContext、行情/板块数据源、LLM 注册表、邮件、审计、KB 索引 | contracts、core |
| L4 | `stock_ledger` | 账本域：模型、解析器、导入/分类/对账/流水应用层、仓储 | contracts、core、platform |
| L4 | `stock_review` | 复盘域：回合/资产/净值/指标/归因/板块/策略/画像/上下文应用层与仓储 | contracts、core、platform（可依赖 ledger 契约） |
| L4 | `stock_delivery` | 交付域：星星助手（chat 图/工具/提示词/校验）、报告生成、策略抽取与画像短评 | contracts、core、platform、review |
| L5 | `stock_api`（`backend/services/api`） | FastAPI 路由、schema、deps、中间件、CLI、OpenAPI 元数据 | 全部下层 |
| L5 | `stock_worker`（`backend/services/worker`） | job handler、runner、心跳/租约、车道 | 全部下层 |

违反分层即阻断提交；需要共享的对象上提到 `stock_contracts`，不要在下层 `import stock_api.*`。

### 3.3 目录地图（接手先认路）

```
stock-analyze/
├── AGENTS.md                  # 跨子系统强制约定（第一入口）
├── README.md                  # 项目说明 + 快速开始 + 常用命令
├── CHANGELOG.md               # 按时间倒序的交付记录（最新在顶部）
├── Makefile                   # 所有入口命令（make help 查看）
├── contracts/openapi.json     # OpenAPI 快照（make api-snapshot 生成，勿手改）
├── config/llm_providers.json  # 模型目录（改后需重启）
├── fixtures/market/           # 行情/板块/账单夹具（replay 模式）
├── infra/                     # compose / docker / nginx / caddy / postgres / observability
├── scripts/ci/                # 门禁脚本（gate_endpoint_coverage.py 等）
├── backend/
│   ├── packages/{contracts,core,platform,ledger,review,delivery}/
│   ├── services/{api,worker}/
│   ├── migrations/versions/   # 0001 ~ 0042
│   └── tests/{unit,contract,api,integration,isolation,golden,oracle,perf,architecture}/
├── frontend/
│   ├── apps/web/src/          # pages / layout / assistant / charts / ui / api / store / lib / guide
│   └── packages/api-client/   # http.ts 手写传输层 + contract.ts + generated/schema.d.ts
└── docs/
    ├── guide/                 # 本交接文档、Vibe Coding SOP、star-assistant 指南
    ├── architecture/          # 按日期命名的设计文档（设计真相）
    ├── architecture/v2/       # Architecture / API-Catalog / ADR / Testing / Reliability / Extensibility
    ├── prd/、reviews/、tasks/、user-guide/、ops/
    ├── DEV-PLAN-v2.md、DATABASE.md、DEPLOYMENT.md、Architecture-v2.md
```

### 3.4 数据模型总览

| Schema | 内容 | RLS |
|---|---|---|
| `platform` | `user` / `refresh_token` / `api_token` / `login_attempt` / `rate_limit_bucket` / `email_verification_code` / `email_code_send_throttle` / `config_release` / `schema_version` / `backup_run` / `audit_log` / `job_event`；租户表 `job` / `idempotency_key` / `user_setting` / `outbox_event` | 租户表启，认证/系统表不启（原因见 `docs/DATABASE.md §2.1`） |
| `ledger` | `trade` / `trade_history` / `import_batch` / `import_preview` / `quarantine_row` / `summary_rule` / `reconciliation` / `import_template` / `import_bill_type` / `import_column_rule` | 全部启 |
| `review` | `round` / `round_fill` / `round_build_state` / `nav_daily` / `asset_daily` / `asset_build_state` / `metric_result` / `metric_dependency` / `trade_reason` / `trade_forward_return` / `trade_flag` / `holding_daily` / `trade_context` / `strategy_document` / `strategy_rule` / `strategy_eval_run` / `persona_snapshot` / `persona_share` / `report` / `prompt_template` / `report_schedule_event` …（以迁移为准，共 42 个迁移） | 租户表启（能力表 `persona_share` 等按设计例外） |
| `market` | `daily_bar` / `pull_range` / `sector` / `sector_member` / `benchmark_member` / `sector_bar` / `sector_pull_range` / `sector_sync_state` / `instrument` / `instrument_sync_state` | **无 RLS**（公共缓存，可再生） |
| `platform.kb_*` | `kb_document` / `kb_chunk`（`embedding vector(1024)` + HNSW）/ `kb_ingest_run` | **无 RLS**（公共静态内容） |

> `docs/DATABASE.md` 的迁移清单只写到部分迁移（见 §10 文档漂移），完整结构请以 `backend/migrations/versions/` 为准。

---

## 4. 关键技术设计（必须理解的 15 件事）

> 这一节是「踩坑成本最高」的部分。每条都对应根 `AGENTS.md` 或设计文档中的硬约定，改代码前请先确认自己理解。

### 4.1 标度整数：全仓禁止 float

- 内部金额/价格/数量/比率一律整数 `*_units`（`BigInteger`），API 边界才转定点字符串。
- 标度：金额 2 位（`SCALE_AMOUNT`）、价格 6 位（`SCALE_PRICE`）、数量 4 位（`SCALE_QTY`）、比率 8 位（`SCALE_RATIO`）；类型在 `stock_core.values`：`Money` / `Price` / `Qty` / `Ratio`（`Scaled` 子类）。
- `Scaled` 不允许用 float 构造（`Price.from_decimal(1.5)` 抛 `TypeError`）；用字符串 / `Decimal` / 标度整数；舍入用 `ROUND_HALF_UP`（`Ratio` 用 `ROUND_HALF_EVEN`）。
- 前端同样禁止把定点字符串转 `number` 做业务算术（零口径，见 §4.14）。
- **为什么**：浮点误差会在对账、收益复算里累积成「假断链」。

### 4.2 时间与 Clock 注入

- domain/core/application 禁止 wall-clock（`datetime.utcnow()`、`time.time()`），一律通过 `stock_contracts.clock.Clock` 注入（`now()` / `today()` / `business_today()`）；生产 `SystemClock`（UTC 存储、东八区业务日），测试 `FrozenClock`。
- 交易日期口径用 `stock_core.trading_calendar` / `insights.calendar`，不要自己写「自然日减 N 天」。
- **为什么**：可确定性复放（seed 用 `FrozenClock(2026-10-01)`），否则时间相关逻辑无法测试。

### 4.3 多租户双层隔离（RLS + 仓储显式 user_id）

- 应用层：仓储方法签名显式收 `user_id`（`async def method(self, session, user_id, ...)`），API 层用 `async with state.db.session(user_id=uid, begin=True) as session:`；`TenantContext` 只从 token 取，不可由请求参数覆盖。
- 数据库层：租户表全部 `ENABLE ROW LEVEL SECURITY` + 策略 `tenant_isolation`（`user_id = current_setting('app.user_id')::uuid`，未设置即 fail-closed 0 行）；每事务 `SET LOCAL app.user_id`；连接归还强制 `RESET`。
- 三角色：`stock_owner`（迁移/测试，不受 RLS）/ `stock_app`（API/worker 运行时，非 owner、`NOBYPASSRLS`）/ `stock_backup`（只读）。**禁止用超级用户跑应用**。
- worker 例外：`WorkerRunner` 持两套池，`queue_db`（owner）只用于跨租户 `claim/reap_expired_leases/heartbeat`，业务 handler 仍走 app 会话。
- 跨账号访问资源一律 **404 + `NOT_FOUND`**（不泄露存在性）；admin 读业务明细 → **403 `ADMIN_CANNOT_READ_TRADES`**（身份越权）。
- `market.*` 与 `platform.kb_*` 是公共数据，无 `user_id`、无 RLS（`SectorRepository` 公共查询不收 `user_id` 是显式例外，需在 docstring 说明）。

### 4.4 契约先行链路（OpenAPI 单源）

```
改 API-Catalog §1/§3/§6 → openapi_meta.OPERATION_META → router + schema(operation_id)
→ 用例 + 隔离矩阵 + 契约计数 + gate_endpoint_coverage 常量
→ make api-snapshot && make api-check && make sdk
```

- 契约单源：FastAPI 生成的 OpenAPI 3.1 → 快照 `contracts/openapi.json` → `openapi-typescript` 生成 `frontend/packages/api-client/src/api/generated/schema.d.ts`（**勿手改**）。
- 新增端点必须同步「三处门禁数据」：`scripts/ci/gate_endpoint_coverage.py` 常量、`stock_api/openapi_meta.py` 的 `OPERATION_META`、`backend/tests/isolation/test_isolation_matrix.py` 的四张矩阵（或 `gate_tenant_coverage.py` 的 `EXEMPT` 写明原因）。漏一处 `make test-p2` 就红。
- 每个 API-ID 至少 3 条用例：happy / 越权 / 关键错误码，命名 `backend/tests/api/test_api_NNN_*.py`。
- 错误一律 `raise ApiError(ErrorCode.X, detail=...)`，禁止 `HTTPException`、禁止字符串错误码；响应体由 RFC 7807 中间件生成（`code/user_message/what_to_do/retryable/request_id/errors[]`）。新错误码改三处：`stock_contracts/errors.py` → API-Catalog §3 → `make api-check`。
- `missing[]`、`sample_status`、`status=blocked/degraded` 是 **200 响应里的降级语义**，不是 `ErrorCode`。

### 4.5 认证与会话

- 会话 access JWT（HS256，`sub/role/aud/jti`，15 分钟）**只存前端内存**（模块变量 + `useSyncExternalStore`），页面刷新由 `POST /auth/refresh` 静默恢复。
- refresh token 是不透明串，DB 存 SHA-256，**轮换 + 复用检测**，放 HttpOnly cookie `sa_refresh`（`SameSite=Lax`、`Path=/api/v1/auth`、prod `Secure`）；前端不读不传。
- PAT（`pat_` + 43 字符，仅创建时明文返回一次，DB 存哈希）用于脚本/CI，scope `read`/`write`（read 只允许 GET/HEAD）。
- 同一请求只允许一种凭证（两种 → `401 MULTIPLE_CREDENTIALS`）；所有 401 带 `WWW-Authenticate: Bearer realm="api"`。
- 密码 Argon2id；登录失败限速；邮箱验证码（注册/找回密码，`purpose=register|reset_password`，带冷却与小时/日配额；找回密码未注册邮箱返回 404 `EMAIL_NOT_REGISTERED`）。
- 决策依据：ADR-0027（access 内存 + refresh HttpOnly cookie）。

### 4.6 异步任务：PG 队列 + worker 车道 + 链式 job

- `platform.job` 表 + `FOR UPDATE SKIP LOCKED` 出队；租约（默认 90s）/心跳续租/过期回收；重试指数退避；`Idempotency-Key` 与 `scope_key` 部分唯一索引实现**单飞**；`job_event` 表提供 SSE 事件流（`Last-Event-ID` 续传）。
- 长任务一律 `202 Accepted` + `Location: /api/v1/jobs/{id}`；`GET /jobs/{id}` 轮询兜底，SSE 只是优化。
- **链式 job（2026-12-30 重构后，务必按新语义理解）**：
  - `POST /assets/build`（API-082）：`sync_asset_quotes → build_assets`（成功后入队 `build_trade_context`）
  - `POST /jobs/rebuild-period`（API-083）：`sync_asset_quotes → rebuild_period`（单事务 rounds → assets → nav → metrics）
  - `POST /reports` / 自动报告调度（API-039）：`sync_asset_quotes → rebuild_period → report_generate`
  - 入口 job 终态的 `result_ref=/api/v1/jobs/{下一段 job_id}` 逐段暴露；前端 `useStaleAssetBuild` 按 `result_ref` 续订；`sync_asset_quotes` 失败/超时**仍继续**投递后续，**取消则不投递**。
  - 单飞 scope：`sync_asset_quotes` 用 `{user}:assets`（同参复用、异参 409）、`rebuild_period` 用 `{user}:period:{period}`、`report_generate` 用 `{user}:report:{type}:{period}:{trigger}`。
- Worker 车道：`WORKER_LANE=assets` 只消费 `build_assets` + `rebuild_period`（各自独立并发配额，默认每进程 2+2）；`general` 消费其余 kind（单进程 2 协程，含 `sync_asset_quotes`、`report_generate`、`build_trade_context` 等，且只有 general 跑 `_reaper` 与自动报告调度）；`all` 仅单机开发/测试。多进程由 compose 副本编排。
- 所有 job kind 统一最大执行时长 **300s**（`WORKER_JOB_TIMEOUT_SECONDS`），超时回滚事务、终态 `failed` + `JOB_TIMEOUT`、不重试。
- `sync_asset_quotes` 是无状态 handler（`STATELESS_HANDLERS`）：短读事务检测 → 无事务整批补拉（预算 240s）→ 短事务链式入队 + finish；按 `PositionReplay` 推演每只证券持仓区间，清仓后不再拉到 `end`。
- 设计依据：`docs/architecture/2026-12-30-assets-quote-prefetch-and-worker-lanes.md`。

### 4.7 账单导入（ledger 域）

- 券商无关映射 v2（Period2-20）：**列映射 + 账单类型**两阶段确认；用户模板 `import_template`、管理员列规则 `import_column_rule`、预设账单类型 `import_bill_type`；legacy 路径已下线（迁移 0028）。
- `POST /imports/preview` **不落库**（预览草稿存 `import_preview`，含 `quarantine_rows` 隔离明细）；提交后走 202 异步 job。
- 去重：`dedupe_key + occurrence_idx` 的 bag 去重（同日同价同量多笔不会被吞并）；批次可撤销（同步软删 + 失效标记），支持 origin/增量撤销。
- 超卖人工修订（API-107~109）：对账单缺口造成的超卖卖出可补录未配对成本并选择是否计入打新；服务端注入资金腿 + 买入腿，注入行带 `revision_of` 标记、不混入真实成交；支持撤回；重算回合与资产。
- 数据治理：API-110 重置本人 `ledger`/`review` 业务数据（不可撤销、二次确认，保留账号/偏好/审计）；API-111 查询旗标是否需要重建及未覆盖月份。
- 解析器在 `stock_ledger/parsers/`（`huatai.py`、`columns.py`、`mapping.py`、`profiles.py`、`table.py`、`dedupe.py`），对账单 fixture 在 `fixtures/market/`。

### 4.8 FIFO 回合与回合洞察

- 纯计算在 `stock_core/fifo/`（`engine.py` 稳定配对、`dividend.py` 股息归属、`bridge.py` 桥接恒等式、`calendar.py`），独立 oracle 在 `backend/tests/oracle/naive_fifo.py`（**禁止用被测代码生成期望值**）。
- 支持分批减仓、送转/配股、股息按除息日持股数归属；`review.round` / `round_fill` 落库，`round_build_state` 增量水位。
- 回合洞察（Period2-18，API-090~094）：持有期分桶（scalp/short/position/long）、买卖 5/10/20 日 B0~B3 前瞻收益（真实交易日历、缺失显式 `null`）、状态旗标（抄底/止损卖飞/止盈卖飞、收益回撤、日内做T/波段做T、日内调仓）、逐笔买卖理由与覆盖率；数字全部后端格式化。
- 账单旗标：20 码判定结果 `review.trade_flag`，受用户偏好影响，带 `flags_hash` 与 `stale_months`；改偏好不会自动重算，需「立即重算」（API-097）或 `rebuild_trade_flags` job。

### 4.9 净值与资产表

- 净值：`review.nav_daily`，份额法 TWR + XIRR/MWR，期初资产反推（`back_solved`），`MWR−TWR` 差异；不可靠区间标 `NAV_UNRELIABLE`，不输出数字。纯计算 `stock_core/nav.py`。
- 资产表：`review.asset_daily`（CHECK `total_assets_units = cash_units + market_value_units`、`holding_count >= 0`，不建 `market_value >= 0`，超卖按 0 截断）+ `asset_build_state`（水位线 + `version` 乐观锁）。
- 增量构建：变更指纹 + 水位线 + 45 天安全窗（`SAFETY_DAYS`）；增量结果必须与全量逐行相等（有测试）。
- **`build_assets` 是持仓/金额的唯一写入者**：`holding_daily`、`exposure`、资产表、净值都由它产出；`POST /holdings/rebuild`（API-134）只刷新行业列；`build_trade_context` 单独重建逐笔上下文。
- 行情缺口由前置 `sync_asset_quotes` 负责，`build_assets` 不再拉行情（只读缓存，缺行情按 blocked/degraded 语义表达）。
- 估值口径：**不复权**（ADR-0025，D1）；`market.daily_bar.adjust` 恒为 `''`；`MARKET_LIVE_ADJUST` 只接受空串。债券/伪代码/货基按含费成本估值（`stock_platform.symbols.needs_quote`），可转债归并 canonical 代码。

### 4.10 指标引擎（18 指标）

- 指标定义 `MetricDef`（注册表 `stock_review/metrics/registry.py`），框架代算 `n / CI / inputs_hash / sample_status / status / conclusion`；依赖 DAG + 环检测（`metrics/engine.py`），物化表 `review.metric_result`（唯一键 `(user_id, metric_id, period, definition_version, params_hash)`）。
- 门禁状态机：样本不足（N<10 → `insufficient` 且 `conclusion=null`）、口径变更（`definition_version` bump → 新版本行、旧行保留标 stale）、数据不可用（`blocked` 时**不返回 `value`**，前端无法显示错误数字）。
- 18 个指标 = 核心 10 + 探索 8，分绩效/择时/行为/选股四域；`/metrics` 列表、`/{id}` 详情、`/explain`、`/drilldown` 三段式；`/metrics/catalog` 目录。
- 纯计算在 `stock_core/metrics/*` 与 `stock_core/stats/*`（bootstrap、drawdown、regression、t-stat、wilson）；golden 期望值来自手算表或独立 oracle（`tests/oracle/naive_metrics.py`）。
- 口径变更必须走 `definition_version`（`MAJOR.MINOR`），不要直接改旧定义。

### 4.11 五因子归因

- `GET /attribution`（API-036）+ `/attribution` 页；五因子：选股、板块、买点、卖点、费用；恒等式 `Σ因子 + 残差 = 区间损益`。
- 残差七桶：公司行动、未归因价格、无持仓股息、利息、打新收益、其他、估值差。
- 降级只由「未归因标的损益」超容差（期末总资产 **0.2%**）触发；其余桶与 `VALUATION_GAP_ABOVE_TOLERANCE`（info）只披露不改状态。
- `new_stock` 按本期窗口判定；打新损益进账户级 `ipo_pnl`；期初缺板块指数 bar 可回退节后首根并标 `SECTOR_BAR_FALLBACK`（info）。
- **lookahead 例外**：默认 fail-closed；仅当 `SECTOR_LOOKAHEAD_ENABLED=true` 且请求 `classification_lookahead=allow` 且经人工批准时，允许用最早可用快照并标 `classification_lookahead=true` / `missing[]=SECTOR_CLASSIFICATION_LOOKAHEAD`（info，不改 status）。描述性板块看板与 Brinson **不得**使用该例外。
- 纯计算在 `stock_core/attribution/*`，应用层在 `stock_review/attribution/*`。设计：`docs/architecture/2026-11-02-five-factor-attribution.md`。

### 4.12 板块数据口径（最容易被写错的地方）

1. **行业与概念必须分开**：
   - 行业（同花顺 THS 扁平一级，成员互斥）：权重分母是 `E_map`（已映射权益市值），`Σweight≈1`、`Σactive≈0`；覆盖率 `coverage=Σmapped/Σequity` 独立披露，`coverage<90%` → `insufficient` 且 HHI=null；未分类单列，不摊入行业。
   - 概念（THS，多归属，**不可加总**）：只输出 `exposure/overlap`，**不输出** `weight/active`；`Σexposure>1` 时响应必须带 `caveat`，`weight_mode="overlapping"`。
2. **禁止等权近似**：基准成分权重缺失 → `active_*` 全 `null` + `missing[]` 码 `SECTOR_BENCHMARK_WEIGHTS_MISSING`；禁止用等权/总资产分母冒充。
3. **`market.*` 是公共缓存（无 RLS）**：同步只走 CLI（`make sync-sector-industry` / `sync-sector-concept` / `sync-sector-bars`，`SECTOR_MODE=live`）；API 读路径只读缓存、不联网。
4. **占位/缺失一律 200 + `missing[]`**，不可用数值显式 `null`，禁止输出 0；`missing[]` 是响应字段不是 `ErrorCode`。
5. **分类版本与时点**：`classification_version`（默认 `THS`）随响应透出；成分按 SCD2 时点区间读取，缺失 fail-closed（`not_covered`）。
6. **THS 同步链路**（`sector_live.py`）：目录用 akshare `stock_board_industry_name_ths` / `stock_board_concept_name_ths`；成分抓同花顺板块详情页分页表格（需 `User-Agent` + `Referer`）；登录态 `SECTOR_THS_COOKIE` 缺失/失效 **fail-closed**（整批放弃、不写 `market.*`，旧快照保留）；完整性闸门（按 `page_info` 逐页、行数/去重不一致整批失败）；限速（默认 8 req/s）、板级并发（默认 6）、连续 403/429 触发 WAF 熔断 `SectorWafBlockedError`。
7. **前端零口径**：板块页只渲染后端 `*_pct`/`*_display`；偏好条宽度用后端绝对百分比串（去符号）作 CSS 宽度，不做 `Number()/parseFloat`。
8. 概念过滤（`off/hide/exclude`）在**读路径**生效：`off` 严格零变化，`hide/exclude` 只裁剪行/TopN 并显式披露 `filters`/`filtered_*`。

> 注意：ADR-0026 写的是早期方案（申万三级 + 东财概念），**现行口径已改为同花顺 THS**（见根 `AGENTS.md` 板块铁律与设计 `2026-10-31-sector-data.md`）。这是已登记的文档漂移项（§10）。

### 4.13 基准目录与三线看板

- `market.instrument` 类型化目录（`idx:` / `etf:` / `stock:` 前缀 + 历史别名 `source=legacy`）；`make sync-instruments` 做 upsert/缺席计数/连续 2 次缺席才墓碑/80% 实体与 20% 墓碑尖峰守卫（失败保留旧目录）；基准行情走 CLI `sync-benchmark`。
- 用户设置基准：`PUT /settings/benchmark`（API-056，CAS/幂等/审计/覆盖校验；`null` 恢复默认）。
- 三线图：`GET /assets/chart`（API-085）返回总资产 / 累积收益 / 基准三线（基期=100）+ 原始值表 + `status=ok/degraded/empty`；blocked 行可见但不入轴；**基准缺失显式降级、不静默回退 `hs300_tr`**；`/nav` 的 benchmark 缺省跟随用户设置。

### 4.14 前端架构与「零口径」

- `@sa/api-client` 是唯一数据入口：`http.ts` 手写 fetch（Bearer 注入、RFC 7807 解析、401 刷新重放、SSE 流）；`contract.ts` 是 generated 类型的唯一引入口；页面禁止裸 `fetch`/axios/重复 DTO。
- 零口径：前端只渲染后端 `value / conclusion / method / drilldown / status`，**不解析定点字符串、不做业务算术、不拼结论**；格式化白名单在 `lib/format`（仅展示）。已启用 ESLint 规则（`parseFloat/parseInt/Number/toFixed`）+ `charts/zero-caliber.test.ts` 全 src 扫描；完整规则（禁算术、禁结论拼接、禁裸 fetch、禁裸术语与 AST 断言）**尚未补齐**（Period2-15 暂停项）。
- SSE 用 `fetch` + `ReadableStream` 解析（`EventSource` 不能带 Bearer 头）；任务完成公共 hook `lib/useJobCompletion.ts`（SSE + 低频轮询兜底），不要每页复制一套。
- 路由/导航：一级页（`/dashboard`、`/rounds`、`/rounds-insights`、`/metrics`、`/strategies`、`/chat` 等）无返回按钮；二级/三级页左上角自动出现 `BackToParent`（sticky 在顶栏下）；面包屑由 `layout/navigation.ts` 的 `pageMeta` 生成，页面内禁止手写；中间层级必须用 router `Link`（禁止裸 `<a href>`）。
- 公开路由（`RequireAuth` 之外）：`/s/:token`（报告分享）、`/s?token=...&type=persona`（画像分享）、`/404`、登录/注册/找回。
- 设计系统：Tailwind `tw-` 前缀、`preflight:false`；Radix 必须经包装层；图标优先 `@radix-ui/react-icons` 重导出；图表 SVG + Nivo 边界见 `apps/web/AGENTS.md`。
- 构建预算：首屏 JS ≤220KB gzip、CSS ≤30KB gzip（`pnpm budget`）。
- E2E：`frontend/e2e/`（独立 workspace `@sa/e2e`，Playwright，21 个 spec），执行方式与 CI 现状见 §8.5。

### 4.15 星星助手（对话子系统）

> 这是全仓最复杂的子系统，单独文档见 `docs/guide/star-assistant/01-developer-architecture.md`（架构）与 `02-agent-learning-guide.md`（学习路径）。这里只给交接必须知道的骨架。

- 入口：`POST /chat`（SSE）+ 前端悬浮窗「星星助手」/`/chat`/`/chat/history`；单会话（`platform.chat_conversation` `user_id` 唯一）。
- 编排：`stock_delivery/chat/graph.py` 固定 LangGraph `StateGraph` 拓扑；`runtime.py` 负责重试/预算/落库；`understanding.py` 语义理解；`tools/`（registry → planner → executor）唯一工具路径（`TOOL_PLATFORM_ENABLED` 已下线）。
- **13 个启用中的只读工具（15 个内置）**：含 `portfolio_snapshot`、`period_summary`、`benchmark_summary`、`trades_query`（默认 `summary`）、`rounds_query`（仅 7 个展示字段 + 顶层旗标聚合）、`load_report`、`docs_search`（RAG，单轮最多 2 次）等；归因/板块工具 2026-12-15 下线；工具只能只读、不直连 SQL，经 review 应用层。
- 语义契约单一来源：`stock_contracts/chat/catalog.py`（Intent/Capability/Constraints + 工具 Data Contract）；Planner 模式 `CHAT_PLANNER_MODE=auto/rules/llm`（`llm` 失败不回落规则）。
- 模型：`config/llm_providers.json` 目录 + 用户 `llm_prefs` 动态路由（智谱 GLM-4.7-Flash / GLM-4-Flash、小米 mimo-v2.6-flash/pro）；`LLM_PROVIDER=none` 走模板降级；改目录/`.env` 需重启。
- 校验与降级：`validator.py` 校验答案中的数字必须来自工具证据；LLM 失败/未配置返回模板化答案，不编数字。
- 暂停/恢复：停止=暂停（`paused`，可恢复）；`resume` 断点续跑、`clarify` 用 `Command(resume)` 恢复 `interrupt()`（最多 2 轮）；新 turn 开启即作废旧 pending turn；在途闸门 `CHAT_MAX_INFLIGHT`；`CHAT_CHECKPOINTER_ENABLED=true` 时用 LangGraph `AsyncPostgresSaver` 持久化断点（`thread_id=turn_id`，TTL 7 天）。
- 回放：`chat_turn` / `chat_tool_call` / `chat_llm_call` / `chat_turn_event` 入库，前端 trace 时间线可回放。
- 上下文：10 轮窗口 + 800K 压缩（摘要写 `chat_conversation.summary`）。
- 已知问题：in-flight 与取消是**单进程内存**（多副本部署退化）；checkpoint 落盘完整 messages/tool args 到无 RLS 的断点表（P0，见 §10）。

### 4.16 报告、认知策略、人物画像、分享、审计（一句话版）

- **LLM 报告**：`review.report` 薄元数据 + 正文复用报告专用 `chat` 会话；模板为用户可编辑 skill.md（`review.prompt_template`，`purpose=report|persona`）；worker `report_generate`（plan-execute→至多一轮 replan→compose→validate）+ 自动调度（最后交易日 16:30、宽限 3 天、超窗记 missed、部分唯一索引硬去重）；生成前 `data_quality` 覆盖闸门、未知数字触发 `unknown_number` 重试 1 次；**HTML/PDF 下载（API-042）已移除**；SSE 进度 API-129 支持三段前置链同流切换。
- **认知策略**：策略文档版本化（`If-Match` 乐观锁，内容不变不建版本）；激活/归档需 ≥1 条已确认规则；单激活约束（迁移 0042 部分唯一索引，冲突 409 `STRATEGY_ACTIVE_CONFLICT`）；LLM 抽取 12 类规则（保留 `source_span/source_quote/confidence`）并逐条编辑/确认/拒绝；按期间评估（`inputs_hash` 复用 200 / `force` 202、`cancelled`、证据清单），四态结果（样本不足/不适用/违反/通过）；三模式对比。
- **人物画像**：期间收敛为半年度/年度/自定义（`stock_contracts.periods` 唯一解析，引擎 `persona_engine@1.2.0`，门槛 half 40/15/15/8、year 60/20/20/10、custom 5/3/3/2）；基于暴露/回合/规则结果给行为标签与维度说明，与认知策略/评估解耦；只消费当前 `active` 策略的 succeeded run；可选 LLM 短评（`use_llm`，kill switch `PERSONA_COMMENT_ENABLED`），短评与快照同行（`llm_comment_*`），不存正文到审计。
- **分享**：报告分享（API-043~045/130）与画像分享（API-168~171）——匿名只读、token 哈希命中、一资源一活跃链接、撤销即 410 `SHARE_EXPIRED`、双桶限流、`no-store`/`noindex`；报告分享是分享时点快照，画像分享读该区间最新快照；公开页 `/s/...` 不渲染 trace/账号信息。
- **分享截图**（API-172）：后端 Playwright Chromium 2x 整页截图（桌面 1200 / 移动 440 宽），仅允许 `PUBLIC_WEB_BASE_URL` 同源分享页并规范化 URL（防 SSRF），用户窗口限流（默认 10/60s）、并发 1、排队超 10s 快速 429、取消 499。
- **审计**：`platform.audit_log` 只追加（迁移 0031）；本人视图 `/audit`（API-065，action/target_type/from/to + 服务端游标分页）；admin 聚合 API-066 仍为 API-only。

---

## 5. 关键业务流程走查（端到端）

### 5.1 主数据链（导入 → 看板 → 报告）

```
上传对账单 → POST /imports/preview（不落库，列映射+类型两阶段确认）
  → POST /imports（202 + job，bag 去重、隔离区、批次记录）→ worker 解析入库
  → ledger.trade（软删/恢复/历史/修正，ETag/If-Match）
  → FIFO 回合（round/round_fill，rebuild_rounds / 自动触发）
  → sync_asset_quotes（补行情缺口）
  → build_assets（资产/持仓/暴露，唯一写入者）→ build_trade_context（逐笔上下文）
  → rebuild_period（rounds → assets → nav → metrics，单事务）
  → GET /dashboard、/assets、/nav、/metrics、/attribution、/sectors、/assets/chart
  → POST /reports（202：sync_asset_quotes → rebuild_period → report_generate）
  → /reports 查看 / 分享 / 截图
```

首次使用注意：`seed-demo` 只导入账单并建回合，**资产/净值/指标需构建**（前端 `/metrics` 点「按月构建复盘数据」= API-083，或直接调 API-083）。

### 5.2 一次问答（星星助手）

```
POST /chat（SSE）→ 写 chat_turn（running）→ 在途闸门检查
  → 语义理解（Intent/Capability）→ Planner（rules 或 LLM）选只读工具
  → ToolExecutor 经 review 应用层取数（带 user_id/RLS）→ 结果落 chat_tool_call
  → compose 调 LLM（流式）→ validator 校验数字来自工具证据
  → 失败/未配置降级模板 → 写 chat_message → 终态（done/paused/awaiting_input）
  → 前端按 SSE 事件渲染 + trace 时间线回放
```

### 5.3 一次策略评估

```
策略文档（创建/编辑 → 版本；If-Match）
  → LLM 抽取 12 类规则 → 逐条确认/拒绝
  → 激活（需 ≥1 条已确认规则，且无其他 active）
  → POST 评估（期间）→ 202 job `strategy_eval`（inputs_hash 复用 200 / force 202）
  → 四态结果 + 证据清单 → 三模式对比
  → 人物画像重建（仅消费当前 active 策略 succeeded run）→ 可选 LLM 短评 → 分享
```

---

## 6. 业务口径速查（改代码前先对表）

| 术语/状态 | 含义 | 注意 |
|---|---|---|
| `_units` | 标度整数列（金额 2 / 价格 6 / 数量 4 / 比率 8 位小数） | 禁止 float，边界转字符串 |
| `ok / stale / blocked / missing / insufficient` | 数据/指标状态 | `blocked` **不返回 value**；`missing[]` 是 200 响应字段；`insufficient` 时 `conclusion=null` |
| `definition_version` | 口径版本 `MAJOR.MINOR` | 变更必须 bump，旧行保留标 stale；与 API 版本正交 |
| `inputs_hash` | 评估/指标输入指纹 | 相同则复用（200），`force` 才重算（202） |
| `flags_hash` / `stale_months` | 用户偏好对账单旗标的影响 | 改偏好不自动重算，需 API-097 重建 |
| `E_map` | 已映射权益市值（行业权重分母） | `Σweight≈1`、`Σactive≈0`；概念不可加总 |
| `coverage` | 板块覆盖率 | `<90%` → `insufficient` 且 HHI=null |
| `missing[]` 码 | 降级原因（如 `SECTOR_DATA_MISSING`、`SECTOR_BENCHMARK_WEIGHTS_MISSING`、`SECTOR_BAR_FALLBACK`） | 不是 `ErrorCode` |
| `caveat` | 概念暴露 `Σexposure>1` 的警示 | 概念响应必带 |
| `classification_lookahead` | 归因的板块分类前瞻例外 | 仅归因 + 开关 + 请求参数 + 人工批准；看板/Brinson 不得用 |
| `residual` 七桶 | 归因残差 | 降级只看「未归因标的损益」超容差 0.2% |
| `new_stock` / `ipo_pnl` | 打新口径 | 按本期窗口判定；打新损益进账户级 |
| `back_solved` / `NAV_UNRELIABLE` | 期初资产反推 / 净值不可靠区间 | 不可靠区间无资产值 |
| `revision_of` | 超卖修订注入行标记 | 不混入真实成交，可撤回 |
| `quarantine` | 导入隔离区 | 未知摘要/异常行；不阻断提交但需展示 |
| `source_span/source_quote/confidence` | 规则抽取溯源 | 保留，不可丢 |
| `persona_engine@1.2.0` | 画像引擎版本 | 期间 half/year/custom 门槛不同 |
| `JOB_ALREADY_RUNNING` / `JOB_TIMEOUT` / `QUOTA_EXCEEDED` | 任务错误码 | 同 scope 同参复用、异参 409 |
| `SHARE_EXPIRED`（410） | 分享已撤销/过期 | 一资源一活跃链接 |
| `ADMIN_CANNOT_READ_TRADES`（403） | 管理员身份越权 | 跨账号资源越权仍用 404 `NOT_FOUND` |

**时间口径**：DB 存 UTC；业务日按东八区（`SHANGHAI`）；资产表周末不写行；行情 sync 在东八区 16:30 前自动截到昨天（留收盘数据发布窗口）；`GET /audit` 时间统一 UTC。

**数据源模式**：
- `MARKET_MODE=replay`（默认）读 `fixtures/market/`；`live` 读 `market.daily_bar` 缓存（只经 `make sync-market` 更新）。
- `SECTOR_MODE=replay`（默认）读 `fixtures/market/sectors.json`；`live` 读 `market.sector*`（CLI 同步，需 THS cookie）。
- `LLM_PROVIDER=none`（默认）走模板降级；`EMAIL_PROVIDER` 控制邮件（阿里云 DM）；`CHAT_CHECKPOINTER_ENABLED`、`SECTOR_LOOKAHEAD_ENABLED` 为特性开关。
- `WORKER_LANE=assets|general|all`。

---

## 7. 仓库地图：想改什么去哪里

| 我想… | 去这里 |
|---|---|
| 加一个端点 | `docs/architecture/v2/API-Catalog.md` → `backend/services/api/src/stock_api/routers/*.py` → `openapi_meta.py` → `backend/tests/api/test_api_NNN_*.py` → 隔离矩阵 → `scripts/ci/gate_endpoint_coverage.py` → `make api-snapshot && make api-check && make sdk` |
| 改一个错误码 | `stock_contracts/errors.py` → API-Catalog §3 → `make api-check` |
| 加一个指标 | `stock_core/metrics/*`（纯计算）→ `stock_review/metrics/defs/*`（注册 `MetricDef`）→ golden（手算/oracle）→ 契约/验收 |
| 加一个券商解析器/映射 | `stock_ledger/parsers/*`、`ledger/import_mapping` 相关、`fixtures/market/*`、`docs/user-guide/2026-11-18-bill-import-guide.md` |
| 改资产/净值/回合口径 | `stock_core/{fifo,nav,attribution}` → `stock_review/application/{rebuild*,assets,nav,rounds}.py` → 跑 `make test-metrics` / `make test-p2` |
| 改板块/基准口径 | 根 `AGENTS.md` 板块铁律 → `stock_core/sector/*` → `stock_platform/{sector_live,sector_source,benchmark_catalog}.py` → 设计 `2026-10-31-sector-data.md` / `2026-12-20-benchmark-*` |
| 改任务/worker | `stock_platform/jobs.py`、`backend/services/worker/src/stock_worker/{runner,handlers}.py`、设计 `2026-12-30-assets-quote-prefetch-and-worker-lanes.md` |
| 改助手 | `stock_delivery/chat/*`、`stock_contracts/chat/catalog.py`、`stock_api/routers/chat.py`、`docs/guide/star-assistant/01-developer-architecture.md` |
| 改前端页面 | `frontend/apps/web/src/pages/*`、`router.tsx`、`layout/navigation.ts`、`apps/web/AGENTS.md` |
| 改 API 类型/传输 | `frontend/packages/api-client/src/{http.ts,contract.ts}`（generated 勿手改） |
| 加数据库迁移 | `backend/migrations/versions/00NN_slug.py`（递增、不可改已发布迁移、新租户表补 RLS + GRANT、同步 `SCHEMA_VERSION`、`make migrate-check`） |
| 看门禁脚本 | `scripts/ci/`、`Makefile`、`.github/workflows/` |
| 看历史决策 | `docs/architecture/v2/ADR.md`、`docs/architecture/v2/ADR` v1、各设计文档 |
| 看进度/交付记录 | `CHANGELOG.md`（最新在顶部）、`docs/DEV-PLAN-v2.md`、`docs/reviews/*` |

---

## 8. 本地启动与常用命令

### 8.1 环境要求

- Python ≥ 3.12 + [uv](https://docs.astral.sh/uv/)；Node.js ≥ 20 + pnpm；PostgreSQL 16+（推荐 Docker，端口 5433）。

### 8.2 首次启动（按顺序）

```bash
make env                      # 生成 .env
make db-up && make migrate    # Docker 开发库（5433）+ 迁移到 head
uv sync                       # 后端依赖（含 workspace 全部包）
cd frontend && pnpm install && cd ..
make seed-demo                # 固定体验账号 + 行情回放 + 账单（replay 模式可断网）
make dev                      # api(热重载) + worker + web；启动前校验库版本
```

启动后：Web `http://127.0.0.1:5173`，API `http://127.0.0.1:8000/api/v1`，健康检查 `/healthz` `/readyz` `/version` `/metrics`。

固定本地账号（**仅本地**，禁止用于生产）：`1234@dev.com` / `1234`；隔离对照 `a@demo.example.com`、`b@demo.example.com`；管理员 `admin@demo.example.com`（口令均为 `1234`）。

首次看板数据：`seed-demo` 只建回合，需在 `/metrics` 点「按月构建复盘数据」（API-083）或调 API-083，等 job 成功后看 `/dashboard`。

live 模式额外步骤（replay 可跳过）：`make sync-market` → `make sync-sectors` → `make sync-instruments` → `uv run python -m stock_api.cli sync-benchmark` →（可选）`make index-docs`（需 `SILICONFLOW_API_KEY`）。

### 8.3 常用命令

```bash
make help                 # 全部目标
make lint / typecheck     # ruff + tsc / mypy strict + import-linter + tsc
make test-p2              # 二期主套餐（core/review/integration/API/隔离/契约）
make test-metrics         # 指标 golden/oracle/契约 + 金标结构门禁
make test-isolation       # 越权负向矩阵
make test-chat            # 助手单测 + API 验收
make gate-endpoint / gate-tenant / gate-rls / gate-golden-structure
make api-snapshot && make api-check && make sdk
make migrate-check        # 模型与迁移漂移检查
cd frontend && pnpm -r lint && pnpm -r typecheck && pnpm -r test && pnpm -r build && pnpm budget
make e2e                  # Playwright 关键路径（需 5433 库；自动 seed-full + 起服务，详见 §8.5）
make verify-p3            # 三期验收集成：e2e + 变异 + 性能门禁（未实现项显式 SKIP）
```

### 8.4 测试清库守卫（最容易卡住新人的坑）

- 自动化测试的 TRUNCATE **只允许**打到 Docker 开发库 `127.0.0.1:5433`；`.env` 指向本机 5432 时 `make test-*` 直接拒绝（exit 2）。
- 本机开发跑测试：`make db-up`（起 5433）后 `STOCK_DB_PORT=5433 make test-p2`（不要改 `.env` 的 5432 开发配置）。
- 本机 5432 清库只走人工 `make db-reset`（5433 销毁卷重建 / 5432 TRUNCATE + 迁移）。
- 硬约束：**不 mock 数据库**（RLS 必须真连库）。

### 8.5 前端 E2E（Playwright）：执行方式与 CI 现状

> 先纠正一个容易误读的点：**Playwright 已作为前端 E2E 框架引入**（`frontend/e2e/`，独立 workspace 包 `@sa/e2e`，`@playwright/test ^1.56.0`，Chromium 项目）；它只是**没有进入 `pnpm -r test` 和 CI**，靠 `make e2e` / `make verify-p3` 手动或发布前执行。另：后端 API-172 分享截图使用 Python 版 Playwright（`playwright>=1.49`，API 镜像已装 Chromium，本地需 `uv run playwright install chromium`），两者用途不同，不要混淆。

**目录与用例**

- 位置：`frontend/e2e/`（`package.json` 名 `@sa/e2e`、`playwright.config.ts`、`tests/*.spec.ts`、`helpers.ts`）；`frontend/pnpm-workspace.yaml` 已包含该包。
- 规模：21 个 spec，覆盖认证（auth）、导入（import）、回合（rounds）、资产看板（assets-dashboard）、指标（metrics）、基准三线（benchmark-three-line）、报告（reports）、分享（share）、聊天与历史（chat / chat-page / chat-history-fix3 / chat-split）、策略（strategies 系列）、导航（navigation）、审计（audit）、帮助页（page-guide）。
- 公共 helper（`tests/helpers.ts`）：默认账号 `E2E_USER_EMAIL` / `E2E_USER_PASSWORD`（缺省 `1234@dev.com` / `1234`）、UI 注册/登录、弹窗确认、唯一邮箱生成；账单样本 `fixtures/market/bill_huatai.xlsx` 与 `bill_e2e_12m.xlsx`。
- 配置要点（`playwright.config.ts`）：`baseURL` 默认 `http://127.0.0.1:5173`，可用 `E2E_BASE_URL` 覆盖；`workers: 1` + `fullyParallel: false`（串行，避免注册/导入互相干扰）；`timeout 60s`、`expect 15s`；`retries` CI 下 1 次、本地 0 次；失败保留 `trace` / `screenshot` / `video`（用 `E2E_BROWSER_CHANNEL=chrome` 且无 ffmpeg 时关闭录像）；`locale: zh-CN`；HTML 报告输出到 `frontend/e2e/playwright-report/`（`open: never`），失败现场在 `frontend/e2e/test-results/`。
- 编写约束（`docs/architecture/v2/Testing.md`）：E2E 禁止 `waitForTimeout`，一律 `expect(...).toPass({ timeout })`；断言面向可访问角色/文案（`getByRole` / `getByLabel`），不绑实现细节。

**四种执行方式**

```bash
# 1) 一键全自动（推荐日常）：无 E2E_BASE_URL 时
#    检查/安装依赖 → 校验 5433 库可达 → alembic upgrade head → seed-full
#    → 按需启动 api(8000)/worker/web(5173) → 等 /readyz 与 web 就绪 → 跑全部用例 → 退出清理本次启动的进程
make db-up && make migrate     # 首次/库未起时
make e2e                       # 已有 api+web 在跑则复用，不重置数据
E2E_SEED=1 make e2e            # 复用服务的同时强制重置并写入 seed-full

# 2) 复用外部环境（只跑用例，不启动服务、不 seed、不改数据）
E2E_BASE_URL=https://staging.example.com make e2e   # 不要指向生产

# 3) 只操作前端包（可带 Playwright 参数）
cd frontend
pnpm e2e                                            # 等价 pnpm --filter @sa/e2e exec playwright test
pnpm e2e:list                                       # 只列用例
pnpm e2e:install                                    # 首次安装 Chromium
pnpm --filter @sa/e2e exec playwright test tests/auth.spec.ts   # 单文件
pnpm --filter @sa/e2e exec playwright test -g "登录" --headed     # 按标题过滤 / 有头调试
pnpm --filter @sa/e2e typecheck

# 4) 发布前集成门禁
make verify-p3   # 依次：make e2e → make mutation（core 击杀率 ≥80%）→ 性能门禁；
                 # 三期未实现剧本（日志/趋势/告警/降级/429/load-test）显式 SKIP，不伪造通过
```

**`make e2e` 内部做了什么（`scripts/ci/run_e2e.sh`）**

1. 浏览器兜底：优先用 `~/.cache/ms-playwright/chromium-*`；没有则若本机有 `google-chrome`/`chromium` 自动设 `E2E_BROWSER_CHANNEL=chrome`，否则尝试 `playwright install chromium`。
2. 数据库检查：默认要求 `127.0.0.1:5433` 可达，不可达直接 `exit 2` 并提示 `make db-up && make migrate`；`STOCK_DB_HOST` / `STOCK_DB_PORT` 可覆盖。
3. 种子数据：`seed-full` 会**清空本地业务数据**（保留表结构、`platform.schema_version`、`market.instrument` 别名），再写确定性夹具：12 个月 E2E 账单（121 行 = 60 买 + 60 卖 + 1 笔留仓）、5 只证券/基准行情与板块、4 个账号（`1234@dev.com` / A / B / admin，口令 `1234`）、每账号 60 个已平仓回合 + 1 个持仓、按月重建 rounds→assets→nav→metrics 与 trade_flag、种子月报（succeeded + failed）与聊天回放 trace。**仅限本地库**，不要在共享/生产环境执行。
4. 服务生命周期：api 已就绪（`/readyz`）则复用；否则自启 uvicorn，并**仅在自启 api 时**拉起 worker；web 已就绪则复用，否则自启 Vite；等待各 120s，失败打印对应日志尾部；退出时 `trap` 清理本次启动的进程。
5. 执行与留证：`pnpm --filter @sa/e2e exec playwright test`，失败时打印 `test-results`、`playwright-report` 与临时日志目录位置。

**环境变量速查**

| 变量 | 作用 |
|---|---|
| `E2E_BASE_URL` | 已有 web 地址（设置后只跑用例，不启动服务、不 seed） |
| `E2E_SEED=1` | 复用已运行服务时仍执行 `seed-full` 重置数据 |
| `E2E_BROWSER_CHANNEL=chrome` | 复用本机 Chrome/Chromium，代替 Playwright 自带浏览器 |
| `E2E_USER_EMAIL` / `E2E_USER_PASSWORD` | 覆盖默认 seed 账号（`1234@dev.com` / `1234`） |
| `E2E_API_URL` / `E2E_API_PORT` / `E2E_WEB_PORT` | 自启服务的地址/端口（默认 `127.0.0.1:8000` / `5173`） |

**CI 接入现状（交接时点）**

| 入口 | 是否跑 E2E | 实际内容 |
|---|---|---|
| `.github/workflows/frontend.yml` | **否** | PR 改动 `frontend/**`、`contracts/openapi.json` 或 workflow 时触发；只跑 `pnpm install --frozen-lockfile` → `pnpm -r lint` → `pnpm -r typecheck` → `pnpm -r test` → `pnpm -r build` → `pnpm budget`。`pnpm -r test` 只执行各包名为 `test` 的脚本（web = `vitest run`；`@sa/e2e` 只有 `e2e` 脚本，没有 `test`），且 workflow 没有 PostgreSQL service、seed-full、api/worker/web 启动步骤 |
| `.github/workflows/p2-metrics.yml` | **否** | 后端门禁：pr-fast（无 DB：core 单测、golden/oracle、契约、端点覆盖、金标结构）、pr-full（Postgres pgvector 5433 + migrate + `make test-p2`）、nightly（mutation-full、test-perf、gate-golden-structure） |
| `make verify-p2`（`scripts/ci/verify_p2.sh`） | **否** | 二期门禁聚合（test-p2 / test-metrics / gate-golden 等），不含 e2e |
| `make verify-p3`（`scripts/ci/verify_p3.sh`） | **是（手动）** | `make e2e` + `make mutation` + `make test-perf`，其余三期未实现项显式 SKIP |
| `make e2e` / `pnpm e2e` | 是（手动） | 本地或发布前由人执行，失败需人工看 trace/report |

**结论与风险**

- E2E 处于「**已落地、未门禁**」状态：PR 不会拦截前端回归；CI 里能拦住的只有 lint/typecheck/vitest/build/budget。
- 接入 CI 的前置条件：workflow 需要 PostgreSQL（pgvector 镜像，端口 5433，按 `p2-metrics.yml` 方式 bootstrap + migrate）、`seed-full`、启动 api/worker/web（或直接用 `bash scripts/ci/run_e2e.sh`，但需先 `make db-up` 等价物），以及浏览器安装与 trace/report artifact 上传。
- 建议接入节奏（对齐 `docs/architecture/v2/Testing.md` 规划）：PR 只跑 2 条冒烟（认证 + 导入/看板），nightly 跑全量 21 个 spec；串行 `workers: 1` 下全量耗时需实测，超时先调分片而不是删用例。
- 若在 CI 或容器中跑：注意 `E2E_BROWSER_CHANNEL=chrome` 仅在宿主有 Chrome 时有意义；Linux CI 建议 `pnpm e2e:install` 安装 Chromium 并缓存 `~/.cache/ms-playwright`。

### 8.6 部署形态（线上）

宿主 Caddy（80/443，TLS）→ 127.0.0.1:8002 → web 容器 nginx（SPA 静态 + `/api` 反代 + 限流 120r/s + 安全头 + SSE 不缓冲；`/metrics`、`/docs`、`/redoc` 显式 404）→ api × N（uvicorn，无状态）→ 云主机 PostgreSQL 16:5432（**编排外**）。worker 同镜像 `worker` 入口，`WORKER_LANE` 分车道；`migrate` 一次性任务。详见 `docs/DEPLOYMENT.md`（单一事实源，含 `make deploy-*` 与回滚流程）。

---

## 9. 开发工作流与规范（必须遵守）

### 9.1 文档层级与第一入口

- 根 `AGENTS.md`（跨子系统强制约定，**第一入口**）→ `backend/AGENTS.md` / `frontend/AGENTS.md` → 各包 `AGENTS.md`（contracts/core/platform/ledger/delivery/api/worker/chat）→ `frontend/apps/web/AGENTS.md`。
- 设计文档在 `docs/architecture/`（按日期命名）；SOP 在 `docs/guide/2026-12-08-vibe-coding-delivery-sop.md`，项目级 Skill 在 `.agents/skills/`（12 阶段：需求评审 → 设计 → 评审 → 任务契约 → 编码 → 测试 → 验收 → review → 发布 → 复盘 + 排障/文档治理）。
- 规则：规范/金标/功能验收/合并/生产变更**只能由人签字**；AI 不得为了让门禁变绿自行改 Skill 或阈值。

### 9.2 提交前门禁（按改动类型选）

```bash
make lint && make typecheck
make test-contracts            # 契约计数/示例/元数据
make test-isolation            # 越权矩阵（需 Docker 5433）
make test-p2                   # 主套餐
make test-metrics              # 指标 golden/oracle
make api-snapshot && make api-check && make sdk   # 改了端点/错误码/工具
make gate-endpoint && make gate-tenant && make gate-rls
```

- 已知：`make verify-p2` 已提供（DB 不可达时集成/API/隔离项显式 SKIP）；`make gate-golden` 已 47/47 人工签署（见 `backend/tests/golden/README.md`）；E2E（Playwright）不在上述默认门禁和 CI 里，发布前需手动 `make e2e` 或 `make verify-p3`（见 §8.5）。
- **禁止格式化未修改的文件**：`ruff format`/`prettier` 只限本次修改文件；`make lint` 因历史文件报红先向人确认。

### 9.3 常见改动清单

- **新增端点**：§4.4 的三处门禁数据 + 用例 + 文档 + 快照/SDK（缺一即红）。
- **新增迁移**：递增编号、不可改已发布迁移、新租户表补 RLS/GRANT、同步 `SCHEMA_VERSION`、`make migrate-check`。
- **新增指标**：core 纯计算 + `MetricDef` 注册 + golden（独立期望值）+ 契约/验收。
- **改口径**：必须 bump `definition_version`（或引擎版本），同步设计文档、golden、oracle 与 CHANGELOG。
- **改前端页面**：接入清单见根 `AGENTS.md`「前端导航与路由规则」第 5 条（`router.tsx` → `navigation.ts` → 侧栏 → 测试）。

### 9.4 HITL（人在环）升级条件

出现歧义且选错有实际损害、置信度 <0.75 且影响非平凡、操作不可逆（删数据/合并/对外通知）、依赖缺失或阻塞、请求要求绕过规则边界时——**停止并升级给人**，不得自行解除阻塞。

---

## 10. 技术债与风险清单（按优先级）

> 说明：以下为交接时点的**已知事实**，不是猜测。标注「需核对」的条目请在动手前以代码/最新文档复核。

### P0 — 接手后 1 个月内应处理

| # | 问题 | 现状/证据 | 影响 | 建议 |
|---|---|---|---|---|
| 1 | **生产 pgvector 审批（H-3）** | 帮助文档检索依赖 `vector` 扩展；dev 镜像已内置，生产库安装属 DBA 批准项 | 未获批不得部署 prod；`docs_search` 在缺扩展/无 key 时降级 | 先确认线上库是否已装；未装则与 DBA 走审批，或在 prod 关闭该工具并接受降级 |
| 2 | **Checkpoint 数据最小化（P0）** | `ChatState.llm_logs/tool_logs` 把完整 messages、tool args/result 随每步快照写入 LangGraph 断点表；该表无 `user_id`、无 RLS；每 super-step 全量快照，写放大 | DB/DBA/备份可读全部用户提问、持仓金额与工具结果，与「密钥不入库、留痕最小化」冲突；存储随轮次线性膨胀 | 落盘前裁剪为 hash/摘要/字段名/行数（完整内容仍归 `chat_llm_call`）；加单轮 state 体积上限；加体积/耗时指标（见 star-assistant 指南 §8.1） |
| 3 | **文档漂移（多处）** | ① `backend/AGENTS.md` 写「迁移到 0041」实际 0042；写 `EXPECTED_ALL_ENDPOINTS=161` 实际 166 ② `docs/DATABASE.md` 迁移清单只到部分迁移、RLS 表清单未覆盖 0024 之后新表 ③ `ADR.md` 标题写 0013~0026 但含 0027；ADR-0026 仍写申万三级+东财概念，现行是 THS ④ `DEV-PLAN §3.2 Period2-11` 写 API-056 未实现，实际 2026-12-20 已交付 ⑤ `DEPLOYMENT.md` 状态是 2026-11-22 快照（含「Docker Hub 不可达」阻塞记录） | 新人/自动化会被误导；门禁常量与文档不一致时排查成本高 | 交接第一周做一次「文档真相校准」小 PR（只改事实不改结论）；给长期文档加 owner/freshness |
| 4 | **发版门禁的自动化覆盖不完整** | `make verify-p2`（test-p2 + test-metrics + gate-golden 47/47 + 结构门禁）与 `make verify-p3` 已提供；但 `verify-p3` 中三期未实现剧本显式 SKIP，Playwright E2E 未接入 CI（§8.5），`verify-p2` 在 DB 不可达时把集成/API/隔离项标 SKIP | SKIP 不透明；PR 不拦前端 E2E 回归；发版依赖人记得手动跑 | 把 `make e2e` 接入 CI（PR 冒烟 + nightly 全量，见 §8.5）；`verify-*` 输出机器可读摘要与补验期限；新增 golden/HITL 场景继续走人工签署 |
| 5 | **助手 in-flight/取消是单进程内存** | `ChatInflightRegistry` 为进程内态，部署为单进程 uvicorn | 多副本部署时 `CHAT_MAX_INFLIGHT` 退化、`stop` 只在命中副本生效 | 短期：api 副本与 chat 路由保持单副本或 sticky；长期：外移到 PG 行锁/Redis（需过设计） |
| 6 | **300s 统一超时可能截断重任务** | 所有 job kind 统一 300s；设计 §9 风险 1 明示 `rebuild_period`/`strategy_eval`/大用户全量 `build_assets` 可能超时 | 超时终态 `failed` + `JOB_TIMEOUT` 且不重试，用户需重跑 | 上线后观测 `JOB_TIMEOUT` 频率；必要时按 kind 设预算（需设计评审） |

### P1 — 1~3 个月内处理

| # | 问题 | 现状/证据 | 建议 |
|---|---|---|---|
| 7 | 二期暂停项未收尾 | 导出 API-059/060、隐私 API-057、行为规则 API-058、导出前端页（`/exports` 占位）、越权全量（2-14）、前端零口径完整规则（2-15） | 按 DEV-PLAN 原任务逐项恢复；`/exports` 保持占位不伪造数据，直到实现 |
| 8 | 前端零口径门禁不完整 | 已有 `parseFloat/parseInt/Number/toFixed` 规则 + 全 src 扫描；缺禁算术/禁结论拼接/禁裸 fetch/禁裸术语与 AST 断言 | 补 ESLint/AST 断言；先补测试再收紧规则，避免大面积误伤 |
| 9 | 交付阶段「已落地待运行验收」 | 镜像/编排/Caddy+nginx/配置守卫已落地；待镜像构建、起栈验收、备份/PITR 演练、CI/CD、文档 | 按 `DEPLOYMENT.md §2` 逐项验收签字；先做一次本地 compose 起栈 + `deploy-smoke`；再做云上 PITR 演练 |
| 10 | 可观测性不足 | 有结构化日志与 `/metrics`（Prometheus），但队列积压/租约回收/降级/越权拒绝/LLM token 成本/checkpoint 维度缺告警阈值 | 补指标与告警表；checkpoint 的 `gc()` 目前只在 API 启动期 best-effort 执行，应改为 worker 定时任务并加表大小/最老断点龄期监控 |
| 11 | 单机单故障域 | ADR-0013 后果：主机级故障中断、PG 单点；RPO/RTO 依赖 PITR 演练 | 完成 WAL 归档 + PITR 演练（`make restore-drill`，需核对是否已提供）；评估 api 多副本与 PG 连接池预算（`max_connections`） |
| 12 | 外部数据源单点/脆弱 | 行情依赖 akshare/东财/新浪、板块依赖 THS 详情页（需 cookie、有反爬/WAF）、基准依赖 csindex；单源无灾备 | 关注同步失败率与 `sector_data_state=stale`；cookie 失效 fail-closed 是正确行为，不要改成静默继续；补第二数据源前先过设计 |
| 13 | 报告未同源接入五因子归因 | CHANGELOG 2026-12-13 明示：月报未接入五因子归因（设计 §8.2 的 09b 同源接入仍未做） | 与归因/报告 owner 确认口径后再做，避免报告与 `/attribution` 两套数 |
| 14 | 三期大部分未开始 | 交易日志、趋势、提醒/行为规则、Brinson/Carino、管理端、限流实装、性能压测、可观测性等（约 23 人日）；Playwright E2E 已落地但未接入 CI（执行方式与现状见 §8.5） | 按 §11 规划分批立项；先把 `make e2e` 接入 CI 冒烟（需 Postgres + seed-full + 起服务 + 浏览器缓存） |
| 15 | 仓库卫生 | 根目录/包目录存在 `code_report.html`（2.3MB×3）、`.coverage`、`mutants/`、`var/`、`tmp-shots/`、`.screenshots/`、`.buildx/` 等生成物；`.DS_Store` | 清理并补 `.gitignore`；CI 增加「无生成物入库」检查（需核对是否已被 git 跟踪） |
| 16 | 测试治理历史项 | 等价变异治理评审未做（mutmut）；部分历史验收 SKIP（手工验收/真实账单兼容）；过期测试 review 需常态化 | 按 SOP §9.5/§9.6 做一次过期测试与存活变异清理；真实脱敏账单 fixture 需持续补充 |
| 17 | 单测/验收体量大 | `backend/tests` 含数百文件、60+ API 测试；`test-p2` 耗时长 | 用 `-k`/按目录跑；保留分层与清库守卫，不要为了快而 mock 数据库 |

### P2 — 长期/演进

| # | 问题 | 建议 |
|---|---|---|
| 18 | 模型目录/`.env` 改动需重启 API | 做配置热加载（key 不落库、不打日志） |
| 19 | 压缩摘要写回无并发合并保护（`summary_version` 已有） | 当前靠 in-flight=1 规避；放开并发时加乐观锁 |
| 20 | `ChatState.conversation` 未使用、`pending_prompt` 恒 None；`runtime._tools_for()` 仅测试兜底 | 清理死通道或在 `state.py` 标注废弃；测试迁移后评估删 legacy `_tools_for()` |
| 21 | 能力发现未做项：点击埋点、输入联想/追问/tooltip、「问得最多的问题」聚类 | 按产品价值排期 |
| 22 | 对话历史无跨会话记忆/向量检索（有意取舍） | 保持「数字来自工具证据」前提；要做需先过设计 |
| 23 | 行业/概念之外的多期 Brinson/Carino | 三期任务，注意期初权重 BoP（R1）口径 |
| 24 | 许可为 PolyForm Noncommercial | 任何商用/对外收费需先取得作者书面商业许可；不要擅自改 LICENSE |

---

## 11. 后期规划建议（给接任者的路线图）

> 原则：**先让系统「可信、可发布、可观测」，再补功能**。项目已经很大，最贵的成本是口径漂移与文档失真，不是缺功能。

### 阶段 0（第 1 个月）：站稳

1. 把本地跑通、`make test-p2`/`test-metrics`/`test-isolation` 跑绿并记录耗时；
2. 做「文档真相校准」PR（§10 #3），建立「改代码同批改文档」习惯；
3. 处理 P0：pgvector 生产审批、checkpoint 数据最小化（先裁剪落盘字段）、把 `make e2e` 接入 CI（§8.5）；
4. 完整走一遍 `DEPLOYMENT.md §2` 的待运行验收，至少完成本地 compose 起栈 + smoke + 一次备份/恢复演练；
5. 找一次线上只读巡检：`/readyz`、`/version`、`/metrics`、慢查询、`platform.job` 失败率、`sector_data_state`、`sector_sync_state`。

### 阶段 1（第 2~3 个月）：补齐二期尾巴 + 质量

1. 导出（API-059/060 + 前端页）、隐私 API-057、行为规则 API-058（按 DEV-PLAN 原任务）；
2. 前端零口径完整门禁（禁算术/禁拼接/禁裸 fetch/AST 断言）；
3. 维持 `gate-golden` 47/47 签署状态：新增/改动 golden 必须更新 MANIFEST 并重新人工签署；
4. 可观测性补强：队列积压/租约回收/降级/越权拒绝/LLM token 成本/checkpoint 指标与告警；
5. 性能：看板 50 并发 p95 ≤300ms、导入 5000 行 ≤30s、全量重算 ≤60s 的基线测量（`make test-perf`/压测脚本，需核对是否已有）。

### 阶段 2（第 4~6 个月）：三期核心闭环

1. 交易日志与闭环（Period3-01）、纵向趋势（3-02）、行为规则与提醒（3-03）；
2. Brinson-Fachler + Carino 多期（3-08），注意与五因子/板块口径共用 SCD2 与期初权重；
3. 限流实装（3-09）、管理端（3-06）、可观测性（3-11）；把已落地的 Playwright E2E（3-12，`frontend/e2e/`）接入 CI 冒烟；
4. 多副本适配：把 chat in-flight/取消外移（PG 或 Redis），解锁 api 水平扩；
5. 报告同源接入五因子归因（09b）。

### 阶段 3（6 个月以后）：演进与治理

1. 扩展性落地：新指标/新券商/新通知通道按 Extensibility 作业单走；
2. 数据源灾备与统一出站治理（行情/板块/基准）；
3. 成本与体验：LLM 路由/预算、帮助文档索引增量更新、能力发现补齐；
4. 文档治理制度化：owner、freshness、supersession、变更追踪表（SOP §9.1~§9.7）；
5. 视用户量评估扩容触发条件（ADR-0013：日活 >200 / 99.95% / 多地域）。

---

## 12. 上手路线图（循序渐进）

> 每天建议 3~4 小时阅读 + 2~3 小时动手。**每天结束能回答「自检」里的问题**再进下一天。配套问答测试见 [题目卷](2027-01-01-project-handover-quiz.md)。

### Day 1：把系统跑起来，建立体感

- **读**：`README.md`（重点「架构一览」「快速开始」「常用命令」「已知未完成」）、根 `AGENTS.md`（先读「最容易踩的 7 个坑」）、本文件 §1、§2、§8。
- **做**：`make env → make db-up && make migrate → uv sync → pnpm install → make seed-demo → make dev`；用 `1234@dev.com` 登录，点开 Dashboard、流水、回合、指标、导入页；按 README「首次看板数据」跑一次 API-083，等 job 成功后再看 Dashboard；用 `b@demo.example.com` 登录确认看不到 `1234` 的数据。
- **自检**：能说出主链路（导入→回合→资产→净值→指标→看板）；知道固定账号与 5433/5432 的区别；知道 `make dev` 前会校验库版本。
- **产出**：一份自己的「本地启动备忘」（记录踩到的环境问题）。

### Day 2：架构分层 + 契约链路 + 纯计算内核

- **读**：`docs/Architecture-v2.md` §6/§7/§8/§9/§10（代码结构、上下文职责、端口、数据架构、异步任务）；`backend/AGENTS.md` §0/§1；`stock_core/values.py`、`stock_contracts/clock.py`、`stock_contracts/errors.py`；`stock_api/routers/ops.py` 与一个简单 router + 它的 `test_api_NNN` 用例。
- **做**：跑 `make lint`、`make typecheck`、`make test-contracts`；打开 `contracts/openapi.json` 找一个 operation，对照 `openapi_meta.OPERATION_META` 与前端 `schema.d.ts`；跑 `uv run pytest backend/tests/unit/core -q`。
- **自检**：L1~L5 各是什么、允许依赖谁；新增一个端点要改哪三处门禁数据；为什么不能 float、为什么必须注入 Clock；`ApiError` 与 `HTTPException` 的区别。
- **产出**：画一张自己的「一次请求从 SPA 到 DB 再返回」的时序图。

### Day 3：多租户、认证与导入域

- **读**：`docs/DATABASE.md`（§2 角色模型、§2.1 RLS 覆盖、§5 常用 SQL、§7 故障排查）；`stock_platform/tenant.py`、`db.py`、`security.py`；`stock_ledger/parsers/huatai.py`、`application/imports.py`、`application/preview.py`；`docs/architecture/2026-11-13-import-mapping-refactor.md`（两阶段映射）与 `docs/user-guide/2026-11-18-bill-import-guide.md`。
- **做**：用 `stock_app` 直连演示 RLS（`SET LOCAL app.user_id` 前后行数）；跑 `make test-rls`、`make test-isolation`；用 `fixtures/market/` 的对账单走一遍 `/import` 向导（预览→确认→job→流水→撤销）；查 `platform.job` 看任务状态。
- **自检**：RLS 未设 `app.user_id` 读到什么；为什么应用不能用 owner/超级用户；worker 为什么需要 `queue_db`；跨账号为什么返回 404 而不是 403；导入去重键是什么。
- **产出**：列出「导入一张账单会写哪些表」。

### Day 4：计算链（回合 → 资产 → 净值 → 指标）

- **读**：`stock_core/fifo/engine.py` + `tests/oracle/naive_fifo.py`；`stock_review/application/rebuild_period.py`、`rebuild.py`、`assets.py`、`nav.py`；`stock_review/metrics/engine.py`、`registry.py`、`gate.py`；`docs/architecture/2026-10-25-asset-daily-table.md`（重点增量构建）、`2026-10-26-metrics-three-domain.md`、`2026-10-26-metrics-engine-endpoints.md`。
- **做**：跑 `make test-metrics`；挑一个指标（如 `perf_win_rate`）从 `MetricDef` 追到 `metric_result` 落库与 `/metrics/{id}` 响应；看 `metric_result` 的唯一键与 `definition_version`；看 `asset_daily` 的 CHECK 约束。
- **自检**：FIFO 配对如何保证稳定、股息怎么归属；`build_assets` 为什么是唯一写入者；增量构建的安全窗是多少天；`blocked` 为什么不返回 value；`definition_version` bump 后旧数据怎么处理。
- **产出**：一张「rounds → assets → nav → metrics」的数据依赖图。

### Day 5：归因、板块、基准三线与 Dashboard

- **读**：`docs/architecture/2026-11-02-five-factor-attribution.md`（§4.3 lookahead 例外）；`docs/architecture/2026-10-31-sector-data.md`（重点口径）；`docs/architecture/2026-12-20-benchmark-instrument-and-base100-chart-v1.3.md`；根 `AGENTS.md` 板块铁律；`stock_core/sector/*`、`stock_core/attribution/*`。
- **做**：跑 `uv run pytest backend/tests/api/test_api_036_attribution.py backend/tests/api/test_api_087_sectors_overview.py backend/tests/api/test_api_088_sectors_catalog.py backend/tests/api/test_api_085_assets_chart.py -q`；在 UI 上看 `/attribution`、`/sectors`、`/dashboard` 的降级态（缺板块数据时 `missing[]`、`active_*` 为 null）；跑 `make sync-sectors ARGS='--dry-run'`。
- **自检**：行业和概念为什么不能混算；`E_map` 分母为什么不是总资产；基准缺失时为什么不能等权/回退 `hs300_tr`；`SECTOR_LOOKAHEAD_ENABLED` 只允许谁用。
- **产出**：把「归因恒等式 + 残差七桶 + 降级条件」用自己的话写成一页。

### Day 6：异步任务、worker 与链式 job

- **读**：`stock_platform/jobs.py`；`backend/services/worker/src/stock_worker/runner.py`、`handlers.py`；`docs/architecture/2026-12-30-assets-quote-prefetch-and-worker-lanes.md`（必读）；`docs/architecture/v2/Reliability.md` §5（队列可靠性）。
- **做**：跑 `uv run pytest backend/tests/api/test_api_082_assets_build.py backend/tests/api/test_api_083_rebuild_period.py -q`；手工触发 API-082/083，用 `GET /jobs/{id}` 跟 `result_ref` 链；在 DB 里看 `platform.job`、`job_event`；理解 `WORKER_LANE` 与 `WORKER_JOB_TIMEOUT_SECONDS`。
- **自检**：202 + Location 的语义；单飞 scope 有哪些、异参为什么 409；`sync_asset_quotes` 失败/超时/取消分别怎么走；为什么 assets 车道与 general 车道要分开；300s 超时的后果。
- **产出**：画出 API-083 的三段链与事务边界。

### Day 7：星星助手、报告与分享

- **读**：`docs/guide/star-assistant/01-developer-architecture.md`（§1~§5、§7~§8）；`docs/architecture/2026-11-20-intelligent-assistant-design.md`（摘要）；`2026-12-13-llm-skill-md-reports.md`；`2026-12-22-help-center-doc-rag-design.md`；`stock_delivery/chat/{graph,runtime,validator,tools/registry}.py`。
- **做**：跑 `make test-chat`；`LLM_PROVIDER=none` 下在 `/chat` 问一个能答的问题（看模板降级与 trace）；看 `chat_turn/chat_tool_call/chat_llm_call/chat_turn_event` 四张表；读 `config/llm_providers.json`。
- **自检**：13 个启用工具里哪些被下线过；数字为什么必须来自工具证据；暂停/恢复/澄清的语义；报告链为什么是 `sync_asset_quotes → rebuild_period → report_generate`；报告生成前的数据质量闸门做什么。
- **产出**：一张「一次问答」的 SSE 事件与落库表对照。

### 第 2 周：策略/画像/分享/审计 + 前端 + 部署

- **读**：`docs/architecture/2026-12-18-cognitive-strategy-{data,p1}-design.md`、`2026-12-28-persona-backend-design.md`、`2026-12-28-persona-share-design.md`、`2026-12-18-report-share.md`、`2026-12-17-audit-log-read-design.md`；`frontend/AGENTS.md`、`frontend/apps/web/AGENTS.md`、`frontend/apps/web/src/router.tsx`、`layout/navigation.ts`、`packages/api-client/src/http.ts`；`docs/DEPLOYMENT.md`。
- **做**：跑 `cd frontend && pnpm -r test && pnpm -r build && pnpm budget`；跑一次 `make e2e`（需 5433 库；自动 seed-full + 起服务，见 §8.5），失败时看 `frontend/e2e/test-results` 与 `playwright-report`；在 UI 走一遍 `/strategies`（建文档→抽规则→确认→激活→评估）、`/persona`（重建→分享）、`/reports`（生成→分享→截图）；本地起 `docker compose -f infra/compose/docker-compose.local.yml` 预演（需核对镜像是否可拉取）。
- **自检**：策略单激活约束是什么；画像为什么只消费 active 策略；分享 token 怎么存、撤销为什么是 410；前端零口径现在禁了什么、还缺什么；nginx 里哪些路径是 404。
- **产出**：一份「前端页面 ↔ 路由 ↔ API-ID」对照表（可从 `router.tsx` + `API-Catalog` 生成）。

### 第 3~4 周：独立完成第一个小任务

建议从低风险、高价值开始：
1. 文档真相校准 PR（§10 #3）；
2. 补一个缺失的回归测试（选一个历史验收 SKIP 点）；
3. 补一个 `missing[]` 降级用例或一条 E2E 回归；
4. 之后再做小功能（如某端点的边界校验、某页面空态/移动端修复）。

完成后做一遍问答测试（题目卷 → 对答案卷），错题回到对应章节补读。

---

## 13. 联系人、环境与凭据

| 项 | 说明 |
|---|---|
| 线上地址 | <https://www.xingst.site>（只读巡检；写操作先确认） |
| 代码仓库 | 当前工作区（无公开远端信息需向作者确认） |
| 商业授权联系 | `LICENSE` 中登记邮箱（商用必须书面许可） |
| 本地固定账号 | `1234@dev.com` / `1234`；`a@`、`b@`、`admin@demo.example.com`（口令均 `1234`，**仅本地**） |
| 生产密钥 | 走 `infra/.env.prod` / 密钥管理注入，**不入库、不打日志**；本地 `.env` 不得提交真实 key |
| 外部依赖 key | `GLM_API_KEY`、`MIMO_API_KEY`、`SILICONFLOW_API_KEY`、`SECTOR_THS_COOKIE`、`EMAIL_*`（阿里云 DM）；缺配时系统按降级路径工作 |
| 需要向作者确认的问题 | 生产库 pgvector 是否已装、云主机登录与备份位置、Docker Hub 阻塞是否已解除、`gate-golden` 47 份签署记录与 reviewer 确认、线上实际部署版本与 `WORKER_LANE` 配置 |

---

## 14. 文档索引（按阅读顺序）

1. 本文件（交接总览）
2. [README.md](../../README.md) — 快速开始 / 命令 / 当前阶段
3. [AGENTS.md](../../AGENTS.md) — 跨子系统强制约定（第一入口）
4. [backend/AGENTS.md](../../backend/AGENTS.md) / [frontend/AGENTS.md](../../frontend/AGENTS.md) / [frontend/apps/web/AGENTS.md](../../frontend/apps/web/AGENTS.md)
5. [docs/Architecture-v2.md](../Architecture-v2.md) — 软件架构
6. [docs/architecture/v2/API-Catalog.md](../architecture/v2/API-Catalog.md) — 端点与验收判据
7. [docs/architecture/v2/ADR.md](../architecture/v2/ADR.md) — 架构决策记录
8. [docs/architecture/v2/Testing.md](../architecture/v2/Testing.md) / [Reliability.md](../architecture/v2/Reliability.md) / [Extensibility.md](../architecture/v2/Extensibility.md)
9. [docs/DATABASE.md](../DATABASE.md) / [docs/DEPLOYMENT.md](../DEPLOYMENT.md)
10. [docs/DEV-PLAN-v2.md](../DEV-PLAN-v2.md) / [docs/prd/PRD-v2.md](../prd/PRD-v2.md) / [CHANGELOG.md](../../CHANGELOG.md)
11. 设计文档（按需）：`docs/architecture/2026-*.md`（每个功能一份）
12. [docs/guide/star-assistant/01-developer-architecture.md](star-assistant/01-developer-architecture.md) / [02-agent-learning-guide.md](star-assistant/02-agent-learning-guide.md)
13. [docs/guide/2026-12-08-vibe-coding-delivery-sop.md](2026-12-08-vibe-coding-delivery-sop.md) — 交付 SOP 与改进建议
14. 用户指南：`docs/user-guide/*`（也是 RAG 索引来源）

---

## 15. 术语表

| 术语 | 含义 |
|---|---|
| 回合（round） | 一次买入到清仓的 FIFO 配对周期，含分批减仓、股息、送转/配股 |
| 资产表（asset_daily） | 逐日现金/市值/成本/浮盈快照，`build_assets` 唯一写入 |
| 净值（nav_daily） | 每日净值与收益，份额法 TWR + XIRR/MWR |
| 五因子归因 | 选股/板块/买点/卖点/费用 + 残差 = 区间损益 |
| 板块（sector） | 行业（THS 一级，互斥可加总）与概念（多归属不可加总） |
| `E_map` | 已映射权益市值，行业权重分母 |
| SCD2 | 缓慢变化维（成分带 `effective_from/effective_to` 时点区间） |
| PIT | Point-in-Time，按历史时点取当时可见的数据 |
| 金标 / oracle | 期望值来自手算表或独立朴素实现，禁止用被测代码生成 |
| 单飞 | 同一 scope 同参只允许一个活跃 job，异参 409 |
| 车道（lane） | worker 按 job kind 隔离的并发执行角色（assets / general） |
| 零口径 | 前端不做业务计算，只渲染后端结果 |
| 星助手 | 本项目的对话式复盘助手（LangGraph 编排 + 只读工具） |
| checkpoint | LangGraph 断点（暂停/恢复/澄清），`thread_id=turn_id` |
| 能力表 | 匿名分享用的 token 表（`persona_share` 等），无 RLS，按 token 哈希命中 |
| HITL | Human-in-the-loop，人在环升级协议 |
| `missing[]` | 200 响应中的降级原因列表（非 ErrorCode） |
| `blocked` | 数据不可用状态，不返回数值 |
