# 审计读取（API-065/066）开发设计（评审修订版）

> 状态：**待复审**（已按技术负责人评审修订：3 blocker / 6 major / 13 minor；只写设计，不含实现；不改迁移、不改 OpenAPI/API-Catalog 正文）
>
> 基线：`verify/monthly-report-20261214` 最新（2026-12-17 fetch，HEAD `8ccd69d`，PR #46 合并后的 master）
>
> 范围：Period3-05；FR-A4；API-065（本人审计）、API-066（管理员系统级审计，无明细）
>
> 修订依据：技术负责人评审结论（需修改）与用户已拍板决定：UTC 响应 / Asia/Shanghai 切桶、API-066 `limit` 50、审计保留 90 天、`source` 维持 `api` 或 `NULL`、登录失败写审计、不支持按 actor 过滤。
>
> 姊妹文档：[管理端系统状态与备份/恢复演练（API-067~070）](2026-12-17-admin-ops-backup-restore-design.md)。角色模型、任务队列、RLS 基础与 D-04 依赖在两文之间只做摘要并互相链接，不整段复制。
>
> 任务拆分：[审计读取实施任务](../tasks/2026-12-17-audit-log-read-tasks.md)。

---

## 目录

1. [背景与范围](#1-背景与范围)
2. [现状、差距与冲突](#2-现状差距与冲突)
3. [审计口径](#3-审计口径)
4. [架构与流程](#4-架构与流程)
5. [契约草案](#5-契约草案)
6. [权限与隔离](#6-权限与隔离)
7. [数据模型与迁移草案](#7-数据模型与迁移草案)
8. [测试与验收](#8-测试与验收)
9. [灰度、迁移、兼容与回滚](#9-灰度迁移兼容与回滚)
10. [文档同步、决策状态与明确 SKIP](#10-文档同步决策状态与明确-skip)
11. [评审关闭对照表（3B / 6M / 13m）](#11-评审关闭对照表3b--6m--13m)
- [附录 A：现状取证命令](#附录-a现状取证命令)
- [附录 B：关键代码锚点](#附录-b关键代码锚点)

---

## 1. 背景与范围

### 1.1 背景

PRD-v2 FR-A4 要求：记录登录、Token 增删、导入/撤销、数据修改/删除、导出、注销、管理员运维操作；用户可查自己的审计；管理员可查系统级事件（不含交易明细）。DEV-PLAN Period3-05 将其拆为"`audit_log` 全写操作留痕、本人/管理员双视图、admin 无明细"，对应 API-065/066。

API-Catalog §1 L126-127 已登记两个端点，但 §2.4 只有 API-065 的字段级定义（L524-529），API-066 只有一行总表描述。本设计给出两者可直接编码的契约草案，并在 §11 逐条关闭评审意见。

### 1.2 范围

- 审计事件的读取语义：本人视图（API-065）与管理员聚合视图（API-066）。
- 时间口径：响应统一 UTC；按 `Asia/Shanghai` 切桶。
- 审计读取的过滤、分页、排序、脱敏、保留期、读取留痕策略。
- 审计写入的三个补齐：`source` 事实修正、登录失败事件、`request_id` 来源。
- 审计表的不可篡改（append-only）与 `purge-audit` 保留策略。
- 支撑查询的索引、动作注册表与仓储边界。
- 契约/门禁同步：`OPERATION_META`、`UNAUTHENTICATED_MATRIX`、`LIST_ISOLATION_MATRIX`、OpenAPI 快照与 SDK。
- 前端本人审计页 `/audit`：独立顶层语义路由 + 全局导航入口；轻量化（复用现有表格/筛选/分页组件、服务端分页、不引入新状态库/图表、不做导出），边界见 §5.4。

### 1.3 非目标

- 不实现导出（API-059/060，仍暂停）、报告分享、注销流程改造。
- 不改 `platform.audit_log` 的表语义（不加 `user_id`、不启用 RLS）。
- 前端不做 admin 聚合页（API-066 仍为 API-only，后续另评）；本人审计页 `/audit` 本期做（见 §5.4）。
- 不做审计冷归档/外部 SIEM 对接（90 天到期直接 purge，归档列为 SKIP）。
- 不把 `login_attempt` 表包装成审计事件；登录失败改为写 `auth.login_failed`。
- 不支持 API-066 按 actor 过滤（用户已拍板；排障需求另开 `include_actor_filter` 评审）。

### 1.4 可失败的验收标准

| # | 标准 | 判定方式 |
|---|---|---|
| A1 | 在不带 `X-Request-ID` 的登录请求后，`GET /api/v1/audit-logs` 必有一条 `action=auth.login`，其 `request_id` 非空且等于登录响应头 `X-Request-ID`；`actor.id` 等于当前用户，`at` 以 `Z` 结尾 | API 测试（先断言登录响应头，再按 `event_id` 逐字段断言；缺任一字段即失败） |
| A2 | 用户 A 的列表不含用户 B 的任何事件（同库真实写入两条） | 隔离测试（真库、非 mock） |
| A3 | 普通用户调用 `GET /api/v1/admin/audit-logs` → 404 `NOT_FOUND`（不泄露端点存在性）；匿名 → 401 | 越权矩阵 |
| A4 | API-066 响应递归键集合不含 `amount/security_code/target_id/metadata/ip_hash/request_id/actor_id` 中任一键；`source` 为 `null` 时字段仍存在且值为 `null` | 对响应 JSON 递归断言 |
| A5 | `action` 未注册 → 422；`from >= to` → 422；`bucket=hour` 且区间 >7 天 → 422；游标篡改/跨用户复用/过期 → 400 `INVALID_CURSOR`；未知 query → 400 `UNKNOWN_QUERY_PARAM` | 参数化测试 |
| A6 | admin 读取系统审计后新增一条 `audit.admin_read`，其 `metadata` 不含返回内容；写审计失败则请求失败（不返回未留痕结果） | 事务测试 + 失败注入 |
| A7 | 按 `Asia/Shanghai` 切桶的 `bucket_start` 为 UTC 瞬时：上海 2026-12-17 的日桶等于 `2026-12-16T16:00:00Z`；同一批数据用 §8.5 的独立 SQL 对拍一致 | 固定夹具 + 独立 oracle |
| A8 | `stock_app` 对 `platform.audit_log` 执行 `UPDATE/DELETE` 被拒绝；`purge-audit` 以 owner 身份可删 90 天前事件，但 `account.delete` 永久保留 | 集成测试（app/owner 两种连接） |
| A9 | `make api-check`、`gate_tenant_coverage`、`test_openapi_contract` 全绿：operationId 唯一、problem+json 与 2xx 示例齐备、`OPERATION_META` 与矩阵已登记 | 门禁 |
| A10 | 前端 `/audit` 为独立顶层路由且有全局导航入口；仅本人审计、服务端分页、复用现有表格/筛选/分页组件；无 admin 页、无导出、无图表、无新状态库；README 与两份前端 AGENTS 已更新 | 前端验收（路由访问、导航点击、分页请求、文档 grep） |

> **金标来源**：审计过滤/聚合的期望值由测试直接插入 `platform.audit_log` 行后按 SQL 语义手算，不由接口输出回填；时间桶用 §8.5 的同一 SQL 表达式独立计算；不可篡改用 app/owner 两种 DSN 实测。

---

## 2. 现状、差距与冲突

### 2.1 已存在的事实

| 事实 | 证据 |
|---|---|
| `platform.audit_log` 已建表：`id(bigint)/actor_id/action/target_type/target_id/meta(jsonb)/request_id/ip_hash/source/at` | `backend/migrations/versions/0001_phase1_schema.py` L163-183；模型 `backend/packages/platform/src/stock_platform/models.py` L285-304 |
| 审计写入统一走 `audit.record()`，与业务同事务，写入前 `redact()` 敏感键 | `backend/packages/platform/src/stock_platform/audit.py` |
| 已有索引 `ix_audit_actor_at(actor_id, at)`、`ix_audit_action(action)` | `0001_phase1_schema.py` L180-185 |
| `audit_log` **未启用 RLS**；`stock_app` 被授予 `SELECT, INSERT, UPDATE, DELETE`（`0001` 的 `GRANT ... ON ALL TABLES`） | `0002_platform_tenant_rls.py` L20-33；`0001_phase1_schema.py` L63-73 |
| **没有审计读取路由**；`ops.py` 只有 health/version/metrics/error-codes | `backend/services/api/src/stock_api/routers/ops.py` |
| `request_id` 由 `RequestContextMiddleware` 写入 contextvar；`obs.get_request_id()` 可读；默认 `"-"` | `middlewares.py` L37-52；`stock_platform/obs.py` L20/L65-70 |
| **多数审计调用点从请求头取 `request_id`，没有回落到中间件 contextvar**；客户端不传时为 `null` | `auth.py` L137/L488/L609/L693、`tokens.py` L88/L129、`settings.py` L374/L660、`imports.py` L709/L723、`admin_import_rules.py`、`trades.py`、`revisions.py`、`reasons.py`、`rounds.py` |
| `source` 现状：多数调用显式传 `"api"`；**9 个调用点未传 `source`（落库为 `NULL`），归为 5 个调用族**：imports（`import.commit`）、rounds（`round_insights.refresh`）、trades（`trade.update/delete/restore`）、revisions（`trade.revision.*`）、reasons（`trade_reason.*`）。另有 `auth.login`/`auth.register` 经 `_issue_session` 统一传 `api` | AST 清点见附录 A；与评审记录的"6 类"存在计数差异，按当前基线实测为准 |
| 现有审计动作：**22 个用户/业务动作**（不含 `import_rule.*`；含 `auth.email_code.send`、`trade.revision.*`），另有 3 个 `import_rule.*` 管理员动作 | AST 清点见 §7.3 |
| **登录失败不写审计**；失败计数只在 `platform.login_attempt` | `auth.py` login 分支；`models.py::LoginAttempt` |
| 测试夹具只有 `account_factory` / `admin`，不存在 Catalog 写的 `fx_audit` | `backend/tests/conftest.py` L249-299 |

### 2.2 差距

1. **没有读路径**：`AuditLog` 模型与写入存在，但没有 router / repository 查询方法。
2. **没有动作注册表**：`action` 是自由字符串，Catalog 要求"action 非法 → 422"，当前无法判定合法集合。
3. **没有游标索引**：现有 `(actor_id, at)` 与 `(action)` 索引不覆盖 `(at DESC, id DESC)` 及聚合排序。
4. **没有保留机制**：`audit_log` 无限增长；用户已决定 90 天 + 月度 purge，但 CLI 未实现。
5. **审计可被应用角色篡改**：`stock_app` 拥有 `UPDATE/DELETE`，与"审计只追加"冲突。
6. **request_id 经常为空**：中间件已生成，但调用点没读 contextvar。
7. **登录失败不可见**：管理员聚合无法统计失败登录。
8. **门禁未登记**：`OPERATION_META`、`UNAUTHENTICATED_MATRIX`、`LIST_ISOLATION_MATRIX` 未包含新端点，合并后会红。

### 2.3 与现有文档/契约的冲突

| # | 冲突 | 本文处置 |
|---|---|---|
| C1 | Catalog §2.4 只有 API-065，API-066 无字段级契约 | §5.2 给草案；实现前一次性补 §2.4，本次不改正文 |
| C2 | Catalog §0.4 要求 `{items,next_cursor,has_more}`；API-065 原文只写 `items/next_cursor` | **新端点一律返回 `has_more`**（评审建议 + Catalog 强制项）；旧端点（如 `JobPage`）不回改，作为历史例外登记 |
| C3 | Catalog 定义 `source(web|pat|admin)`，用户决定维持 `api` 或 `NULL` | 读路径枚举补 `api + null`；响应 `source` 可为 `null`；过滤参数只接受 `api`（当前唯一非空值），不提供 NULL 过滤值；Catalog 后续同步为"当前实现值 `api|NULL`，`web/pat/admin` 为未来扩展" |
| C4 | Catalog §0.4 未规定时间桶时区 | 明确：响应 UTC；`bucket=day/hour` 按 `Asia/Shanghai` 切桶；SQL 见 §3.5 |
| C5 | API-Catalog §1 总表未写 API-066 的 `limit` 默认值 | 明确 `limit=50`、范围 1~200，与 §0.4 一致 |
| C6 | Catalog §6 写 `fx_audit`，实际无此夹具 | 测试沿用 `account_factory`/`admin`，并在测试文件注明映射；文档同步项 |
| C7 | `audit.record` 的 `_REDACT_KEYS` 不含 `idempotency_key`，而 `account.delete` 的 meta 正写了它 | §6.4 追加脱敏键，随实现任务一起做 |
| C8 | `test_openapi_contract.py` 硬编码 operation 数 102 | 新增 2 个端点后改为 104；任务文档 T-AUD-07 负责 |

---

## 3. 审计口径

### 3.1 唯一来源与字段语义

审计事件只能由 `stock_platform.audit.record()` 写入，禁止路由直接 `session.add(AuditLog(...))`。读路径只能读 `platform.audit_log`，不得从业务表反推"发生过什么"。

| 字段 | 口径 |
|---|---|
| `event_id` | `audit_log.id`（bigint、全局递增），作为游标 tiebreaker |
| `actor.id` | 操作者 `user_id`；登录失败等未知主体为 `null`，只出现在 admin 聚合计数中，不在本人视图出现 |
| `action` | `domain.verb` 形式，最长 64；注册表见 §7.3；过滤参数只接受注册值 |
| `target.type/id` | 资源类型与 ID；`target_id` 不做外键（用户物理删除后审计仍留存）；两者都空时响应 `target=null` |
| `at` | 数据库 `now()`（timestamptz）；**响应统一 UTC（`Z`）**，不返回 `+08:00` |
| `request_id` | 新写入必须取 `RequestContextMiddleware` 注入的 contextvar（§4.2），保证非空；历史行可能为 `null`，响应显式 `null` |
| `ip_hash` | 客户端 IP 的 SHA-256/HMAC 摘要；绝不返回明文 IP；旧行可能为 `null` |
| `source` | 当前实现只有 `"api"` 或 `NULL`；响应原样返回（`null` 显式保留）；不伪造 `web/pat/admin` |
| `metadata` | 写入前已按敏感键脱敏的 JSONB；只在本人视图返回，admin 视图不返回 |

### 3.2 可见范围

| 端点 | 调用者 | 可见范围 | 明细 |
|---|---|---|---|
| API-065 `GET /audit-logs` | 任意已认证用户（含 admin 读自己） | `actor_id = 当前 user_id` | 本人事件全字段（`metadata` 已脱敏） |
| API-066 `GET /admin/audit-logs` | 仅 admin | 全库聚合，不含任何单条事件 | 只给按时间桶 + action + source 的计数，不给 `target/meta/ip/request_id/actor_id` |

**"admin 视图不得泄露业务明细"的判定**：响应中不得出现任何能定位到具体交易/回合/证券的字段，也不得出现单条事件的自由文本 `metadata`。聚合行只允许 `bucket_start/action/source/events/actors/failures/first_at/last_at`；`actors` 是去重计数，不是 ID 列表。

**不支持按 actor 过滤**：API-066 不提供 `actor_id` 参数；排障若需定位到人，另开 `include_actor_filter` 评审（会扩大个人数据可见面），本期不做。

### 3.3 审计读取本身是否记审计

| 操作 | 是否留痕 | 理由 |
|---|---|---|
| 本人读自己的审计（API-065） | **否** | 读取自己的数据不是特权操作；留痕会让每次翻页写一行，形成自我放大噪声 |
| admin 读系统审计（API-066） | **是**：写 `audit.admin_read`，`meta={endpoint,filters,buckets,row_count}`，不含返回内容 | 跨租户读取必须可追责；写入与读取同一事务，写失败则请求失败（fail-closed） |

管理员运维类操作（备份/演练）的留痕见姊妹文档 §6.6，不在此重复。

### 3.4 保留期、purge 与脱敏

- **保留期（用户已拍板）**：`AUDIT_RETENTION_DAYS=90`；**每月 1 日 03:00（Asia/Shanghai）低峰**执行 `purge-audit`。
- **永久保留**：`action='account.delete'` 永不 purge（合规留存），purge SQL 显式排除。
- **执行方式**：`purge-audit --days 90 --batch-size 5000 --sleep-ms 200 [--dry-run]`（或 `make purge-audit ARGS='--dry-run'`）；按 `(at, id)` 升序分批，每批独立事务，批间 sleep 200ms，避免长事务与锁膨胀。子查询使用 `FOR UPDATE SKIP LOCKED` 支持并发执行；`OperationalError` 最多重试 3 次（1s/2s 退避）。正式执行前必须先 dry-run 并由人工确认。
- **删除语句骨架**（owner 连接）：
  ```sql
  DELETE FROM platform.audit_log
  WHERE id IN (
    SELECT id FROM platform.audit_log
    WHERE at < now() - make_interval(days => :days)
      AND action <> 'account.delete'
    ORDER BY at, id
    LIMIT :batch_size
  )
  ```
  循环直到受影响行数为 0 或达到单次上限；输出 `deleted/remaining/skipped_account_delete` 计数。
- **写入脱敏**：`_REDACT_KEYS` 追加 `idempotency_key`、`cookie`、`set_cookie`、`client_secret`、`password_confirm`；大小写不敏感、递归处理（现有实现已递归）。
- **读取脱敏**：本人视图返回 `metadata` 前再过一次 `redact()`；admin 视图完全不返回 `metadata`。
- **不返回**：明文 IP、原始 `Authorization`、任何 `*_token`。

### 3.5 时间、排序、过滤、分页

#### 时间口径

- **响应**：所有时间字段统一 UTC，序列化为 RFC3339 `...Z`。
- **过滤**：`from`/`to` 是 UTC 瞬时，半开 `[from, to)`；必须带时区（`Z` 或 offset），无时区 → 422；`from >= to` → 422。
- **切桶**：`bucket=day|hour` 按 `Asia/Shanghai` 切分，但 `bucket_start` 仍返回 UTC 瞬时。SQL 固定为：

```sql
-- day
date_trunc('day', at AT TIME ZONE 'Asia/Shanghai') AT TIME ZONE 'Asia/Shanghai' AS bucket_start
-- hour
date_trunc('hour', at AT TIME ZONE 'Asia/Shanghai') AT TIME ZONE 'Asia/Shanghai' AS bucket_start
```

第一段得到"上海本地墙钟时间"，第二段 `AT TIME ZONE 'Asia/Shanghai'` 把它还原为 `timestamptz`（UTC 内部表示）。`GROUP BY` 必须使用同一表达式；§8.5 的 oracle 也必须逐字复用。

示例：上海 `2026-12-17 00:00:00` 的日桶在响应中是 `2026-12-16T16:00:00Z`；上海 `2026-12-17 09:31` 的事件 `at` 是 `2026-12-17T01:31:00Z`。

#### 排序与游标

- API-065：固定 `at DESC, id DESC`。
- API-066：固定 `bucket_start DESC, action ASC, coalesce(source,'') ASC`（`source` 为 `NULL` 时按空串排序，保证稳定）。
- API-065 游标载荷：`{"u": user_id, "f": 过滤指纹, "t": at_utc_iso, "i": id, "e": 过期epoch}`。
- API-066 聚合游标载荷：`{"u": admin_id, "f": 过滤指纹, "b": bucket_start_utc_iso, "a": action, "s": source_or_empty, "e": 过期epoch}`。
- 两者都复用 `stock_platform.cursor.encode_cursor/decode_cursor`（其约束是所有 value 必须是 `str`，上述载荷满足）。
- 校验：`u/f` 不匹配、`e` 过期（24h）、字段缺失 → 400 `INVALID_CURSOR`；不返回 offset。
- API-066 翻页谓词：
  ```sql
  bucket_start < :b
  OR (bucket_start = :b AND action > :a)
  OR (bucket_start = :b AND action = :a AND coalesce(source,'') > :s)
  ```
  `ORDER BY` 与谓词使用同一 `coalesce` 表达式，避免 NULL 排序歧义。

#### 分页与 has_more

- API-065：`limit` 默认 50，范围 1~200。
- API-066：`limit` 默认 **50**，范围 1~200（与 Catalog §0.4 对齐；修正评审前草案的 100）。
- 两个端点都返回 `has_more`：`limit+1` 探测，去掉多余行后置位；`next_cursor=null` 时 `has_more` 必须为 `false`。
- 未知 query 参数由 `StrictQueryRoute` 统一 400 `UNKNOWN_QUERY_PARAM`。

---

## 4. 架构与流程

### 4.1 分层落点

| 层 | 新增 | 说明 |
|---|---|---|
| `stock_contracts` | `audit_actions.py`（动作注册表） | 纯常量，无 I/O |
| `stock_platform` | `repositories/audit.py`、`obs.current_request_id()` 辅助 | 平台层允许 DB I/O；`current_request_id()` 把 contextvar 的 `"-"` 归一为 `None` |
| `stock_api` | `routers/audit.py`、`schemas.py` 新 DTO、`middlewares.py` 暴露 `request.state.request_id` | 只做鉴权、参数校验、编排 |
| 迁移 | 审计索引 + append-only 授权/触发器（与姊妹文档同一迁移，见 §9.2） | 本次不创建 |

禁止 `stock_platform` 反向 import `stock_api`；`stock_core` 不参与本设计。

### 4.2 request_id 的正确来源

现状：中间件已 `set_request_id(request_id)`（contextvar），但审计调用点大多 `request.headers.get("x-request-id")`，客户端不传时落 `null`。

修订：

1. 中间件在设置 contextvar 的同时写入 `request.state.request_id`（或 `scope["state"]["request_id"]`），供同步代码取用。
2. 新增 `stock_platform.obs.current_request_id() -> str | None`：读取 contextvar，`"-"` 归一为 `None`。
3. 所有审计调用点（含本次新增的 `auth.login_failed`）统一使用 `current_request_id()`；禁止再直接读请求头。
4. 后台 job 等无 HTTP 上下文的路径，`current_request_id()` 返回 `None`，允许落 `null`；有 HTTP 上下文的写操作必须非空。
5. A1 用"不带 `X-Request-ID` 的登录"验证服务端生成值非空且与响应头一致。
6. 登录失败审计与登录响应同事务：写审计失败时按 **fail-closed** 返回 500（D-AUD-05 已拍板），不静默放过失败登录。

### 4.3 读路径

```text
GET /audit-logs
  → deps.get_tenant（JWT/PAT → TenantContext）
  → AuditLogRepository.list_for_actor(session, actor_id=user_id, filters, cursor)
      （app 角色；audit_log 无 RLS，必须显式 actor_id 过滤）
  → AuditLogPage（含 has_more）

GET /admin/audit-logs
  → ctx.require_admin + DB 角色复核（防 15min JWT 过期前被降权）
  → AuditLogRepository.aggregate_system(session, filters)（无 actor 过滤，仅聚合）
  → audit.record(action="audit.admin_read", request_id=current_request_id(), ...) 同事务
  → AdminAuditPage（含 has_more）
```

### 4.4 与任务队列/RLS 的关系

本组端点不创建 job。`platform.job` 的 RLS 与队列聚合方案只影响姊妹文档的 API-067；`audit_log` 自身无 RLS、靠显式 `actor_id` 过滤，并新增 append-only 约束（§6.2）。

---

## 5. 契约草案

> 实现前应补进 API-Catalog §2.4；本次不改正文。端点使用 `APIRouter(route_class=StrictQueryRoute)`；非 ops tag 必须声明 `application/problem+json` 错误响应与 2xx 示例（`api-check` [d]/[e]）。所有时间示例均为 UTC。

### 5.1 API-065 `GET /api/v1/audit-logs`

- 认证：read（access JWT 或 read/write PAT）；admin 调用时只返回 admin 自己的事件。
- operationId：`listAuditLogs`
- 请求 query：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `action` | string(≤64) | 否 | 注册表内精确匹配、区分大小写；未注册 → 422 `VALIDATION_ERROR`；不接受逗号分隔 |
| `target_type` | string(≤32) | 否 | 精确匹配 |
| `from` | RFC3339（带时区） | 否 | 含；UTC 瞬时 |
| `to` | RFC3339（带时区） | 否 | 不含；`from >= to` → 422 |
| `limit` | int 1~200 | 否 | 默认 50 |
| `cursor` | string | 否 | 不透明游标 |

- 响应 200：

```json
{
  "items": [
    {
      "event_id": 10241,
      "actor": {"id": "1f0c9e0a-..."},
      "action": "auth.login",
      "target": {"type": "user", "id": "1f0c9e0a-..."},
      "at": "2026-12-17T01:31:02.184Z",
      "request_id": "01J...",
      "ip_hash": "9f2c...",
      "source": "api",
      "metadata": {"device_name": "Chrome"}
    },
    {
      "event_id": 10240,
      "actor": {"id": "1f0c9e0a-..."},
      "action": "import.commit",
      "target": {"type": "import_batch", "id": "imp_01J..."},
      "at": "2026-12-17T01:20:00.000Z",
      "request_id": null,
      "ip_hash": null,
      "source": null,
      "metadata": {}
    }
  ],
  "next_cursor": "eyJ1Ijoi...",
  "has_more": true
}
```

- 错误码：`INVALID_CURSOR(400)`、`UNKNOWN_QUERY_PARAM(400)`、`VALIDATION_ERROR(422)`、`TOKEN_EXPIRED/TOKEN_REVOKED(401)`、`RATE_LIMITED(429)`。
- 说明：
  - `target` 在 `target_type`/`target_id` 均为空时为 `null`；
  - `metadata` 读取前二次 `redact()`；旧行可能含未知键，原样返回但已脱敏；
  - `actor.id` 恒等于当前用户（本人视图），保留对象形态是为与 admin 视图/未来共享 schema 对齐；
  - `source` 为 `null` 时字段仍存在；不把 `null` 渲染成 `"api"`；
  - Catalog 已移除 `FORBIDDEN(403)`；本端点无越权路径，未来若增加"代查"参数再单列评审。

### 5.2 API-066 `GET /api/v1/admin/audit-logs`

- 认证：admin；user → 404 `NOT_FOUND`（不泄露端点存在性）；匿名 → 401。
- operationId：`adminListAuditLogs`
- 请求 query：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `from` | RFC3339（带时区） | 否 | 默认 `now-24h`（UTC） |
| `to` | RFC3339（带时区） | 否 | 默认 `now`（UTC） |
| `bucket` | `hour`\|`day` | 否 | 默认 `day`；`hour` 仅允许区间 ≤7 天，否则 422 |
| `action` | string | 否 | 注册表内精确匹配 |
| `source` | `api` | 否 | 只接受当前存在的非空值；**不提供 NULL 过滤值**（缺省表示包含 NULL） |
| `limit` | int 1~200 | 否 | **默认 50** |
| `cursor` | string | 否 | 不透明聚合游标（§3.5） |

- 响应 200：

```json
{
  "items": [
    {
      "bucket_start": "2026-12-16T16:00:00Z",
      "action": "auth.login",
      "source": "api",
      "events": 42,
      "actors": 7,
      "failures": 0,
      "first_at": "2026-12-17T00:12:00Z",
      "last_at": "2026-12-17T14:45:11Z"
    },
    {
      "bucket_start": "2026-12-16T16:00:00Z",
      "action": "auth.login_failed",
      "source": "api",
      "events": 3,
      "actors": 0,
      "failures": 3,
      "first_at": "2026-12-17T02:01:00Z",
      "last_at": "2026-12-17T02:05:00Z"
    }
  ],
  "summary": {
    "total_events": 1834,
    "distinct_actors": 23,
    "top_actions": [{"action": "auth.login", "events": 900}]
  },
  "next_cursor": null,
  "has_more": false
}
```

- 明确不返回：`target_type/target_id/metadata/ip_hash/request_id/actor_id/email/security_code/amount`。
- `bucket_start` 是 UTC；上海日桶对应前一日 `16:00:00Z`（见 §3.5）。
- `actors`：该桶内 `count(distinct actor_id)`；`actor_id IS NULL` 的行（如登录失败）不计入 `actors`，只计入 `events` 与 `failures`。
- `failures`：该桶内 `action='auth.login_failed'` 的事件数；其他 action 为 0。
- `summary.top_actions`：按 `events DESC, action ASC` 取前 5。
- 错误码：`NOT_FOUND(404)`、`TOKEN_EXPIRED/TOKEN_REVOKED(401)`、`VALIDATION_ERROR(422)`、`RATE_LIMITED(429)`、`INVALID_CURSOR(400)`。
- 副作用：写一条 `audit.admin_read`（§3.3），与读取同事务。

### 5.3 与现有 Catalog 的差异

| 项 | 现状 | 本设计需要 |
|---|---|---|
| API-066 详细契约 | 只有 §1 总表行 | 补 §2.4 小节（请求/响应/错误码/验收） |
| `source` 枚举 | `web|pat|admin` | 改为"当前 `api|NULL`；`web/pat/admin` 为未来扩展" |
| API-066 `limit` | 总表未写 | 明确 50（1~200） |
| `has_more` | §0.4 强制，但部分旧端点没有 | 两个新端点必须返回；旧端点作为历史例外 |
| 时间 | 未规定时区 | 响应 UTC；day/hour 按 `Asia/Shanghai` 切桶 |
| §6 验收夹具 | `fx_audit` | 改为实际夹具名或补建夹具 |
| API-065 的 403 | 原错误码表列 `FORBIDDEN` | 已随契约修订移除（本端点无自然 403） |

### 5.4 前端路由与轻量化边界

**路由**：新增独立顶层语义路由 `/audit`（本人审计），**不**挂在 Settings/Dashboard 等已有页面下，不作为标签页或内嵌子路由；只在全局导航增加一个入口。

**本期范围**：

| 做 | 不做 |
|---|---|
| 本人审计列表（API-065） | admin 聚合页（API-066 仍为 API-only，后续另评） |
| `action`/`target_type`/时间过滤 | 导出（CSV/PDF/下载） |
| 服务端游标分页（`limit`/`cursor`/`has_more`） | 图表、趋势图、新状态库 |
| 空态、加载态、401 跳登录、429 提示 | 前端计算桶、前端脱敏、前端聚合 |
| 复用现有表格/筛选/分页组件 | 新建通用组件库或设计系统 |

**渲染约束**：

- 只渲染后端字段；`source=null` 显示为占位符（如 `—`），不渲染成 `api`；`request_id`/`ip_hash` 为空时同样占位，不隐藏列。
- 时间按浏览器本地时区展示，但数据源必须是后端 UTC 字符串；前端不做时区推断或切桶。
- 分页只透传 `cursor`，不自行计算 offset；`has_more=false` 时禁用"下一页"。
- 错误按 RFC 7807 的 `code/what_to_do` 展示，不吞掉 `INVALID_CURSOR`。

**文档同步（由前端任务负责，本次不改 frontend 文档）**：根 `README.md`、`frontend/AGENTS.md`、`frontend/apps/web/AGENTS.md` 补充 `/audit` 路由、导航入口与上述轻量化边界。

---

## 6. 权限与隔离

### 6.1 角色模型与鉴权顺序

| 凭证 | 角色来源 | 风险 | 处置 |
|---|---|---|---|
| access JWT | 登录时写入 `role` claim，15min 有效 | 管理员被降权后旧 token 仍有 admin 权限最长 15min | API-066 在 `require_admin()` 后再查一次 `platform.user.role`；非 admin → 404 `NOT_FOUND` |
| PAT | `_resolve_pat` 每次按 token_hash 查库并继承 owner 当前 role | 无（实时） | 仍走同一 `require_admin` |
| 匿名 | 无 | — | 401 `TOKEN_EXPIRED` |

鉴权顺序固定为：**认证（401）→ scope（403 `INSUFFICIENT_SCOPE`）→ 角色（404 `NOT_FOUND`，admin 端点不泄露存在性）→ 资源（404）**。API-065 只需 read；API-066 需要 admin 角色。管理员运维端点的同一套角色模型见姊妹文档 §6.1。

### 6.2 RLS、跨租户与不可篡改

| 表 | RLS | 访问方式 | 约束 |
|---|---|---|---|
| `platform.audit_log` | 否（allowlist） | API-065：`actor_id=user_id` 强制过滤；API-066：全库聚合 | 新增 append-only：revoke `UPDATE/DELETE` + 触发器（§7.4） |

- 本组两个端点都没有路径资源 ID，因此不存在"跨用户 404"路径；隔离靠 `actor_id` 谓词与 admin 角色检查。
- 未来若增加"按用户代查"参数，必须遵守跨用户 404，并单列评审（会扩大管理员可见面）。
- `audit_log` 不启用 RLS 的理由沿用 `0002_platform_tenant_rls.py`：审计包含登录失败等 `actor` 未知事件，且 admin 聚合需要全库计数；改用 RLS 会让系统级视图失效。
- **不可篡改是 defense-in-depth**：即使应用代码没有 UPDATE/DELETE，也不应把该权限留给 `stock_app`。详见 §7.4 与 §9.2。

### 6.3 限流

| 端点 | 建议阈值 | 键 |
|---|---|---|
| API-065 | 120 次/分钟/用户 | `audit:{user_id}` |
| API-066 | 30 次/分钟/admin | `admin_audit:{user_id}` |

超限 → 429 `RATE_LIMITED` + `Retry-After`。

### 6.4 敏感字段与脱敏

- 响应：审计 `metadata` 二次脱敏；admin 聚合无明细；不返回明文 IP、`Authorization`、任何 `*_token`。
- 写入：`_REDACT_KEYS` 追加 §3.4 的键（C7）。
- 日志：审计读取只记录 `request_id/user_id/route/耗时/返回条数`，不记录事件内容。
- 登录失败：`target_id` 用 `sha256(email)`，不落明文邮箱；`meta` 只放 `{"reason":"bad_credentials"}`。

---

## 7. 数据模型与迁移草案

### 7.1 不新增表

- 不建 `platform.audit_read`：admin 读取留痕直接写 `audit_log`。
- 不给 `audit_log` 加 `user_id`：会改变系统表语义并触发 RLS 门禁，继续用 `actor_id`。
- 不建审计归档表；90 天到期直接 purge，冷归档非本期。

### 7.2 索引草案

```sql
-- 本人列表：actor + 稳定倒序
CREATE INDEX ix_audit_actor_at_id ON platform.audit_log (actor_id, at DESC, id DESC);
-- action 过滤
CREATE INDEX ix_audit_action_at_id ON platform.audit_log (action, at DESC, id DESC);
-- 全库聚合时间范围
CREATE INDEX ix_audit_at_id ON platform.audit_log (at DESC, id DESC);
-- purge：只扫可删行，排除永久保留的 account.delete
CREATE INDEX ix_audit_purgeable ON platform.audit_log (at, id)
  WHERE action <> 'account.delete';
```

- 保留既有 `ix_audit_actor_at`/`ix_audit_action`；新索引覆盖游标排序与 tiebreaker，稳定后再在 contract 阶段删除冗余旧索引（不在本期）。
- 不建 `target_type` 单列索引：选择度低，先由 `actor/action` 收窄。

### 7.3 动作注册表（精确值）

代码实测：**22 个现有用户/业务动作**（评审口径，不含 `import_rule.*`），另有 3 个 `import_rule.*` 管理员动作。本期新增 2 个：`auth.login_failed`、`audit.admin_read`。注册表共 27 个；姊妹文档的 `ops.backup.*` / `ops.restore_drill.*` 由运维任务追加，不在此计数。

| # | action | 来源/说明 |
|---:|---|---|
| 1 | `account.delete` | 注销；**purge 永久排除** |
| 2 | `auth.email_code.send` | 注册/找回验证码发送 |
| 3 | `auth.login` | 登录成功（经 `_issue_session`） |
| 4 | `auth.logout` | 登出 |
| 5 | `auth.password_reset` | 找回密码 |
| 6 | `auth.register` | 注册（经 `_issue_session`） |
| 7 | `chat.conversation.delete` | 删除对话 |
| 8 | `import.commit` | 导入提交 |
| 9 | `import.mapping_revoked` | 撤销映射 |
| 10 | `import.revoke` | 撤销批次 |
| 11 | `round_insights.refresh` | 回合洞察刷新 |
| 12 | `settings.patch` | 设置修改 |
| 13 | `settings.reset_bill_data` | 重置账单数据 |
| 14 | `token.create` | PAT 创建 |
| 15 | `token.revoke` | PAT 撤销 |
| 16 | `trade.delete` | 流水删除 |
| 17 | `trade.restore` | 流水恢复 |
| 18 | `trade.update` | 流水修改 |
| 19 | `trade.revision.delete` | 超卖修订撤回 |
| 20 | `trade.revision.upsert` | 超卖修订写入 |
| 21 | `trade_reason.delete` | 理由删除 |
| 22 | `trade_reason.write` | 理由写入 |
| 23 | `import_rule.created` | 管理员列规则（不在 22 个业务动作内） |
| 24 | `import_rule.updated` | 同上 |
| 25 | `import_rule.deleted` | 同上 |
| 26 | `auth.login_failed` | **本期新增**：actor=null、IP 哈希、`target_id=sha256(email)` |
| 27 | `audit.admin_read` | **本期新增**：API-066 读取留痕 |

规则：

- 写入侧：`audit.record()` 在 `env != "prod"` 时对未注册 action 打 warning（不阻断历史调用）；注册表稳定后升级为强制。
- 读取侧：`action` 过滤只接受上表值，未注册 → 422 `VALIDATION_ERROR`；历史库中若存在未知 action，仍可被列表读出，但不可作为过滤条件。
- 注册表是唯一来源（`stock_contracts/audit_actions.py`）；不得在 router 内维护第二份白名单。

### 7.4 审计不可篡改迁移草案

```sql
-- 1) 收回应用角色的篡改权限（audit 只允许追加与读取）
REVOKE UPDATE, DELETE, TRUNCATE ON platform.audit_log FROM stock_app;

-- 2) 触发器兜底：除 owner 外一律拒绝 UPDATE/DELETE
CREATE OR REPLACE FUNCTION platform.audit_log_append_only()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF current_user = 'stock_owner' THEN
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
  END IF;
  RAISE EXCEPTION 'platform.audit_log is append-only';
END;
$$;

CREATE TRIGGER trg_audit_log_append_only
BEFORE UPDATE OR DELETE ON platform.audit_log
FOR EACH ROW EXECUTE FUNCTION platform.audit_log_append_only();
```

- `TRUNCATE` 不受行触发器约束，但 `stock_app` 未被授予 TRUNCATE；测试清库走 owner 连接（`conftest.py` 已如此）。
- `purge-audit` 使用 owner 连接（与 `purge-email-codes` 一致），触发器放行；应用连接不可删。
- 兼容性：全仓无应用侧 `UPDATE/DELETE audit_log`；`stock_backup` 只有 SELECT；`0001` 的 `ALTER DEFAULT PRIVILEGES` 只影响未来表，不会把权限加回已存在的 `audit_log`。
- **已拍板（D-AUD-01）**：采用本节的 `REVOKE UPDATE/DELETE/TRUNCATE` + owner 例外触发器；本期**不引入**独立 `stock_audit_writer` 角色。独立角色作为未来若需进一步最小化 SELECT 权限时的备选，不在本期实施。

### 7.5 迁移说明

- T-AUD-01 已落地为 `0031_audit_append_only`（仅审计索引与 append-only）；姊妹文档的 `backup_run` 扩展、`ops_queue_stats()` 后续另起 `0032`，避免一条迁移跨两个未完成任务。
- 本文负责其中的审计索引与不可篡改部分；实施时一次提交，downgrade 逆序恢复授权/删触发器/删索引。
- 更新 `platform.schema_version` 与 `stock_api/version.py::SCHEMA_VERSION`。

---

## 8. 测试与验收

### 8.1 端点/角色矩阵

| 端点 | 匿名 | user | admin | read PAT(user) | admin PAT |
|---|---|---|---|---|---|
| GET /audit-logs | 401 | 200（仅本人） | 200（仅本人） | 200 | 200 |
| GET /admin/audit-logs | 401 | 404 NOT_FOUND | 200 聚合 | 404 | 200 |

### 8.2 测试分层与门禁登记

| 层 | 文件（建议） | 覆盖 |
|---|---|---|
| 单元（platform） | `backend/tests/unit/platform/test_audit_repo.py` | 游标编解码/绑定/过期、聚合分组、UTC 与上海切桶、时间边界 `[from,to)` |
| 单元（contracts） | `backend/tests/unit/contracts/test_audit_actions.py` | 注册表含 27 个值、无重复、22 个业务动作全覆盖 |
| API | `backend/tests/api/test_api_065_066_audit.py` | happy / 越权 / 非法 action / 游标篡改 / admin 无明细键 / has_more / UTC |
| 隔离 | `backend/tests/integration/test_platform_rls.py` 扩展 | `audit_log` 无 RLS 时仓储仍强制 `actor_id`；app 角色 UPDATE/DELETE 被拒 |
| 保留 | `backend/tests/integration/test_audit_purge.py` | dry-run 不删、90 天边界、`account.delete` 永久保留、批大小 |
| 门禁 | `backend/tests/contract/test_openapi_contract.py`、`backend/tests/isolation/test_isolation_matrix.py` | operation 数 102→104；两个 operation 进 `OPERATION_META` 与 `UNAUTHENTICATED_MATRIX`；`/audit-logs` 进 `LIST_ISOLATION_MATRIX`；`gate_tenant_coverage` 绿 |

`OPERATION_META` 登记草案：

```python
"listAuditLogs": {
    "api_id": "API-065",
    "scope": "read",
    "idempotent": False,
    "async": False,
    "error_codes": [
        "INVALID_CURSOR", "UNKNOWN_QUERY_PARAM", "VALIDATION_ERROR",
        "TOKEN_EXPIRED", "TOKEN_REVOKED", "MULTIPLE_CREDENTIALS", "RATE_LIMITED",
    ],
},
"adminListAuditLogs": {
    "api_id": "API-066",
    "scope": "admin",
    "idempotent": False,
    "async": False,
    "error_codes": [
        "NOT_FOUND", "INVALID_CURSOR", "VALIDATION_ERROR",
        "TOKEN_EXPIRED", "TOKEN_REVOKED", "MULTIPLE_CREDENTIALS", "RATE_LIMITED",
    ],
},
```

矩阵登记草案：

```python
# UNAUTHENTICATED_MATRIX
("get", "/audit-logs"),
("get", "/admin/audit-logs"),

# LIST_ISOLATION_MATRIX（本人审计跨租户不串号）
("get", "/audit-logs"),
```

`/admin/audit-logs` 无路径资源 ID，不进 `RESOURCE_MATRIX`；user→404 由 API 测试覆盖，不需要 `ADMIN_FORBIDDEN`（该矩阵语义是"admin 读业务数据被拒"，方向相反）。

### 8.3 关键用例（可直接转代码）

**A1 / API-065**

1. 不带 `X-Request-ID` 登录：记录响应头 `X-Request-ID`；随后查审计，断言 `action=auth.login` 的行 `request_id` 非空且相等，`actor.id==self`，`at` 以 `Z` 结尾。
2. 用户 B 登录后查 A 的用户 ID 不存在于任何 `actor.id`；A 也查不到 B。
3. `action=not.exists` → 422；`action=auth.login` → 仅登录事件；`action=AUTH.LOGIN` → 422（区分大小写）。
4. `from > to` → 422；`from` 无时区 → 422。
5. 篡改 cursor、跨用户复用、伪造过期 `e` → 400 `INVALID_CURSOR`。
6. `limit=201` → 422；`limit=1` 翻页两次无重复、无遗漏；末页 `has_more=false` 且 `next_cursor=null`。
7. 未知 query `foo=1` → 400 `UNKNOWN_QUERY_PARAM`。
8. 插入 `source=NULL` 的事件 → 响应 `source` 字段存在且为 `null`。

**API-066**

1. admin 200；user 404；匿名 401。
2. 响应 JSON 递归键集合与 `{target_type,target_id,metadata,ip_hash,request_id,actor_id,amount,security_code}` 交集为空。
3. 插入 3 个用户各 2 条事件 + 2 条 `auth.login_failed`：日桶 `events=8`、`actors=3`、`failures=2`。
4. 上海日桶：插入上海 `2026-12-17 00:30` 与 `2026-12-17 23:30` 两条，`bucket_start` 均为 `2026-12-16T16:00:00Z`；插入 `2026-12-18 00:30` 落到下一桶。
5. `bucket=hour` 且区间 8 天 → 422；`limit` 默认 50（插入 60 桶，首屏 50 + `has_more=true`）。
6. 聚合游标翻页：按 `(bucket_start DESC, action ASC, source ASC)` 无重复/无遗漏；`source=NULL` 与 `source='api'` 排序稳定。
7. 读取后新增一条 `audit.admin_read`，`meta` 不含返回内容；写审计失败注入 → 请求失败，不返回数据。
8. JWT 里的 admin 已被降权（DB 改为 user）→ 404。
9. 请求带 `actor_id=` query → 400 `UNKNOWN_QUERY_PARAM`（明确不支持）。

**不可篡改 / purge**

1. app DSN：`UPDATE platform.audit_log SET action='x'` → 异常；`DELETE` → 异常。
2. owner DSN：插入 91 天前普通事件与 91 天前 `account.delete`；`purge-audit --dry-run` 只打印不删；实跑后普通事件删除、`account.delete` 保留。
3. `--batch-size 2` 时循环多批，最终删净可删行；重复执行幂等。
4. 90 天边界：`at = now()-90d` 不被删（严格 `<`）。

### 8.4 性能

| 场景 | 目标 | 方法 |
|---|---|---|
| 审计列表（单用户 10 万行，action 过滤） | p95 ≤100ms | `EXPLAIN (ANALYZE)` 必须走 `ix_audit_actor_at_id` |
| admin 聚合（全库 100 万行，24h/按天） | p95 ≤300ms | 时间范围先收窄；`(at,id)` 索引；桶数受 `limit` 限制 |
| purge（单批 5000） | 单批 ≤2s | `ix_audit_purgeable`；批间 sleep 可配 |

### 8.5 金标 / 独立 oracle

- 时间桶必须使用与实现相同的 SQL 表达式独立计算：

```sql
SELECT
  date_trunc('day', at AT TIME ZONE 'Asia/Shanghai') AT TIME ZONE 'Asia/Shanghai' AS bucket_start,
  action,
  coalesce(source, '') AS source_key,
  count(*) AS events,
  count(DISTINCT actor_id) AS actors,
  count(*) FILTER (WHERE action = 'auth.login_failed') AS failures,
  min(at) AS first_at,
  max(at) AS last_at
FROM platform.audit_log
WHERE at >= :from AND at < :to
GROUP BY 1, 2, 3
ORDER BY 1 DESC, 2 ASC, 3 ASC;
```

- 列表过滤边界：独立用 SQL 算 `[from,to)` 行数，与接口 `events` 对拍。
- 可见性：独立插入两用户事件，断言接口只返回本人；不依赖接口输出回填期望。
- 独立实现不得复用生产仓储/服务代码。

### 8.6 对 D-04 的依赖

**不依赖。** API-065/066、purge、不可篡改均可完整自动化验收；D-04 只影响姊妹文档的备份/演练端点。

---

## 9. 灰度、迁移、兼容与回滚

### 9.1 灰度

- 两个端点均为新增只读端点，无开关；合并即可用。
- 高流量风险由限流控制；审计表膨胀由 90 天 purge 控制。
- `purge-audit` 固定每月 1 日 03:00（Asia/Shanghai）低峰执行，参数 `--batch-size 5000 --sleep-ms 200`；正式前先 dry-run 并人工确认。

### 9.2 迁移

- 本次迁移为 `0031_audit_append_only`（仅审计部分）；姊妹文档的备份/队列统计另起 `0032`。
  1. 四条审计索引；
  2. `REVOKE UPDATE, DELETE, TRUNCATE ON platform.audit_log FROM stock_app`；
  3. append-only 触发器；
  4. `platform.schema_version` 更新。
- expand-only、无数据回填；downgrade 恢复授权、删触发器与索引。
- 迁移执行者必须是 `stock_owner`（函数 owner 与触发器放行条件依赖它）。

### 9.3 兼容与旧版本退出

- 旧客户端不感知新端点，无兼容负担。
- 历史 `source='api'` 与 `NULL` 永久保留；读路径原样展示，不回填。
- 历史 `request_id=NULL` 不回填（D-AUD-04）；新写入保证非空。
- 旧 `/jobs` 游标与本设计无关；旧端点缺 `has_more` 作为历史例外登记，不回改。
- 动作注册表允许"未知历史 action 可读"，因此新增注册不会让旧事件消失。
- 旧代码里直接读 `request.headers["x-request-id"]` 的审计调用点会被本任务统一替换；替换前 `null` 行保留原样。

### 9.4 回滚

- 代码回滚：删除 `routers/audit.py` 注册与 DTO，端点消失；不影响写入侧。
- 迁移回滚：删索引、删触发器、恢复 `stock_app` 的 UPDATE/DELETE 授权（仅回滚场景，正常状态不应恢复）。
- 数据回滚：审计只增不改；purge 删除不可逆，回滚只能从备份恢复（依赖姊妹文档的备份能力）。

---

## 10. 文档同步、决策状态与明确 SKIP

### 10.1 文档同步清单

| 文档 | 改动 |
|---|---|
| `docs/architecture/v2/API-Catalog.md` | §2.4 补 API-066；§0.4 补"响应 UTC、bucket 按 Asia/Shanghai"；`source` 改为 `api|NULL`；§6 夹具名改为实际夹具 |
| `docs/DEV-PLAN-v2.md` | Period3-05 进度 |
| `docs/architecture/v2/Reliability.md` | 审计保留期 90 天与 purge 告警口径 |
| `AGENTS.md` | `audit_actions`、系统表 append-only、`current_request_id()` 约定 |
| `README.md` | 顶级路由 `/audit` 与全局导航入口说明（前端任务负责） |
| `frontend/AGENTS.md`、`frontend/apps/web/AGENTS.md` | `/audit` 页面边界与轻量化约定（前端任务负责，本次不改） |
| `docs/DATABASE.md` | 迁移 `0031_audit_append_only` 中的审计索引、append-only 授权/触发器 |
| `backend/tests/contract/test_openapi_contract.py` | operation 数 102→104 |

### 10.2 决策状态（全部已关闭，无待决策）

用户已于 2026-12-17 对 D-AUD-01~06 全部拍板并按下表执行；下表只记录决定与落地位置，不再作为待决策。

| ID | 决定 | 落地位置 |
|---|---|---|
| D-AUD-01 | 采用 `REVOKE UPDATE/DELETE/TRUNCATE` + owner 例外触发器；本期不引入独立 `stock_audit_writer` 角色 | §6.2、§7.4、§9.2 |
| D-AUD-02 | 90 天到期硬删，不归档 | §3.4、§10.3 |
| D-AUD-03 | 每月 1 日 03:00（Asia/Shanghai）低峰执行；`--batch-size 5000`、批间 sleep 200ms；正式前先 dry-run | §3.4、§9.1 |
| D-AUD-04 | 旧行 `request_id=NULL` 不回填 | §3.1、§9.3 |
| D-AUD-05 | 登录失败审计写失败时 fail-closed（返回失败，不静默放过） | §3.1、§4.2、§6.4 |
| D-AUD-06 | 前端新增独立顶层 `/audit` 本人审计页；仅全局导航一个入口；前端不做 admin 聚合页；轻量化、服务端分页、无导出/图表/新状态库 | §1.2、§1.3、§5.4、§10.1 |

### 10.3 明确 SKIP

| 项 | 原因 |
|---|---|
| 前端 admin 聚合页 | API-066 仍为 API-only，后续另评（D-AUD-06） |
| 审计冷归档 / SIEM 对接 | 用户已决定 90 天硬删，不归档（D-AUD-02） |
| 管理员按用户代查审计 | 用户已拍板不做；排障另开 `include_actor_filter` 评审 |
| `login_attempt` 并入审计 | 改为新增 `auth.login_failed`，不混表 |
| 审计读取的性能预聚合 | 先靠索引，达到瓶颈再做 |
| 旧端点补 `has_more` | 历史例外，不回改 |

---

## 11. 评审关闭对照表（3B / 6M / 13m）

### 11.1 Blockers（3）

| ID | 评审问题 | 关闭方式 | 位置 |
|---|---|---|---|
| B1 | 时间口径不一致：示例用 `+08:00`，day/hour 未定义时区，跨时区会错桶 | 响应统一 UTC；day/hour 固定按 `Asia/Shanghai` 切桶；SQL 与 oracle 使用同一表达式；所有示例改 UTC；新增 A7 固定夹具 | §3.5、§5.1、§5.2、§8.3、§8.5 |
| B2 | 契约不一致：API-066 `limit` 默认 100（Catalog 50），且缺 `has_more` | `limit=50`、1~200；两个端点强制返回 `has_more`；旧端点登记为历史例外 | §3.5、§5.1、§5.2、§5.3 |
| B3 | 审计可篡改：`stock_app` 拥有 `UPDATE/DELETE`，审计并非 append-only | 迁移 revoke `UPDATE/DELETE/TRUNCATE` + owner 例外触发器；补 app/owner 双连接测试；D-AUD-01 已拍板不引入独立角色 | §6.2、§7.4、§8.3、§9.2 |

### 11.2 Majors（6）

| ID | 评审问题 | 关闭方式 | 位置 |
|---|---|---|---|
| M1 | API-066 聚合游标不可编码：无稳定 tiebreak、无 payload 定义 | 定义 `{u,f,b,a,s,e}` payload；排序与谓词统一 `coalesce(source,'')`；复用 `cursor.py`；补翻页无重复/无遗漏用例 | §3.5、§5.2、§8.3 |
| M2 | A1 不可失败；`request_id` 取请求头而非中间件，审计常为空 | A1 改为"不带 X-Request-ID 登录 → 审计 request_id 非空且等于响应头"；中间件写入 `request.state` + `current_request_id()`；所有调用点替换 | §1.4、§4.2、§8.3 |
| M3 | 未登记 `OPERATION_META` / `UNAUTHENTICATED_MATRIX`，gate-tenant/契约测试会红 | 给出两条 `OPERATION_META` 草案、两条 UNAUTH 登记、`/audit-logs` 列表隔离登记；operation 数 102→104 | §8.2 |
| M4 | 动作注册表不全（缺 `auth.email_code.send`、`trade.revision.*` 等） | 按实测精确登记 22 个业务动作 + 3 个 admin 规则动作 + 2 个新动作 = 27；未注册过滤 → 422；历史未知 action 可读 | §7.3、§2.1 |
| M5 | 保留/purge 不安全：未排除 `account.delete`，无 dry-run/批大小/测试 | 90 天 + 月度 purge；SQL 排除 `account.delete`；`--dry-run`、`--batch-size`、幂等与边界测试；purge 专用部分索引 | §3.4、§7.2、§8.3、§9.1 |
| M6 | `source` 事实错误："统一 api" 不成立，NULL 语义未定义 | 更正为 9 个调用点/5 个调用族未传 source；响应枚举 `api|NULL`；`null` 显式返回；过滤不提供 NULL 值 | §2.1、§3.1、§5.1、§5.2 |

### 11.3 Minors（13）

| # | 评审问题 | 处理 | 理由 |
|---:|---|---|---|
| 1 | API-065 原错误码列 `FORBIDDEN` 但无自然路径 | 已从契约移除 | 不为不存在的越权路径造测试；未来"代查"参数另评 |
| 2 | `target` 空对象还是 null 未定义 | 明确为 `null` | 避免前端判空分支不一致 |
| 3 | `actor` 是否可为 null | 本人视图恒为对象；admin 不返回 actor | 本人视图 actor 恒等于当前用户 |
| 4 | `metadata` 旧行可能含未脱敏键 | 读时二次 `redact()` | 防御历史数据 |
| 5 | `ip_hash` 为空 | 显式 `null`，不填 0/空串 | 不可用即 null |
| 6 | `request_id` 历史为空 | 显式 `null`；新写入保证非空 | 见 M2 |
| 7 | `source` 为 NULL 时字段缺失 | 字段必在，值为 `null` | 契约稳定 |
| 8 | API-066 `limit` 默认 100 | 改为 50 | 对齐 Catalog §0.4 |
| 9 | `bucket=hour` 无区间上限 | 区间 >7 天 → 422 | 防大范围聚合拖垮 DB |
| 10 | `from/to` 默认值未定义 | API-066 默认 `now-24h`/`now`；API-065 无默认 | 明确行为 |
| 11 | `summary.top_actions` 无排序/数量 | `events DESC, action ASC` 取前 5 | 结果可复现 |
| 12 | `failures` 定义模糊 | 仅统计 `auth.login_failed` | 与 D-08 落地一致 |
| 13 | 空结果返回 404 还是 200 | 200 + `items=[]` + `has_more=false` | 列表语义 |

以下为**不修**项及理由：

- **`target_type` 单独索引**：选择度低，先用 `actor/action` 收窄；等慢查询证据再建。
- **旧端点补 `has_more`**：会改变既有契约与前端类型，列为历史例外，不在本任务扩大范围。
- **`web/pat/admin` source 落地**：用户已决定维持 `api|NULL`；等真正区分凭证来源时再迁移。

### 11.4 已关闭的用户决策（不再作为待决策）

| ID | 用户决定 | 落地位置 |
|---|---|---|
| D-03 | 审计保留 90 天；月度 `purge-audit`；`account.delete` 永久保留 | §3.4、§7.2、§8.3、§9.1 |
| D-06 | `source` 继续 `api` 或 `NULL`；不回填历史值 | §2.1、§3.1、§5.1、§5.2 |
| D-08 | 登录失败写 `auth.login_failed`（actor=null、IP 哈希） | §3.1、§5.2、§7.3、§8.3 |
| D-12 | 本期不支持审计聚合按 actor 过滤 | §3.2、§5.2、§8.3 |
| D-AUD-01 | `REVOKE UPDATE/DELETE/TRUNCATE` + owner 例外触发器；不引入独立 `stock_audit_writer` | §6.2、§7.4、§9.2 |
| D-AUD-02 | 90 天到期硬删，不归档 | §3.4、§10.3 |
| D-AUD-03 | 每月 1 日 03:00（Asia/Shanghai）；批大小 5000、批间 sleep 200ms；先 dry-run | §3.4、§9.1 |
| D-AUD-04 | 旧行 `request_id=NULL` 不回填 | §3.1、§9.3 |
| D-AUD-05 | 登录失败审计写失败时 fail-closed | §3.1、§4.2、§6.4 |
| D-AUD-06 | 前端独立顶层 `/audit` 本人审计页；仅本人页、轻量化、无前端 admin 聚合页 | §1.2、§1.3、§5.4、§10.1 |

---

## 附录 A：现状取证命令

```bash
# 审计表结构与授权
psql "$OWNER_DSN" -c '\d+ platform.audit_log'
psql "$OWNER_DSN" -c "select grantee, privilege_type from information_schema.role_table_grants where table_schema='platform' and table_name='audit_log' order by 1,2;"

# 现有审计动作分布（只读）
psql "$OWNER_DSN" -c "select action, source, count(*) from platform.audit_log group by 1,2 order by 3 desc;"

# AST 清点 action/source/request_id（仓库根执行）
python3 - <<'PY'
import ast, pathlib
for p in pathlib.Path('backend').rglob('*.py'):
    if '/tests/' in str(p): continue
    try: tree = ast.parse(p.read_text())
    except Exception: continue
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            name = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else '')
            if name not in ('record', 'audit_record'): continue
            kws = {k.arg: k.value for k in n.keywords}
            a = kws.get('action')
            if isinstance(a, ast.Constant) and isinstance(a.value, str):
                print(f"{a.value:28} source={'yes' if 'source' in kws else 'MISSING'} {p}:{n.lineno}")
PY

# 验证 app 角色可篡改（修订前应为可 UPDATE；修订后应报错）
psql "$APP_DSN" -c "update platform.audit_log set action=action where id=(select min(id) from platform.audit_log);"

# 现有端点
curl -s localhost:8000/api/v1/openapi.json | jq '.paths | keys[]' | grep -E 'audit'
```

## 附录 B：关键代码锚点

| 主题 | 路径 |
|---|---|
| 审计写入与脱敏 | `backend/packages/platform/src/stock_platform/audit.py` |
| 审计模型 | `backend/packages/platform/src/stock_platform/models.py` L285-304 |
| 审计建表/索引/授权 | `backend/migrations/versions/0001_phase1_schema.py` L63-73、L163-185 |
| RLS allowlist 与理由 | `backend/migrations/versions/0002_platform_tenant_rls.py` L20-33；`scripts/ci/gate_rls_coverage.py` |
| 租户上下文与鉴权守卫 | `backend/packages/platform/src/stock_platform/tenant.py`；`backend/services/api/src/stock_api/deps.py` |
| request_id 中间件/contextvar | `backend/services/api/src/stock_api/middlewares.py` L42-46；`backend/packages/platform/src/stock_platform/obs.py` L20/L65-70 |
| 严格 query 校验 | `backend/services/api/src/stock_api/routing.py` |
| 游标编解码 | `backend/packages/platform/src/stock_platform/cursor.py` |
| 契约元数据 | `backend/services/api/src/stock_api/openapi_meta.py` `OPERATION_META` L380+ |
| 未认证/隔离矩阵 | `backend/tests/isolation/test_isolation_matrix.py` L303/L350/L425/L450 |
| 门禁 | `scripts/ci/gate_tenant_coverage.py`；`backend/tests/contract/test_openapi_contract.py` |
| 测试夹具 | `backend/tests/conftest.py` L249-299 |
| purge CLI 范式 | `backend/services/api/src/stock_api/cli.py` `_purge_email_codes` L1998+ |
