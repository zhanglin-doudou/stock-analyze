# AGENTS.md — stock_platform（运行时基础设施）

**前置**：必读根目录 `AGENTS.md`。本文件只补 platform 层的特有约定。

## 定位

stock_platform 是运行时基础设施：DB 连接、配置、租户会话（RLS 第 2 层）、PG 任务队列、幂等键、限速、审计留痕、ID 生成、游标编解码。依赖只有 `stock_contracts` 和 `stock_core`。**不放业务逻辑**（业务逻辑放 ledger 或更高层）。

## 规则速查

### 1. 租户会话：`Database.session()` 自动 SET LOCAL

```python
# API 层业务入口唯一会话打开方式
async with state.db.session(user_id=uid, begin=True) as session:
    # RLS 已自动开启：SET LOCAL app.user_id = '...'
    # stock_app 角色执行任何 SQL 都会被 RLS 谓词过滤
    await TradeRepository(session).list_for_user(user_id=uid)
    ...
# 事务结束 → SET LOCAL 自动失效；连接归还池时已清空 app.user_id（无残留串号）
```

**禁止**在 platform 包的 `db.py` 里手写 `set_config('app.user_id', ...)`——Database 类已封装好。

### 2. 三角色模型：stock_owner 迁移 / stock_app 运行 / stock_backup 只读

```python
# Settings.owner_dsn() / Settings.app_dsn() 由 STOCK_DB_OWNER_DSN / STOCK_DB_APP_DSN 环境变量覆盖
# 不传则从 STOCK_DB_HOST/PORT/NAME 拼默认
```
| 角色 | 用途 | 权限边界 |
|---|---|---|
| `stock_owner` | Alembic 迁移、测试 TRUNCATE | schema/表 owner，**不受 RLS** |
| `stock_app` | API / worker 运行时 | 非 owner、`NOBYPASSRLS`、仅 DML |
| `stock_backup` | 备份/校验演练 | 只读 |

**禁止**代码用 postgres 超级用户——会绕过 RLS，掩盖隔离缺陷。

### 3. JobQueue：PG 队列 + SKIP LOCKED + 租约 + 单飞

```python
# worker 拉取（SKIP LOCKED 避免跨 worker 竞争）
job = await queue.acquire(session, kind="import_commit", lease_seconds=90)

# 处理完成（无论成败，都要 finish）
await queue.finish(session, job_id, status=JobStatus.SUCCEEDED, result=result_dict)

# 发 SSE 事件（emit 内部先 flush 让当前事务的待落库事件落库，避免 seq 冲突）
await queue.emit(session, job_id, event_type="progress", payload={"progress": 50})
```
**关键实现细节**：`emit()` 开头必须 `await session.flush()`——autoflush=False 时，`max(seq)` 读不到本事务里未 flush 的事件，连续 emit 会算出同一个 seq 撞唯一约束。

**进度上报必须用 `progress_committed()`**（2026-11-20）：

```python
await queue.progress_committed(user_id, job_id, percent=10, stage="recomputing", message=None)
```

worker 把整个 handler 包在**一个长事务**里，`progress()` 只 flush 不提交——进度事件要等任务结束才可见（前端表现为 SSE 全部帧同一时刻到达），且主事务持有 job 行锁会阻塞心跳续租与取消。`progress_committed()` 用**另开连接**（app 池 + RLS 租户上下文）在 stage 边界独立提交：进度立即可见、心跳/取消不再被挡；`UPDATE job` 先拿行锁再算 `seq`，与 `finish()`/`fail_or_retry()` 串行，不会撞 `uq_job_event_seq`。进度是 best-effort，业务数据仍只由 handler 主事务提交，终态以 done/error 为准。

### 4. 单飞上锁：`kind + scope_key` 部分唯一索引

迁移 `0001_phase1` 里 job 表有唯一索引：

```sql
UNIQUE (kind, scope_key) WHERE status IN ('pending','running')
```
同 scope_key 的任务在 pending/running 状态下只能存在一个——这就是单飞。新任务提交时如果这个唯一索引冲突，`IdempotencyStore` 会返回 `IDEMPOTENCY_IN_PROGRESS`（409 + job_id）。

### 5. 幂等键：三态语义

```
同键同体   → 复用首响应（返回 cached_result，200）
同键异体   → 422 IDEMPOTENCY_KEY_REUSED
处理中     → 409 IDEMPOTENCY_IN_PROGRESS + 正在执行的 job_id
默认有效期  → 24 小时
```

### 6. 游标编解码：不透明、URL 安全、损坏一律 INVALID_CURSOR

```python
from stock_platform.cursor import encode_cursor, decode_cursor

# 编码（JSON 排序键 → base64url，无填充）
cursor = encode_cursor({"d": "2026-06-30", "i": "trd_xxx"})

# 解码（任何 binascii / JSON 解析错误都 raise ApiError(INVALID_CURSOR)）
payload = decode_cursor(cursor)   # {"d": "2026-06-30", "i": "trd_xxx"}
```

### 7. 审计留痕：不含敏感明文

```python
# DO — 只存必要字段
AuditLog(user_id=uid, action="trade.update", target_id=trade_id, before={...}, after={...})

# DON'T — 禁止在 audit 里存 access_token / password / PII
```

### 8. 新仓储方法签名强制 `user_id` 参数

```python
# platform/repositories 风格（ledger/repositories 一致）
class JobRepository:
    async def get_for_user(self, session: AsyncSession, user_id: uuid.UUID, job_id: str) -> Job | None:
        ...
```
**禁止**在 repository 内部调用 `current_context().require_user()`——user_id 必须显式传入。

### 9. 板块公共数据：`market.*` 无 RLS + 端口注入 + CLI 同步

```python
# AppState 启动期装配板块数据源（replay 读夹具，live 读缓存；两者都不在请求内联网）
from stock_platform.sector_source import create_sector_source
sector_data = create_sector_source(settings, session_factory=db.session, clock=resolved_clock)

# 公共查询豁免 user_id（唯一显式例外：market.* 是跨用户公共缓存）
class SectorRepository:
    async def memberships_at(self, session, *, taxonomy, as_of, level=None): ...
```

- `market.sector` / `sector_member` / `benchmark_member` / `sector_bar` / `sector_pull_range` / `sector_sync_state` 六表为**可再生的公共缓存**，无 RLS、无 `user_id`；仓储 docstring 必须标注此例外。
- **禁止**在 API 请求路径里调用 akshare 或写 `market.*`；同步只走 `uv run python -m stock_api.cli sync-sectors`（仅 `SECTOR_MODE=live`，`--dry-run` 只做配置/表检查）。
- 同步幂等：目录/成分按 `(taxonomy, sector_code, classification_version, effective_from)` upsert，成分区间 SCD2；失败保留旧快照，不推进 `sector_sync_state`。
- 权重/暴露全部为标度整数（`*_units`），枚举列用 `text` + 应用层校验（`taxonomy ∈ industry/concept`）。

## 文件清单

| 文件 | 职责 |
|---|---|
| `db.py` | Database 类（连接池 + SET LOCAL app.user_id + 连接归还清空） |
| `models.py` | platform schema ORM（job / job_event / idempotency_key / audit_log / user ...） |
| `config.py` | Settings + build_dsn + get_settings（从根 .env 读） |
| `llm_registry.py` | 模型供应商目录（`config/llm_providers.json`）：供应商/模型/`api_key_env` 解析 + 前端快照（2026-11-22） |
| `tenant.py` | TenantContext（从凭证解析 user_id + 角色） |
| `jobs.py` | JobQueue（acquire / finish / emit + SKIP LOCKED + 租约） |
| `idempotency.py` | IdempotencyStore（三态语义） |
| `ratelimit.py` | RateLimitBucket（PG 窗口桶） |
| `audit.py` | 审计留痕（不含敏感明文） |
| `cursor.py` | encode_cursor / decode_cursor（不透明游标） |
| `ids.py` | ULID 风格 ID 生成（trade_id / import_batch_id ...） |
| `security.py` | hasher_for（密码哈希，pbkdf2） |
| `outbox.py` | Outbox 事件表（投递后置） |
| `market_models.py` | `market` schema ORM：行情缓存 + 板块 6 表（无 RLS，可再生） |
| `sector_source.py` | `create_sector_source`（按 `SECTOR_MODE` 装配 replay/live 源） |
| `sector_live.py` | akshare 适配：同花顺 THS 行业/概念目录（`stock_board_{industry,concept}_name_ths`）+ 成分股（抓取 THS 板块详情页分页表格）+ 基准成分权重（csindex） |
| `sector_replay.py` / `sector_fixture.py` | 夹具读取与 `fixtures/market/sectors.json` 生成（确定性） |
| `sector_validation.py` | 同步结果结构校验（层级/父级/权重和/唯一性，失败整批拒绝） |
| `repositories/sectors.py` | `SectorRepository`（公共查询，豁免 `user_id`） |
| `prompt_templates.py` | 通用提示词默认注册表/描述符（`report/monthly`→`config/report_templates/monthly.md`、`report/annual`→`annual.md`；`persona/comment` 无文件，默认常量在 `stock_contracts.prompts`） |

- **提示词默认注册表只在 `stock_platform.prompt_templates`**：新增/改名模板文件必须同步 `TEMPLATE_FILENAMES` 与 contracts `PROMPT_TEMPLATE_COMBOS`；缺失/为空/未知组合 fail-fast，不在 API 请求内读磁盘外的网络资源。
- **画像短评 Settings**：`PERSONA_COMMENT_ENABLED`（默认 `true`，kill switch）与 `PERSONA_COMMENT_TIMEOUT_SECONDS`（默认 15，1..60）；不要新增 `persona_prefs`/`persona.llm_enabled` 用户偏好字段。
