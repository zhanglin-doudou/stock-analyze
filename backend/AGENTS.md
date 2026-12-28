# AGENTS.md — backend 统一规范

**前置**：必读仓库根 `AGENTS.md`。本文件收敛**所有 backend 包共用的规范**；子系统细则仍以各自 AGENTS.md 为准（见下表），冲突时根 `AGENTS.md` 优先级最高。

## 0. 包、层次与专属细则

```
backend/packages/contracts   L1  DTO / StrEnum / 错误码 / 常量 / Clock 端口
backend/packages/core        L2  纯计算（标度整数、零 I/O、零 wall-clock）
backend/packages/platform    L3  DB / 配置 / JobQueue / 幂等 / TenantContext / 市场数据源
backend/packages/ledger      L4  账本模型 / 解析器 / application / 仓储
backend/packages/review      L4  回合 / 指标 / 策略 / 画像 / 上下文
backend/packages/delivery    L4  HTTP/SSE 交付与星星助手编排（可依赖 review，反向不可）
backend/services/api         L5  FastAPI 路由 / schema / deps / 中间件
backend/services/worker      L5  job handler / 心跳 / 租约 / 单飞
backend/migrations           迁移版本（Alembic）
backend/tests                分层测试
```

| 子系统 | 细则 |
|---|---|
| contracts | `backend/packages/contracts/AGENTS.md` |
| core | `backend/packages/core/AGENTS.md` |
| platform | `backend/packages/platform/AGENTS.md` |
| ledger | `backend/packages/ledger/AGENTS.md` |
| delivery | `backend/packages/delivery/AGENTS.md` |
| delivery.chat | `backend/packages/delivery/src/stock_delivery/chat/AGENTS.md` |
| api | `backend/services/api/AGENTS.md` |
| worker | `backend/services/worker/AGENTS.md` |

**依赖方向由 import-linter 强制**（`make typecheck` 即跑）：下层禁止反向 `import` 上层，禁止跨层取 DTO；需要共享的对象上提到 `stock_contracts`。

## 1. 新增接口必须同步的「三处门禁数据」

新增/删除/改路径的端点，**三处门禁数据必须同一次提交同步**；漏任何一处，`make test-p2` 会红：

| # | 门禁数据 | 位置 | 漏改的报错 |
|---|---|---|---|
| 1 | 端点总数与二期计数 | `scripts/ci/gate_endpoint_coverage.py`：`EXPECTED_ALL_ENDPOINTS`（当前 161）、`EXPECTED_PERIOD1`（30）、`EXPECTED_PERIOD2`（55）、`REQUIRED_PHASE2_TASKS` / `DEFERRED_PHASE2` | `❌ API-Catalog §1 应为 N 个端点，实际 M 个` / 二期计数不一致 |
| 2 | 契约元数据 | `backend/services/api/src/stock_api/openapi_meta.py` 的 `OPERATION_META[operation_id]`：`api_id` / `scope` / `idempotent` / `async` / `error_codes` | 契约测试 `KeyError: '<operationId>'`，且 `x-required-scope` 等 enrich 字段缺失 |
| 3 | 越权矩阵 | `backend/tests/isolation/test_isolation_matrix.py` 的四张矩阵：`RESOURCE_MATRIX` / `ADMIN_FORBIDDEN` / `LIST_ISOLATION_MATRIX` / `UNAUTHENTICATED_MATRIX`；确无资源 ID 时改在 `scripts/ci/gate_tenant_coverage.py` 的 `EXEMPT` 写明原因 | `❌ N 个受保护端点无隔离覆盖` / `❌ N 个受保护端点无 401 用例` |

同一提交还要联动：

- **契约计数**：`backend/tests/contract/test_openapi_contract.py` 的 operation 数、2xx JSON 示例数、3 个文本响应（SSE×2 + Prometheus）；新增 2xx JSON 响应必须带确定性示例。
- **文档**：`docs/architecture/v2/API-Catalog.md` §1 端点行、§3 错误码表、§6 验收矩阵；`docs/DEV-PLAN-v2.md` 附录 A.1（API-ID / 期次 / 任务）。
- **用例命名**：`backend/tests/api/test_api_NNN_*.py`（`API-038` 等延后项除外，每端点 ≥3 条：happy / 越权 / 关键错误码）。
- **快照与 SDK**：`make api-snapshot && make api-check && make sdk`（`contracts/openapi.json` 与前端 `schema.d.ts` 必须无漂移）。

推荐顺序（契约先行）：

```bash
# 1. Catalog / DEV-PLAN 登记
# 2. openapi_meta OPERATION_META
# 3. 路由（operation_id 必填）+ schema
# 4. backend/tests/api 用例 + isolation 矩阵 + contract 计数
# 5. gate_endpoint_coverage 常量
make api-snapshot && make api-check && make sdk
make gate-endpoint && make gate-tenant && make test-contracts
```

## 2. 编码与类型

- 所有 `.py` 首行 `from __future__ import annotations`。
- Python 3.12 / ruff `target-version = py312`、`line-length = 100`；import 分组按 ruff I001（标准库 → 第三方 → 本仓按层 contracts → core → platform → ledger）。
- mypy strict；`Scaled` 子类的实例属性必须在类体显式注解（如 `units: int`）。
- 跨层共享枚举一律 `StrEnum`；数据库枚举列用 `text` 存储 + 应用层校验，不建 `Enum` 列。
- API schema 用 `StrictModel`（`extra="forbid"`），`operation_id` 与 API-Catalog 对齐。

## 3. 数值与时间

- **禁止 float**：金额/价格/数量/比率内部一律标度整数，列名以 `_units` 结尾（`BigInteger`）；只在 API 边界转定点字符串（`str(Money(...))`）。
- 禁止用 float 构造 `Scaled`（`Price.from_decimal(1.5)` 会抛 `TypeError`）；用字符串 / `Decimal` / 标度整数。
- **禁止 wall-clock**：任何依赖时间的函数必须收 `Clock`（`clock.now()` / `clock.today()`），测试用 `FrozenClock`。

## 4. 数据访问与租户

- 仓储方法显式接收 `user_id`（即使 RLS 兜底），让隔离边界可审查、可单测。
- api 层统一 `async with state.db.session(user_id=uid, begin=True) as session:`；禁止在 router 里自建 engine。
- `market.*` 是公共缓存（无 RLS）；`SectorRepository` 等公共查询不收 `user_id` 属于**显式例外**，必须在 docstring 说明。
- 跨账号访问资源一律 404 + `NOT_FOUND`；admin 读业务明细 → 403 `ADMIN_CANNOT_READ_TRADES`（身份越权）。

## 5. 错误与契约

- 一律 `raise ApiError(ErrorCode.X, detail=...)`，禁止 `HTTPException` 或字符串错误码；响应体由 RFC 7807 中间件生成（`code/user_message/what_to_do/retryable/request_id/errors[]`）。
- 新增错误码必须同时改三处：`stock_contracts/errors.py` → API-Catalog §3 → `make api-check`。
- 已发布错误码不改名、不复用；废弃只加 `deprecated` 注释。
- `missing[]` 等降级码是**响应字段**，不是 `ErrorCode`。

## 6. 写操作与长任务

- 写操作三件套：`Idempotency-Key`（16~128 字符）、审计留痕（不含敏感明文，`stock_platform.audit.record`）、RFC 7807 错误体。
- 长任务：`202 Accepted` + `Location: /api/v1/jobs/{id}`，入 `JobQueue`；worker handler 必须有心跳/租约，单飞用 `scope_key`。
- 半截写入用 `session.begin_nested()` + `rollback()`，禁止让部分写入留在事务里。
- **画像重建与短评（2026-12-28）**：review 层 `run_persona_job` 只通过注入 port 调用 delivery 的 `PersonaCommentGenerator`（review 不反向 import delivery）；取消检查在调用 LLM 之前，取消后不落库；维度/样本/`llm_comment_*` 单次 upsert 写入同一 `persona_snapshot` 行。会话/审计只存 `use_llm`、`comment_status` 与元数据，禁止记录短评正文或用户提示词全文。
- **通用提示词模板**：`PromptTemplateRepository` 显式收 `user_id` 并按 `(user_id,purpose,template_key)` 隔离；CAS 更新走 `get_for_update` + `If-Match: content_hash`，冲突 412 `PROMPT_TEMPLATE_CONFLICT`；审计仅写 purpose/template_key/content_hash/length。

## 7. 迁移

- 迁移文件按 `00NN_slug.py` 递增（当前到 `0040_prompt_template_persona_comment.py`），**禁止修改已发布的迁移**。
- 迁移与 ORM 模型必须同步，`make migrate-check` 检查漂移。
- 新表默认启用 RLS；公共缓存表（`market.*` / `platform.kb_*`）需在迁移与设计文档里写明「无 `user_id`、无 RLS」的理由。

## 8. 测试布局与清库守卫

```
backend/tests/unit          纯单元（core 必须 100% 覆盖）
backend/tests/contract      OpenAPI 契约（operation 数 / 示例 / 元数据）
backend/tests/api           按 API-ID 的端点用例（test_api_NNN_*）
backend/tests/integration   跨层集成（真实 DB）
backend/tests/isolation     越权负向矩阵（跨租户 / 401 / admin 403）
backend/tests/golden|oracle 金标与独立 oracle
backend/tests/perf          性能基线
backend/tests/architecture  架构约束（import-linter 之外的静态检查）
```

自动化测试的 TRUNCATE 只允许打到 Docker 开发库（`127.0.0.1:5433`）；`.env` 指向本机 5432 时 `make test-*` 直接拒绝。清本机库只走人工 `make db-reset`。

## 9. 门禁命令（提交前）

```bash
make lint              # ruff + 前端 tsc
make typecheck         # mypy strict + import-linter
make test-contracts    # 契约：operation/示例/元数据计数
make test-api          # 端点用例
make test-isolation    # 越权矩阵（需 Docker 5433）
make test-p2           # 二期主套餐
make migrate-check     # 迁移与模型无漂移
make gate-endpoint     # 端点总数 + 二期 ≥3 用例
make gate-tenant       # 受保护端点越权/401 覆盖
make gate-rls          # 租户表 RLS 覆盖
make api-snapshot && make api-check && make sdk
```
