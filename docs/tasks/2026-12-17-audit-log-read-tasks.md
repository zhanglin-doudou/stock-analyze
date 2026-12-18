# 审计读取（API-065/066）实施任务拆分

> 状态：已决策，待排期（任务拆分，不含实现；不写工时承诺）
>
> 设计依据：[审计读取开发设计（评审修订版）](../architecture/2026-12-17-audit-log-read-design.md)。本文中的章节号均指该设计文档。
>
> 范围：迁移与权限、审计写入补齐、API-065/066、`purge-audit`、契约/门禁同步、测试与验收、前端本人审计页 `/audit`。管理端 API-067~070 的任务另见其设计文档，不在本文范围。

---

## 1. 总表

> 阶段：P0 = 本期必须完成；P1 = 同批交付但可在 P0 端点之后；P2 = 后续（本期无）。
> 执行：串行 = 必须等待前置任务完成；并行 = 可与同阶段任务同时进行。

| ID | 任务 | 范围 | 依赖 | 产出 | 验收 | 负责角色 | 阶段/优先级 | 执行 |
|---|---|---|---|---|---|---|---|---|
| T-AUD-01 | 迁移与审计表权限 | `platform.audit_log` 四条索引；`REVOKE UPDATE/DELETE/TRUNCATE`；append-only 触发器；`schema_version` 更新 | 设计 §7.2/§7.4/§9.2（D-AUD-01 已定） | 迁移 `0031_audit_append_only` + downgrade | app DSN UPDATE/DELETE 被拒；owner 可 purge；迁移可回滚；`make test-isolation` 绿 | 后端开发工程师 | P0 | 串行（先于 T-AUD-06 实跑；可与 02/03 并行） |
| T-AUD-02 | 审计写入补齐 | `request_id` 统一取中间件 contextvar；`source` 事实收口（保留 `api/NULL`）；新增 `auth.login_failed`；写审计失败按 fail-closed | 设计 §4.2/§2.1/§3.1（D-AUD-05 已定）；可与 01/03 并行 | `obs.current_request_id()`、中间件 `request.state.request_id`、全部调用点替换、登录失败审计 | 不带 `X-Request-ID` 登录后审计行 `request_id` 非空且等于响应头；失败登录产生 `auth.login_failed`（actor=null、IP 哈希）；审计写失败时登录失败返回失败 | 后端开发工程师 | P0 | 并行 |
| T-AUD-03 | 动作注册表 | `stock_contracts/audit_actions.py`；22 个业务动作 + 3 个 `import_rule.*` + 2 个新动作 = 27 | 设计 §7.3；可与 01/02 并行 | 注册表常量 + 单元测试 | 注册表含 27 个精确值、无重复；22 个业务动作全覆盖；未注册过滤值 → 422 | 后端开发工程师 | P0 | 并行 |
| T-AUD-04 | 仓储与 API-065 | `AuditLogRepository.list_for_actor`；`GET /audit-logs`；DTO；限流 | 02、03；设计 §4.3/§5.1 | 路由、仓储、schema | A1/A2/A5 通过；UTC、`has_more`、null `source` 正确；跨用户不可见 | 后端开发工程师 | P0 | 串行（依赖 02/03） |
| T-AUD-05 | 聚合与 API-066 | `aggregate_system`；上海切桶；聚合游标；`GET /admin/audit-logs`；读取留痕 | 02、03；设计 §3.5/§5.2/§4.3 | 聚合仓储、路由、DTO | A3/A4/A6/A7 通过；`limit=50`、`has_more`、游标翻页无重复；无明细键 | 后端开发工程师 | P0 | 可与 04 并行 |
| T-AUD-06 | `purge-audit` CLI（**已实现**） | 90 天保留；每月 1 日 03:00（Asia/Shanghai）；`--batch-size 5000`、`--sleep-ms 200`；排除 `account.delete`；dry-run、幂等；`FOR UPDATE SKIP LOCKED` 支持并发 | 01、03；设计 §3.4/§9.1（D-AUD-02/03 已定）；HITL H2 | `stock_api.cli purge-audit` / `make purge-audit` + `test_audit_purge.py` | 干跑不删；实跑删除 90 天前普通事件；`account.delete` 永久保留；分批幂等 | 后端开发工程师 | P1 | 已实现 |
| T-AUD-07 | 契约与门禁同步 | `OPERATION_META` 两条；`UNAUTHENTICATED_MATRIX` 两条；`LIST_ISOLATION_MATRIX` 一条；operation 数 102→104；OpenAPI 快照/SDK | 04、05；设计 §8.2；HITL H4 | 元数据、矩阵、`contracts/openapi.json`、前端 TS 类型、Catalog 草案 | `make api-check`、`gate_tenant_coverage`、`test_openapi_contract` 全绿 | 后端开发工程师 | P0 | 串行（依赖 04/05） |
| T-AUD-08 | 自动化测试与门禁 | 单元/API/隔离/purge/契约/性能用例；真库 RLS 与 app/owner 双连接 | 04、05、07；设计 §8.1~§8.5 | 测试文件与夹具 | A1~A9 全部有对应用例；无 SKIP（admin 聚合页除外）；性能达标 | 测试工程师 | P0 | 串行（依赖 04/05/07） |
| T-AUD-09 | 功能验收与取证 | 真实登录/建 PAT/翻页/越权/UTC 切桶/purge dry-run；记录证据 | 08；设计 §1.4/§8；HITL H3 | 验收记录（请求/响应/DB 行/门禁输出） | A1~A9 逐条通过；A1 金标由人工签署 | 测试工程师 + 技术负责人签署 | P0 | 串行（依赖 08） |
| T-AUD-10 | 前端本人审计页 `/audit` | 独立顶层语义路由 + 全局导航一个入口；本人审计列表、过滤、服务端游标分页、空态；复用现有表格/筛选/分页组件；不引入新状态库/图表/导出；README + 两份前端 AGENTS 文档同步 | 04（API-065）、07（类型/SDK）；排在 API-065 之后；设计 §5.4 | 页面、路由、导航入口、文档改动 | A10：`/audit` 可直达且有导航入口；请求带 `limit/cursor`；无 admin 页/导出/图表/新状态库；README 与 `frontend/AGENTS.md`、`frontend/apps/web/AGENTS.md` 已更新 | 前端开发工程师 | P0 | 串行（依赖 04/07） |
| T-AUD-11 | 文档同步与发布检查 | Catalog §2.4/§0.4/§6、DEV-PLAN、Reliability、DATABASE、AGENTS；核对 T-AUD-10 产出的 README/前端 AGENTS | 09、10；HITL H6 | 文档改动清单与发布检查记录 | 文档与实现一致；无过期表述；合并批准 | 后端开发工程师 + 技术负责人 | P1 | 串行（依赖 09/10） |

---

## 2. 任务详情

### T-AUD-01 迁移与审计表权限

**范围**

- `platform.audit_log` 增加：
  - `ix_audit_actor_at_id (actor_id, at DESC, id DESC)`
  - `ix_audit_action_at_id (action, at DESC, id DESC)`
  - `ix_audit_at_id (at DESC, id DESC)`
  - `ix_audit_purgeable (at, id) WHERE action <> 'account.delete'`
- `REVOKE UPDATE, DELETE, TRUNCATE ON platform.audit_log FROM stock_app`。
- `platform.audit_log_append_only()` 触发器（owner 例外）。
- 审计部分已落地为 `0031_audit_append_only`；姊妹文档的 `backup_run` 扩展、`ops_queue_stats()` 后续另起 `0032`；更新 `schema_version`。

**验收**

- app DSN 执行 `UPDATE/DELETE` 抛异常；owner DSN 可执行 purge。
- `make test-isolation`、`gate_rls_coverage` 不受影响（`audit_log` 仍无 RLS，allowlist 理由不变）。
- downgrade 能恢复授权、删触发器与索引。

**HITL**：H1 确认迁移实现符合已拍板方案（D-AUD-01：revoke + owner 例外触发器，不引入独立角色）。

### T-AUD-02 审计写入补齐

**范围**

- 中间件写 `request.state.request_id`；`obs.current_request_id()` 把 `"-"` 归一为 `None`。
- 替换全部审计调用点的 `request.headers.get("x-request-id")`（设计 §2.1 的清单）。
- `source` 保持 `api` 或 `NULL`，不新增 `web/pat/admin`。
- 登录失败写 `auth.login_failed`：`actor_id=None`、`target_type="email"`、`target_id=sha256(email)`、`meta={"reason":"bad_credentials"}`、`ip_hash`、`source="api"`。
- 与登录响应同事务；审计写失败按 fail-closed 返回失败（D-AUD-05），并保证错误响应不泄露邮箱。

**验收**

- 不带 `X-Request-ID` 登录：审计行 `request_id` 非空且等于登录响应头。
- 错误密码：新增 `auth.login_failed`，不泄露明文邮箱；成功登录不写失败事件。
- 审计写入被注入失败时，登录失败请求返回失败且不静默放过。
- 现有审计写入测试不回归。

**HITL**：H7 确认 fail-closed 行为与错误响应。

### T-AUD-03 动作注册表

**范围**

- `stock_contracts/audit_actions.py`：27 个精确值（22 业务 + 3 `import_rule.*` + `auth.login_failed` + `audit.admin_read`）。
- 写入侧非 prod 警告；读取侧未注册过滤值 → 422。

**验收**

- 单元测试断言集合与设计 §7.3 完全一致。
- 历史未知 action 仍可被读出（不过滤时）。

### T-AUD-04 仓储与 API-065

**范围**

- `AuditLogRepository.list_for_actor(session, actor_id, filters, cursor)`；显式 `actor_id` 过滤。
- `GET /api/v1/audit-logs`：UTC、`limit` 50、`has_more`、游标绑定 `{u,f,t,i,e}`、metadata 二次脱敏、限流。
- `operation_id="listAuditLogs"`。

**验收**：设计 A1/A2/A5；空结果 200；`source=null` 显式返回。

### T-AUD-05 聚合与 API-066

**范围**

- `aggregate_system`：`date_trunc('day'|'hour', at AT TIME ZONE 'Asia/Shanghai') AT TIME ZONE 'Asia/Shanghai'`。
- 聚合游标 `{u,f,b,a,s,e}`；排序 `bucket_start DESC, action ASC, coalesce(source,'') ASC`。
- `GET /api/v1/admin/audit-logs`：`limit` 50、`has_more`、`failures` 只计 `auth.login_failed`、`top_actions` 前 5、读取写 `audit.admin_read`（同事务）。
- `operation_id="adminListAuditLogs"`。

**验收**：设计 A3/A4/A6/A7；不支持 `actor_id` 过滤（未知参数 400）。

### T-AUD-06 `purge-audit`（已实现）

**命令**

```bash
uv run python -m stock_api.cli purge-audit --dry-run   # 先干跑，人工确认（H2）
uv run python -m stock_api.cli purge-audit --days 90 --batch-size 5000 --sleep-ms 200
# 或：make purge-audit ARGS='--dry-run'
```

**范围**

- `stock_api.cli purge-audit --days 90 --batch-size 5000 --sleep-ms 200 [--dry-run]`；默认每月 1 日 03:00（Asia/Shanghai）执行。
- owner 连接；排除 `account.delete`；按 `(at,id)` 分批；子查询带 `FOR UPDATE SKIP LOCKED`，支持并发执行。
- 每批独立事务，批间 sleep；`OperationalError` 最多重试 3 次（1s/2s 退避）。
- 输出 `scan/deleted/skipped_account_delete/remaining/batches`；正式执行前必须先 dry-run 并人工确认（H2）；不归档（D-AUD-02）。

**验收**：`backend/tests/integration/test_audit_purge.py` 覆盖 90 天严格边界、`account.delete` 永久保留、dry-run 不删、多批/幂等、并发双跑、故障重试；首次实跑前必须 dry-run 并人工确认（H2）。

### T-AUD-07 契约与门禁同步

**范围**

- `OPERATION_META` 两条（设计 §8.2 草案）。
- `UNAUTHENTICATED_MATRIX` 两条；`LIST_ISOLATION_MATRIX` 一条。
- `test_openapi_contract.py` operation 数 102→104。
- `make api-snapshot`、`make sdk`；Catalog §2.4/§0.4/§6 草案经评审后落正文。

**验收**：`make api-check`、`gate_tenant_coverage`、`test_openapi_contract` 全绿。

### T-AUD-08 自动化测试与门禁

**范围**

- 单元：游标、切桶、注册表。
- API：A1~A8 对应用例、UTC、`has_more`、翻页、越权。
- 隔离：audit_log 无 RLS 下的显式过滤；app/owner 双连接不可篡改。
- purge：dry-run、边界、批大小、`account.delete` 保留。
- 性能：10 万/100 万行 EXPLAIN 与 p95。

**验收**：无 SKIP（admin 聚合页除外）；失败用例必须定位到实现或设计缺口。

### T-AUD-09 功能验收与取证

**范围**

- 真实环境登录、建 PAT、查审计、翻页、越权、UTC 切桶、purge dry-run。
- 记录 API 请求/响应、DB 行、门禁输出。
- A1 金标（request_id 对齐）由技术负责人签署。

**验收**：设计 §1.4 的 A1~A9 逐条有证据。

### T-AUD-10 前端本人审计页 `/audit`

**范围**

- 新增独立顶层语义路由 `/audit`，不在 Settings/Dashboard 内嵌，不作为标签；只在全局导航加一个入口。
- 本人审计列表：`action`/`target_type`/时间过滤、服务端游标分页（`limit`/`cursor`/`has_more`）、空态/加载态/错误态。
- 复用现有表格/筛选/分页组件；不引入新状态库、图表、导出；前端不做 admin 聚合页。
- 只渲染后端字段；`source=null`、`request_id=null`、`ip_hash=null` 用占位符；时间按浏览器本地展示，不在前端计算桶或脱敏。
- 文档同步：根 `README.md`、`frontend/AGENTS.md`、`frontend/apps/web/AGENTS.md` 补充路由、导航入口与轻量化边界（由前端任务负责，本次不改这些文件）。

**依赖**：T-AUD-04（API-065）完成；T-AUD-07（SDK/类型）完成；排在 API-065 之后。

**验收**：设计 A10；`/audit` 可直达且导航可进入；分页请求携带 `limit/cursor`；无 admin 页/导出/图表/新状态库；三份文档已更新。

### T-AUD-11 文档同步与发布检查

**范围**：设计 §10.1 的文档清单；Catalog 正文、DEV-PLAN、Reliability、DATABASE、AGENTS、OpenAPI 快照与 SDK。

**验收**：文档与实现一致；合并批准（H6）。

---

## 3. 并行与串行关系

```text
T-AUD-01 ─┐
T-AUD-02 ─┼─> T-AUD-04 ─┬─> T-AUD-07 ─> T-AUD-08 ─> T-AUD-09 ─> T-AUD-11
T-AUD-03 ─┘             ├─> T-AUD-10（API-065/类型就绪后）
          └─> T-AUD-05 ─┘
T-AUD-01 + T-AUD-03 ─> T-AUD-06（可与 04/05 并行）
```

- **必须串行**：T-AUD-04/05 依赖 02/03；T-AUD-07 依赖 04/05；T-AUD-08 依赖 07；T-AUD-09 依赖 08；T-AUD-10 依赖 04/07；T-AUD-11 依赖 09/10。
- **可并行**：01、02、03 三条互不阻塞；04 与 05 可并行；06 可与 04/05 并行。
- **前后端并行**：T-AUD-10 可在 T-AUD-04/07 完成后与 T-AUD-08/09 并行，不阻塞后端验收。

---

## 4. HITL 签署点

| ID | 时点 | 需要谁签 | 签什么 |
|---|---|---|---|
| H1 | T-AUD-01 开始前 | 技术负责人 | 确认实现符合 D-AUD-01 已定方案（revoke + owner 例外触发器，不引入独立角色） |
| H2 | T-AUD-06 首次实跑前 | 技术负责人/运维 | 确认 dry-run 结果；执行窗口为每月 1 日 03:00（Asia/Shanghai），参数 5000/200ms（D-AUD-02/03 已定） |
| H3 | T-AUD-09 完成时 | 技术负责人 | A1 金标与 A1~A9 验收结论 |
| H4 | T-AUD-07 改 Catalog/OpenAPI 前 | 技术负责人 | 契约正文改动与快照/SDK 同步 |
| H5 | T-AUD-10 完成时 | 技术负责人/产品 | `/audit` 路由、导航入口、轻量化边界与 README/前端 AGENTS 文档同步验收 |
| H6 | T-AUD-11 完成时 | 技术负责人 | 合并批准 |
| H7 | T-AUD-02 完成后 | 技术负责人 | 确认登录失败审计 fail-closed 行为与错误响应（D-AUD-05 已定） |

---

## 5. 外部依赖与约束

| 依赖 | 说明 |
|---|---|
| 测试数据库 | Docker 开发库 `127.0.0.1:5433`；owner/app 两种 DSN；`conftest.py` 清库守卫不变 |
| Catalog 正文修改 | 本任务只出草案；T-AUD-07 需 H4 后才能改 `docs/architecture/v2/API-Catalog.md` |
| OpenAPI/SDK | `make api-snapshot`、`make sdk` 需在端点合并前执行 |
| 前端 | T-AUD-10 为确定任务，依赖 T-AUD-04/07；前端文档（README、`frontend/AGENTS.md`、`frontend/apps/web/AGENTS.md`）由前端任务负责；后端验收不依赖前端完成 |
| D-04 备份脚本 | **无依赖**；审计读取与 purge 不涉及备份 |
| 历史数据 | 旧行 `request_id=NULL`、`source=NULL` 按原样展示，不回填（D-AUD-04） |

---

## 6. 与设计文档的对应关系

| 设计章节 | 任务 |
|---|---|
| §2.1 现状/§4.2 request_id | T-AUD-02 |
| §3.3 读取留痕 | T-AUD-05 |
| §3.4 保留/purge | T-AUD-06、T-AUD-08 |
| §3.5 时间/游标/分页 | T-AUD-04、T-AUD-05、T-AUD-08 |
| §5.1 API-065 | T-AUD-04 |
| §5.2 API-066 | T-AUD-05 |
| §5.4 前端路由/轻量化 | T-AUD-10 |
| §6.2/§7.4 不可篡改 | T-AUD-01、T-AUD-08 |
| §7.3 动作注册表 | T-AUD-03 |
| §8.2 门禁登记 | T-AUD-07 |
| §8.3 关键用例 | T-AUD-08、T-AUD-09 |
| §10 文档同步 | T-AUD-11 |

---

## 7. 决策记录（全部已关闭）

用户已于 2026-12-17 拍板，以下决策不再作为开放项；任务范围与验收按此固定。

| ID | 决定 | 影响任务 |
|---|---|---|
| D-AUD-01 | `REVOKE UPDATE/DELETE/TRUNCATE` + owner 例外触发器；不引入独立 `stock_audit_writer` 角色 | T-AUD-01、T-AUD-08 |
| D-AUD-02 | 90 天到期硬删，不归档 | T-AUD-06、T-AUD-08 |
| D-AUD-03 | 每月 1 日 03:00（Asia/Shanghai）；`--batch-size 5000`、`--sleep-ms 200`；正式前 dry-run | T-AUD-06、T-AUD-09 |
| D-AUD-04 | 旧行 `request_id=NULL` 不回填 | T-AUD-02、T-AUD-04 |
| D-AUD-05 | 登录失败审计写失败时 fail-closed | T-AUD-02、T-AUD-08 |
| D-AUD-06 | 前端独立顶层 `/audit` 本人审计页；仅本人页、轻量化、服务端分页、无导出/图表/新状态库；前端不做 admin 聚合页 | T-AUD-10、T-AUD-11 |

> 决策依据与完整口径见设计 §10.2、§11.4；如后续需要变更，必须先改设计并重新评审，不得在实现中静默偏离。
