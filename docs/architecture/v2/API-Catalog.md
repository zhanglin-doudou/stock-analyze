# 个人交易复盘平台 · API 目录（v2.0，可验收基线）

> 状态：已冻结待评审 ｜ 日期：2026-10-19 ｜ 需求基线：[PRD-v2.md](../../prd/PRD-v2.md)（28 条 FR：L1-L8 / A1-A4 / R1-R8 / D1-D8）
> 定位：**端点清单 + 验收判据的权威位置**；契约单源为 FastAPI 生成的 OpenAPI 3.1，快照提交 `openapi/openapi.json`。
> 骨架（不可改名）：nginx（TLS/静态 SPA/`/api` 反代，同源）+ FastAPI api（≥2 副本、无状态）+ worker（`platform.job` 队列、`FOR UPDATE SKIP LOCKED`）+ PostgreSQL 16（`ledger`/`review`/`platform` + RLS）。

## §0 总则

### 0.1 Base URL 与版本
- 生产 `https://{host}/api/v1`；nginx 同源反代，**无 CORS、无跨域 Cookie**。运维端点根路径：`/healthz`、`/readyz`、`/version`、`/metrics`；契约元数据：`/api/v1/openapi.json`、`/api/v1/errors`。
- URL 只承载 API major；破坏性变更升 `/api/v2`，v1 **保留 N-1 至少一个大版本**（≥90 天弃用窗口）；新增可选字段/端点/枚举值不升版本，客户端必须忽略未知字段。`definition_version`（口径 `MAJOR.MINOR`）与 API 版本正交。
### 0.2 认证（3 种，互斥）
| 方式 | 凭证形态 | 传递位置 | 有效期 | 适用 |
|---|---|---|---|---|
| 会话 access JWT | HS256（`sub/role/aud=web/jti`） | `Authorization: Bearer <jwt>` | 15min（`exp-iat=900`） | SPA |
| Refresh token | opaque，DB 存 SHA-256，**轮换 + 复用检测** | HttpOnly cookie `sa_refresh`（`SameSite=Lax`，prod `Secure`，`Path=/api/v1/auth`） | 30d 滑动 | 续期 |
| PAT | `pat_` + 43 字符，仅创建时返回一次，DB 存哈希 | `Authorization: Bearer pat_...` | 默认 90d，最长 365d | 脚本/CI |
- 同一请求只允许一种凭证，出现两种 → `401 MULTIPLE_CREDENTIALS`；所有 401 必须带 `WWW-Authenticate: Bearer realm="api"`。
- PAT scope `read`/`write`：read 仅可 `GET/HEAD`，写端点必须 write；PAT 继承用户角色。管理端点仅 `role=admin`，且 **admin 不可读交易明细**（`403 ADMIN_CANNOT_READ_TRADES`）。
- 越权统一：单资源跨用户 → **404**（不泄露存在性）；批量/混合参数接口混入他人 ID → **403** `FOREIGN_RESOURCE_IN_BATCH`，不回显他人字段。
### 0.3 请求头
- `Authorization` 受保护端点必填；`X-Request-Id`：UUIDv7/ULID，可选，缺失服务端生成，贯穿日志/审计/错误体。
- `Idempotency-Key`：16~128 可见字符，作用域 `(user_id,key)`，见 0.6；`If-Match`：PATCH/PUT 必填，值=资源 ETag `"<version>"`，不匹配 → 409 `VERSION_CONFLICT`。
- `If-None-Match`：条件 GET，命中 → 304 空 body；`Accept-Language`：`zh-CN`（默认）/`en-US`，仅影响 `user_message`/`conclusion` 文案；`Last-Event-ID`：SSE 续传（§5）。
- 响应侧：`ETag`、`X-RateLimit-Limit/Remaining/Reset`、`Retry-After`，见 0.8。
### 0.4 分页 / 过滤 / 排序 / 字段裁剪
- **游标分页**：`limit`（1~200，默认 50）+ `cursor`；响应 `{items[], next_cursor, has_more}`，`next_cursor=null` 结束；禁止 `offset`；游标绑定 `(user_id, 过滤/排序指纹)`，篡改/跨用户/超 24h → `400 INVALID_CURSOR`。
- **过滤**：白名单参数；未知参数 → `400 UNKNOWN_QUERY_PARAM`；区间半开 `[from,to)`。**排序**：`sort=field`/`-field` 白名单，非法 → `400 INVALID_SORT_FIELD`，追加 `id` 稳定 tiebreaker。
- **字段裁剪**：`fields=id,trade_date` 只返所列字段+恒返 `id`；未知字段 → `400 INVALID_FIELD_SELECTION`；敏感字段不可裁剪返回。总数仅 `include_total=true` 给近似 `total_estimate`。
### 0.5 统一错误模型（RFC 7807 + 扩展）
`Content-Type: application/problem+json`；字段 `type/title/status/detail/instance` + `code/user_message/what_to_do/retryable/request_id/errors[]`：
```json
{"type":"https://api.example.com/problems/v1/version-conflict","title":"Version conflict","status":409,"instance":"/api/v1/trades/trd_01J9Z6",
 "code":"VERSION_CONFLICT","user_message":"这条数据刚被改过。","what_to_do":"刷新后重新提交。","retryable":false,"request_id":"01J9Z6..."}
```
- 状态码语义：400 参数/游标/排序；401 未认证；403 权限/scope/admin 禁区；404 不存在或跨用户；409 状态/版本/幂等冲突；410 过期/已撤销；413/415 文件；422 语义校验；429 限流；500 未预期；503 依赖不可用。
- 200 级「降级码」（`SAMPLE_INSUFFICIENT`、`NAV_UNRELIABLE`、`IMPORT_MISSING_CASH_BALANCE`）不是失败：以 `sample_status/status/warnings[]` 表达，无错误体、无结论文案。
### 0.6 幂等
- **必需**（所有 202 异步写 + 改变资产的 POST）：同 key + 同 body → 重放首次响应（**同一 job_id/同一 body**，`Idempotency-Replayed: true`），副作用只发生一次；同 key 不同 body → `422 IDEMPOTENCY_KEY_REUSED`；首次仍在执行 → `409 IDEMPOTENCY_IN_PROGRESS`（附 `job_id`）。
- **支持**（PATCH/PUT/撤销/恢复/分享/建规则）：同 key 重放首次结果，不带 key 时按 HTTP 语义。**不适用**（`POST /tokens`、register/login、匿名分享）：token 明文只出现一次，超时用 `GET /tokens` 对齐。
- 存储 `platform.idempotency`（唯一索引 `(user_id,key)`），保留 24h，只缓存 2xx/409/422，5xx 不缓存。重复 DELETE → 204；重复 restore → 200 同状态；重复 revoke → 409 `IMPORT_ALREADY_REVOKED`。
- **自愈例外**：`GET /reconciliation`（API-026）首次调用会写入 `side=missing`、`source=system` 的补差流水，使断链闭合；该写入只发生一次（重复调用幂等）。客户端/网关不得假设该 GET 无副作用或长期缓存其响应。导入提交（API-011）也会在收尾自动跑一次对账：补差行归属该批次（`batch_id`），撤销批次时一并软删；其结果通过 API-013 的 `filled_count/fills[]` 暴露。缺口愈合后（被删原行恢复、缺失行随增量导入回链），对账会把已失效的陈旧补差行软删清理（移除该段补差行后前后行余额自洽即判定陈旧），而不是对它再补差。
### 0.7 异步任务模式
- 长任务返回 `202` + `Location: /api/v1/jobs/{id}` + `Retry-After: 1`，body 含 `job_id/type/status/links{self,events}`；轮询 `GET /jobs/{id}` 至终态取 `result_ref`，或订阅 SSE（§5）；SSE 是优化，轮询为兜底。
- 同类任务去重 `dedupe_key=hash(user_id,type,canonical_params)`：pending/running 已存在 → 返回同一 `job_id`（202 + `X-Job-Reused: true`）；参数不同且超并发 → `429 QUOTA_EXCEEDED`。
### 0.8 限流 / ETag / 格式 / 软删
- 限流按 `user_id` + PAT 双维度令牌桶（PG 原子计数）；响应 `X-RateLimit-Limit/Remaining/Reset`（epoch 秒）；超限 `429 RATE_LIMITED` + 正整数 `Retry-After`；登录失败 5 次/5min → `429 LOGIN_RATE_LIMITED`；背压异步写 `429 QUOTA_EXCEEDED` + `Retry-After: 60`。
- ETag `W/"<version>"`（列表含查询指纹），写响应返新 ETag；`If-Match` 不匹配 → 409 `VERSION_CONFLICT`（遵循 PRD FR-L4，不采用 412）。
- 格式：金额**定点字符串 2 位** `"1234.56"`；价格 6 位、数量 4 位；比率十进制小数；时间 ISO 8601 UTC；业务日 `YYYY-MM-DD`（Asia/Shanghai）；`blocked` 时 `value` **字段缺省**。软删默认过滤 `deleted_at NULL`，`include_deleted=true` 仅本人；注销物理级联删除，审计留事件元数据。

## §1 端点总表（161 个；API-089 预留不计数、API-042 移除不计数；API-090~095、API-055/096/097、API-098~106、API-107~111、API-077/078/112~121 均已实现；API-125~128 为 2026-12-13 报告设计登记；API-129 为 2026-12-15 报告生成进度 SSE；API-130 为 2026-12-18 报告分享回显；API-131/132/134/135/136 为 2026-12-18 认知策略 P0；API-137~145/151 为 2026-12-18 认知策略 P1 文档层；API-146~150/162 为 2026-12-19 认知策略 P1 抽取与规则；API-152~157 为 2026-12-19 认知策略 P1 评估；API-158~161 为 2026-12-19 认知策略 P1 画像与对比；API-163 为 2026-12-20 基准目录搜索；API-164 为 2026-12-23 逐笔上下文重建；Path 省略公共前缀 `/api/v1`，标注「根」者不在前缀下）
| API-ID | Method | Path | 用途 | FR | 认证/scope | 幂等 | 同步/异步 | 优先级 | 主要成功码 |
|---|---|---|---|---|---|---|---|---|---|
| API-001 | POST | `/auth/register` | 注册账号 | L2 | 公开 | 支持 | 同步 | P0 | 201 |
| API-002 | POST | `/auth/login` | 登录换取令牌 | L2 | 公开 | — | 同步 | P0 | 200 |
| API-003 | POST | `/auth/refresh` | 轮换刷新 access | L2 | 公开(refresh cookie) | — | 同步 | P0 | 200 |
| API-004 | POST | `/auth/logout` | 登出并撤销会话 + 清 refresh cookie | L2 | Bearer | 支持 | 同步 | P0 | 204 |
| API-005 | GET | `/auth/me` | 当前用户与角色（含昵称/最近登录） | L2/D1 | Bearer | — | 同步 | P0 | 200 |
| API-121 | PATCH | `/auth/me` | 更新本人昵称（空值清除） | L2/D1 | write | — | 同步 | P0 | 200 |
| API-006 | DELETE | `/account` | 注销并物理删除数据 | L2/L7 | write | 必需 | 同步 | P0 | 204 |
| API-117 | POST | `/auth/email-codes` | 发送注册/找回邮箱验证码 | L2 | 公开 | — | 同步 | P0 | 200 |
| API-118 | GET | `/auth/verification-policy` | 认证验证策略（注册/找回开关） | L2 | 公开 | — | 同步 | P0 | 200 |
| API-119 | POST | `/auth/password-reset` | 校验找回码并设置新密码 | L2 | 公开 | — | 同步 | P0 | 204 |
| API-007 | POST | `/tokens` | 创建 PAT（明文一次） | A1 | Bearer | 不适用 | 同步 | P0 | 201 |
| API-008 | GET | `/tokens` | PAT 列表（无明文） | A1 | read | — | 同步 | P0 | 200 |
| API-009 | DELETE | `/tokens/{token_id}` | 撤销 PAT | A1 | write | 幂等 | 同步 | P0 | 204 |
| API-010 | POST | `/imports/preview` | 导入预览（不落库） | L3 | write | 支持 | 同步 | P0 | 200 |
| API-011 | POST | `/imports` | 提交导入（commit） | L3 | write | 必需 | 异步 | P0 | 202 |
| API-012 | GET | `/imports` | 导入批次列表 | L3 | read | — | 同步 | P0 | 200 |
| API-013 | GET | `/imports/{batch_id}` | 批次详情、计数与系统补差 | L3 | read | — | 同步 | P0 | 200 |
| API-014 | GET | `/imports/{batch_id}/quarantine` | 隔离区行 | L5 | read | — | 同步 | P0 | 200 |
| API-015 | POST | `/imports/{batch_id}/revoke` | 撤销该批次 | L3 | write | 支持 | 同步 | P0 | 200 |
| API-016 | POST | `/imports/{batch_id}/reclassify` | 按新规则重跑分类 | L5 | write | 必需 | 异步 | P1 | 202 |
| API-017 | GET | `/trades` | 流水查询（游标/裁剪/ETag） | L8/L4 | read | — | 同步 | P0 | 200 |
| API-018 | PATCH | `/trades/{trade_id}` | 单行修正（If-Match） | L4 | write | 支持 | 同步 | P0 | 200 |
| API-019 | DELETE | `/trades/{trade_id}` | 软删单行 | L4 | write | 幂等 | 同步 | P1 | 204 |
| API-020 | POST | `/trades/{trade_id}/restore` | 恢复软删行 | L4 | write | 幂等 | 同步 | P1 | 200 |
| API-021 | GET | `/trades/{trade_id}/history` | 修改历史 | L4 | read | — | 同步 | P1 | 200 |
| API-022 | GET | `/summary-rules` | 摘要规则列表 | L5 | read | — | 同步 | P0 | 200 |
| API-023 | POST | `/summary-rules` | 新建摘要规则 | L5 | write | 支持 | 同步 | P0 | 201 |
| API-024 | PATCH | `/summary-rules/{rule_id}` | 修改规则 | L5 | write | 支持 | 同步 | P0 | 200 |
| API-025 | DELETE | `/summary-rules/{rule_id}` | 删除规则 | L5 | write | 幂等 | 同步 | P1 | 204 |
| API-026 | GET | `/reconciliation` | 对账、断链定位与自动补差 | L6 | read | — | 同步 | P0 | 200 |
| API-027 | GET | `/reconciliation/bridge` | 桥接恒等式校验 | R2 | read | — | 同步 | P0 | 200 |
| API-028 | POST | `/jobs/rebuild-rounds` | 重建回合与净值 | R2 | write | 必需 | 异步 | P0 | 202 |
| API-029 | GET | `/rounds` | 回合列表 | R1/R2 | read | — | 同步 | P0 | 200 |
| API-030 | GET | `/rounds/{round_id}` | 回合详情 | R2/D1 | read | — | 同步 | P0 | 200 |
| API-031 | GET | `/rounds/{round_id}/fills` | FIFO 配对明细 | R2 | read | — | 同步 | P0 | 200 |
| API-032 | GET | `/nav` | 净值序列与 TWR/MWR | R3 | read | — | 同步 | P0 | 200 |
| API-033 | GET | `/metrics` | 指标批量查询 | R5/R6/R8 | read | — | 同步 | P0 | 200 |
| API-034 | GET | `/metrics/{metric_id}/explain` | 三段式解释 | D3 | read | — | 同步 | P0 | 200 |
| API-035 | GET | `/metrics/{metric_id}/drilldown` | 指标下钻明细 | D3 | read | — | 同步 | P0 | 200 |
| API-036 | GET | `/attribution` | 五因子归因 | R7 | read | — | 同步 | P0 | 200 |
| API-037 | GET | `/trends` | 纵向趋势与口径断点 | D5 | read | — | 同步 | P1 | 200 |
| API-038 | POST | `/diagnostics/selection` | 选股能力诊断 | R4 | write | 必需 | 异步 | P0 | 202 |
| API-039 | POST | `/reports` | 生成报告（LLM 按 skill.md + 只读工具；type=monthly/annual） | D2 | write | 必需 | 异步 | P0 | 202 |
| API-040 | GET | `/reports` | 报告列表（type 必填；默认每 period 最新 2 份） | D2 | read | — | 同步 | P1 | 200 |
| API-041 | GET | `/reports/{report_id}` | 报告详情（元数据 + Markdown 正文 + turn_id） | D2 | read | — | 同步 | P0 | 200 |
| API-129 | GET | `/reports/{report_id}/events` | 报告生成进度 SSE（meta/step/progress/done/error） | D2 | read | — | 异步(SSE) | P1 | 200 |
| API-043 | POST | `/reports/{report_id}/shares` | 创建分享链接（一报告一活跃；已存在返回 200） | D8 | write | 支持 | 同步 | P1 | 201 |
| API-044 | GET | `/shares/{share_token}` | 匿名读取分享快照（Markdown；无 trace/账号信息） | D8 | 公开(能力 token) | — | 同步 | P1 | 200 |
| API-045 | DELETE | `/shares/{share_id}` | 撤销分享 | D8 | write | 幂等 | 同步 | P1 | 204 |
| API-130 | GET | `/reports/{report_id}/share` | 当前活跃分享链接（含完整 url，刷新回显） | D8 | read | — | 同步 | P1 | 200 |
| API-046 | POST | `/journal` | 新建交易日志 | D4 | write | 支持 | 同步 | P0 | 201 |
| API-047 | GET | `/journal` | 日志列表（可按回合） | D4 | read | — | 同步 | P0 | 200 |
| API-048 | PATCH | `/journal/{entry_id}` | 编辑日志 | D4 | write | 支持 | 同步 | P1 | 200 |
| API-049 | DELETE | `/journal/{entry_id}` | 删除日志 | D4 | write | 幂等 | 同步 | P1 | 204 |
| API-050 | GET | `/journal/prompts` | 卖出后待对照提示 | D4 | read | — | 同步 | P1 | 200 |
| API-051 | GET | `/journal/summary` | 季度兑现率/理由统计 | D4 | read | — | 同步 | P1 | 200 |
| API-052 | GET | `/alerts` | 行为规则触发记录 | D6 | read | — | 同步 | P1 | 200 |
| API-053 | POST | `/alerts/{alert_id}/ack` | 确认提醒 | D6 | write | 幂等 | 同步 | P1 | 200 |
| API-054 | GET | `/notifications` | 站内通知 | D8 | read | — | 同步 | P2 | 200 |
| API-055 | GET | `/settings` | 设置总览（五组偏好生效值 + `benchmark` 引用 + version/ETag；`llm` 组含模型目录；`benchmark_window`） | D1 | read | — | 同步 | P0 | 200 |
| API-096 | PATCH | `/settings` | 通用偏好局部更新（外观/账单旗标/行情时段/概念过滤/助手模型，If-Match CAS） | D1 | write | 支持 | 同步 | P0 | 200 |
| API-097 | POST | `/settings/trade-flags/rebuild` | 按生效阈值重建账单旗标（异步任务） | D1 | write | 必需 | 异步 | P1 | 202 |
| API-110 | POST | `/settings/reset-bill-data` | 重置本人账单数据（清空 ledger/review，不可撤销） | D1 | write | 必需 | 同步 | P1 | 200 |
| API-111 | GET | `/settings/trade-flags/status` | 账单旗标重建状态（需重建原因 + 各旗标计数） | D1 | read | — | 同步 | P1 | 200 |
| API-056 | PUT | `/settings/benchmark` | 设置用户收益基准（CAS/幂等/覆盖校验；`benchmark_source=user`；`benchmark_id=null` 恢复默认） | R5 | write | 幂等 | 同步 | P1 | 200 |
| API-057 | PUT | `/settings/privacy` | 隐私与 LLM 开关 | D6 | write | 幂等 | 同步 | P1 | 200 |
| API-058 | PUT | `/settings/behavior-rules` | 行为规则阈值 | D6 | write | 幂等 | 同步 | P1 | 200 |
| API-059 | POST | `/exports` | 创建全量导出 | L7 | write | 必需 | 异步 | P0 | 202 |
| API-060 | GET | `/exports/{export_id}/download` | 下载导出包 | L7 | read | — | 同步 | P0 | 200 |
| API-061 | GET | `/jobs` | 任务列表（含积压） | A3/D2 | read | — | 同步 | P1 | 200 |
| API-062 | GET | `/jobs/{job_id}` | 任务详情/进度 | R2 | read | — | 同步 | P0 | 200 |
| API-063 | GET | `/jobs/{job_id}/events` | SSE 进度流 | R2 | read | — | 流 | P0 | 200 |
| API-064 | POST | `/jobs/{job_id}/cancel` | 取消任务 | R2 | write | 幂等 | 同步 | P1 | 202 |
| API-065 | GET | `/audit-logs` | 本人审计 | A4 | read | — | 同步 | P0 | 200 |
| API-066 | GET | `/admin/audit-logs` | 系统级审计（无明细） | A4 | admin | — | 同步 | P1 | 200 |
| API-067 | GET | `/admin/system/status` | 队列积压/系统状态 | L1/A3 | admin | — | 同步 | P1 | 200 |
| API-068 | POST | `/admin/backups` | 触发全量备份 | L7 | admin | 必需 | 异步 | P1 | 202 |
| API-069 | GET | `/admin/backups` | 备份列表与校验 | L7 | admin | — | 同步 | P1 | 200 |
| API-070 | POST | `/admin/restore-drills` | 恢复演练 | L7 | admin | 必需 | 异步 | P1 | 202 |
| API-071 | GET | `/healthz`（根） | 存活探针 | L1 | 公开 | — | 同步 | P0 | 200 |
| API-072 | GET | `/readyz`（根） | 就绪探针（DB/迁移） | L1 | 公开 | — | 同步 | P0 | 200 |
| API-073 | GET | `/version`（根） | 版本信息 | L1/A2 | 公开 | — | 同步 | P0 | 200 |
| API-074 | GET | `/metrics`（根） | Prometheus 指标 | NFR-15 | 公开(内网) | — | 同步 | P1 | 200 |
| API-075 | GET | `/api/v1/openapi.json` | 契约快照 | A2 | 公开 | — | 同步 | P0 | 200 |
| API-076 | GET | `/api/v1/errors` | 机器可读错误码表 | A2 | 公开 | — | 同步 | P1 | 200 |
| API-077 | POST | `/chat/sessions` | 确保单会话存在（首次 201，已存在 200） | D7 | write | 支持 | 同步 | P1 | 201 |
| API-078 | POST | `/chat/sessions/{session_id}/messages` | 提问（语义理解 + 工具取数 + 可选 LLM 措辞；JSON/SSE 内容协商） | D7 | write | 支持 | 同步 | P1 | 200 |
| API-112 | GET | `/chat/conversation` | 单会话元数据 + 分页消息 | D7 | read | — | 同步 | P1 | 200 |
| API-113 | GET | `/chat/turns/{turn_id}/trace` | 单轮完整回放轨迹（理解/工具/LLM） | D7 | read | — | 同步 | P1 | 200 |
| API-114 | POST | `/chat/turns/{turn_id}/replay` | 回放（deterministic/llm/full） | D7 | write | — | 同步 | P1 | 200 |
| API-115 | DELETE | `/chat/conversation` | 用户删除单会话（硬删聊天+时间线） | D7 | write | 幂等 | 同步 | P1 | 204 |
| API-116 | GET | `/chat/turns/{turn_id}/events` | 单轮执行过程事件（after_seq 增量） | D7 | read | — | 同步 | P1 | 200 |
| API-120 | GET | `/chat/capabilities` | 能力目录（domains/intents/tools/limits/suggestions，能力发现与空态建议同源） | D7 | read | — | 同步 | P1 | 200 |
| API-122 | POST | `/chat/turns/{turn_id}/stop` | 停止在途对话（语义=暂停，可恢复；协作式取消 + turn 落库 paused，释放 CHAT_MAX_INFLIGHT 槽） | D7 | write | 幂等 | 同步 | P1 | 200 |
| API-123 | POST | `/chat/turns/{turn_id}/resume` | 从最近 checkpoint 继续暂停的对话（SSE；from_seq 去重） | D7 | write | — | 同步（流） | P1 | 200 |
| API-124 | POST | `/chat/turns/{turn_id}/clarify` | 提交澄清补充并恢复挂起的澄清节点（SSE；Command(resume)） | D7 | write | — | 同步（流） | P1 | 200 |
| API-079 | GET | `/metrics/{metric_id}` | 指标详情（单指标完整 MetricResult） | R5/R8/D1 | read | — | 同步 | P0 | 200 |
| API-080 | GET | `/trades/{trade_id}` | 流水详情（含血缘与版本） | L4/L8/D1 | read | — | 同步 | P0 | 200 |
| API-081 | GET | `/assets` | 每日资产快照列表（现金/持仓市值/成本/浮盈/日收益） | D1 | read | — | 同步 | P0 | 200 |
| API-082 | POST | `/assets/build` | 构建/增量更新资产表 | D1 | write | 必需 | 异步 | P0 | 202/200 |
| API-083 | POST | `/jobs/rebuild-period` | 按月一键编排（rounds→assets→nav→metrics） | R2/D1 | write | 必需 | 异步 | P0 | 202 |
| API-084 | GET | `/dashboard` | Dashboard 两板块聚合（资产概览 + 历史概览） | D1 | read | — | 同步 | P0 | 200 |
| API-085 | GET | `/assets/chart` | 资产三线 chart-ready（总资产/累积收益/基准基期=100 + 原始值表 + 资金划转点；`status=ok/degraded/empty`；`limit`=可绘制点数） | D1 | read | — | 同步 | P0 | 200 |
| API-086 | GET | `/metrics/catalog` | 18 个指标口径说明书（定义/方向/窗口/经验区间/版本） | D3/R8 | read | — | 同步 | P0 | 200 |
| API-087 | GET | `/sectors/overview` | 板块概览（行业三级/概念暴露+集中度+偏好；概念可按偏好过滤） | D1 | read | — | 同步 | P0 | 200 |
| API-088 | GET | `/sectors` | 板块目录树（行业多级/概念列表，供筛选与钻取） | D1 | read | — | 同步 | P1 | 200 |
| API-090 | PUT | `/trades/{trade_id}/reason` | 新增/更新买入/卖出理由（服务端按 dedupe_key 归并） | D4 | write | 支持 | 同步 | P0 | 201/200 |
| API-091 | DELETE | `/trades/{trade_id}/reason` | 删除理由（软删，幂等） | D4 | write | 幂等 | 同步 | P0 | 204 |
| API-092 | GET | `/rounds/insights` | 回合洞察列表（理由/前瞻/持有期分桶/抄底卖飞/20D 表现排序） | R1/R8 | read | — | 同步 | P0 | 200 |
| API-093 | GET | `/rounds/{round_id}/insights` | 单回合洞察详情（逐笔理由/5/10/20 日四口径） | R8 | read | — | 同步 | P1 | 200 |
| API-094 | POST | `/rounds/insights/refresh` | 补算/失效重算前瞻收益（手动/后续自动化同函数） | R8 | write | 必需 | 同步/异步 | P1 | 200/202 |
| API-095 | GET | `/dashboard/trade-flags` | 账单旗标月度聚合（最近 6/12/24 个完整月 × 旗标码 + 买卖笔数 + 单月收益，看板图表数据源） | R1 | read | — | 同步 | P1 | 200 |
| API-098 | PUT | `/imports/previews/{preview_id}/mapping` | 保存列对应并重跑类型分析（If-Match 乐观锁） | L3 | write | 支持 | 同步 | P0 | 200 |
| API-099 | PUT | `/imports/previews/{preview_id}/types` | 保存账单类型分类（全部确认后进入 ready） | L3 | write | 支持 | 同步 | P0 | 200 |
| API-100 | GET | `/imports/templates` | 本人字段模板列表（按表头签名） | L3 | read | — | 同步 | P1 | 200 |
| API-101 | DELETE | `/imports/templates/{template_id}` | 删除本人字段模板 | L3 | write | 幂等 | 同步 | P1 | 204 |
| API-102 | GET | `/admin/import-column-rules` | 管理员查看导入列规则（系统/用户覆盖） | L3 | admin | — | 同步 | P1 | 200 |
| API-103 | POST | `/admin/import-column-rules` | 管理员新建全局列规则 | L3 | admin | 支持 | 同步 | P1 | 201 |
| API-104 | PATCH | `/admin/import-column-rules/{rule_id}` | 管理员修改/禁用列规则（If-Match） | L3 | admin | 支持 | 同步 | P1 | 200 |
| API-105 | DELETE | `/admin/import-column-rules/{rule_id}` | 管理员删除自定义列规则（系统行禁止） | L3 | admin | 幂等 | 同步 | P1 | 204 |
| API-106 | GET | `/imports/previews/{preview_id}` | 刷新导入预览（映射/类型/就绪三阶段状态） | L3 | read | — | 同步 | P1 | 200 |
| API-107 | GET | `/trades/{trade_id}/oversell-revision` | 查询超卖卖出未配对数量与人工修订状态 | R2/D1 | read | — | 同步 | P1 | 200 |
| API-108 | PUT | `/trades/{trade_id}/oversell-revision` | 补录/覆盖超卖成本（可标打新），注入资金腿+买入腿并派发重算 | R2/D1 | write | 支持 | 同步 | P1 | 200 |
| API-109 | DELETE | `/trades/{trade_id}/oversell-revision` | 撤回超卖人工修订（软删注入行）并派发重算 | R2/D1 | write | 幂等 | 同步 | P1 | 200 |
| API-125 | GET | `/prompt-templates/{purpose}/{template_key}` | 取当前生效通用提示词模板（用户副本或默认；report 月/年报、persona 短评） | D2 | read | — | 同步 | P1 | 200 |
| API-126 | PUT | `/prompt-templates/{purpose}/{template_key}` | 保存通用提示词模板（`If-Match: content_hash` 乐观锁） | D2 | write | 支持 | 同步 | P1 | 200 |
| API-127 | POST | `/prompt-templates/{purpose}/{template_key}/revert` | 恢复默认通用提示词模板 | D2 | write | 幂等 | 同步 | P1 | 200 |
| API-128 | GET | `/reports/auto/status` | 自动报告调度状态（上次 tick/下次预计/最近 missed） | D2 | read | — | 同步 | P2 | 200 |
| API-131 | GET | `/holdings/daily` | 每日持仓（exposure 驱动按日分页 + 当前页 items + 全局 build 块） | D1 | read | — | 同步 | P0 | 200 |
| API-132 | GET | `/portfolio/exposure` | 组合暴露日序列（1 行/日；默认近 1 年、上限 5 年） | D1 | read | — | 同步 | P0 | 200 |
| API-134 | POST | `/holdings/rebuild` | 仅刷新持仓行业列（`scope=sector`；job `build_assets`） | D1 | write | 必需 | 异步 | P0 | 202 |
| API-135 | GET | `/trades/{trade_id}/context` | 单笔入场/退出上下文 + 场景 + feature_status/missing | R1/D1 | read | — | 同步 | P0 | 200 |
| API-136 | GET | `/trade-contexts` | 逐笔上下文列表（期间/证券/方向过滤；默认排除 orphan） | R1/D1 | read | — | 同步 | P0 | 200 |
| API-137 | GET | `/features` | 特征目录 + 12 类 `rule_types[]` 元数据（`scope/source/include_lookahead`） | R1 | read | — | 同步 | P1 | 200 |
| API-138 | GET | `/strategies` | 策略文档列表（`status/limit/cursor`） | R1 | read | — | 同步 | P1 | 200 |
| API-139 | POST | `/strategies` | 新建策略文档（`title/template_code?/content_md?`） | R1 | write | 必需 | 同步 | P1 | 201 |
| API-140 | GET | `/strategies/{strategy_id}` | 文档详情 + 当前版本 + 规则计数/`rule_params` | R1 | read | — | 同步 | P1 | 200 |
| API-141 | PUT | `/strategies/{strategy_id}` | 保存正文生成新版本（`If-Match`；`rule_action=keep/clear`，默认 `keep`） | R1 | write | — | 同步 | P1 | 200 |
| API-142 | POST | `/strategies/{strategy_id}/activate` | 激活策略（单用户单激活；需 ≥1 confirmed；`If-Match`） | R1 | write | 必需 | 同步 | P1 | 200 |
| API-143 | POST | `/strategies/{strategy_id}/archive` | 归档策略（只读；`If-Match`） | R1 | write | 必需 | 同步 | P1 | 200 |
| API-144 | GET | `/strategies/{strategy_id}/versions` | 版本列表（不含正文） | R1 | read | — | 同步 | P1 | 200 |
| API-145 | GET | `/strategies/{strategy_id}/versions/{version_no}` | 单版本正文（历史只读） | R1 | read | — | 同步 | P1 | 200 |
| API-146 | POST | `/strategies/{strategy_id}/extract` | 入队规则抽取（`version_id`） | R1 | write | 必需 | 异步 | P1 | 202 |
| API-147 | GET | `/strategies/{strategy_id}/rules` | 规则列表（`status/version_id/limit/cursor`，含 `rule_params`、来源 `source_version_id/source_span/source_quote/confidence_ppm`） | R1 | read | — | 同步 | P1 | 200 |
| API-148 | PATCH | `/strategies/{strategy_id}/rules/{rule_id}` | 编辑规则阈值/样本/解释/`rule_params`（`If-Match`） | R1 | write | — | 同步 | P1 | 200 |
| API-149 | POST | `/strategies/{strategy_id}/rules/{rule_id}/confirm` | 确认规则（`If-Match`） | R1 | write | 必需 | 同步 | P1 | 200 |
| API-150 | POST | `/strategies/{strategy_id}/rules/{rule_id}/reject` | 拒绝规则（`If-Match`） | R1 | write | 必需 | 同步 | P1 | 200 |
| API-151 | GET | `/strategy-templates` | 3 个内置模板元数据与 `content_md`（代码常量） | R1 | read | — | 同步 | P1 | 200 |
| API-152 | POST | `/strategy-evaluations` | 创建策略评估（同策略同 `inputs_hash` 复用 200 / force 202） | R1 | write | 必需 | 异步 | P1 | 202 |
| API-153 | GET | `/strategy-evaluations` | 评估列表（`strategy_id/status/limit/cursor`） | R1 | read | — | 同步 | P1 | 200 |
| API-154 | GET | `/strategy-evaluations/{run_id}` | 评估详情（run + summary + `cancel_requested`） | R1 | read | — | 同步 | P1 | 200 |
| API-155 | POST | `/strategy-evaluations/{run_id}/cancel` | 取消评估（queued/running → cancelled） | R1 | write | 必需 | 同步 | P1 | 202 |
| API-156 | GET | `/strategy-evaluations/{run_id}/results` | 规则结果列表（`verdict/limit/cursor`） | R1 | read | — | 同步 | P1 | 200 |
| API-157 | GET | `/strategy-evaluations/{run_id}/evidence` | 证据列表（`result_id/limit/cursor`） | R1 | read | — | 同步 | P1 | 200 |
| API-158 | GET | `/persona` | 人物画像快照 + 短评状态（`period_start/period_end?`，空态 200；不调用 LLM） | R1 | read | — | 同步 | P1 | 200 |
| API-159 | GET | `/persona/history` | 画像历史（`limit/cursor/year/dedupe`；不返回短评字段） | R1 | read | — | 同步 | P1 | 200 |
| API-160 | POST | `/persona/rebuild` | 重建画像（`period_start/period_end/use_llm?`，`use_llm` 缺省 false） | R1 | write | 必需 | 异步 | P1 | 202 |
| API-161 | GET | `/strategy-comparisons` | 策略对比（`mode=declared/period/version`） | R1 | read | — | 同步 | P1 | 200 |
| API-162 | POST | `/strategies/{strategy_id}/rules` | 手工创建规则（`manual-*`，同版本同类型唯一） | R1 | write | 必需 | 同步 | P1 | 201 |
| API-163 | GET | `/benchmarks/search` | 基准搜索（目录内指数/ETF/个股 + 覆盖/降级状态；历史别名不参与） | R5 | read | — | 同步 | P1 | 200 |
| API-164 | POST | `/trade-contexts/rebuild` | 重建逐笔上下文（job `build_trade_context`；无流水 422；单飞复用/幂等重放） | R1/D1 | write | 必需 | 异步 | P1 | 202 |
| API-168 | POST | `/persona/shares` | 按区间开启人物画像分享（一区间一活跃；已有返回 200；无精确快照 409） | D8 | write | — | 同步 | P1 | 201 |
| API-169 | GET | `/persona/share` | 回显区间当前活跃分享链接（`period_start/period_end` 必填；未开启 `share=null`） | D8 | read | — | 同步 | P1 | 200 |
| API-170 | DELETE | `/persona/shares/{share_id}` | 撤销人物画像分享（幂等 204，立即生效） | D8 | write | 幂等 | 同步 | P1 | 204 |
| API-171 | GET | `/persona-shares/{token}` | 匿名读取人物画像分享（该区间最新快照 + 短评；无账号信息） | D8 | 公开(能力 token) | — | 同步 | P1 | 200 |
| API-172 | POST | `/shares/screenshot` | 登录用户用 Playwright 将本站分享页以 2x 分辨率截成 PNG（同源分享页白名单，防 SSRF；`device=mobile` 按 440 设备宽度） | D8 | write | — | 同步 | P1 | 200 |



> **编号说明（2026-11-19 更新）**：**API-089 预留、暂不实现**，不进入 §1 计数；FIFO 回合分析增强从 **API-090** 起编号。API-090~095（2026-11-05/09）、API-098~106（2026-11-13 导入映射 v2）、**API-107~109（2026-11-15 超卖人工修订）**、**API-110/111（2026-11-19 账单数据治理）** 均已**实现并验收**：详细契约见 §2.6，OpenAPI 快照 / SDK / API 测试 / 隔离矩阵 / DEV-PLAN 已同步。

## §2 分域详细契约
> 下列端点均有**详细契约**（以本节各 `####` 小节为准；一个小节可覆盖一个或一组端点，如 API-055/096 合并在一节）；未在此列出的端点，请求/响应字段以 `contracts/openapi.json` 为准（§1 已登记、§6 已配验收用例）。断言均为可脚本执行：状态码 + 字段值 + 状态迁移 + 副作用。
### 2.1 认证、导入与流水
#### API-001 POST /auth/register
- 用途：注册账号；FR-L2；认证：公开；幂等：支持；同步。
- 请求：body `email`(string,必填,≤254) / `password`(string,必填,12~128,≥3 类字符) / `display_name`(可选,≤40) / `accept_tos`(bool,必填=true) / `email_code`(可选,6 位数字；`EMAIL_VERIFICATION_ENABLED=true` 时业务必填)。
- 响应 201：`user{id,email,role:"user",email_verified,created_at}` / `access_token` / `token_type:"Bearer"` / `expires_in:900`；refresh token 仅通过 `Set-Cookie: sa_refresh`（HttpOnly/SameSite=Lax，prod Secure）下发，**不出现在响应体**。
- 错误码：EMAIL_TAKEN(409)、WEAK_PASSWORD(422)、VALIDATION_ERROR(422)、EMAIL_CODE_INVALID(422)、EMAIL_CODE_EXPIRED(410)、RATE_LIMITED(429)。
- 验收断言：① 201 且 user.role=="user"、expires_in==900；② 同邮箱再注册 → 409 EMAIL_TAKEN；③ password="123456" → 422 且用户未创建；④ 缺 accept_tos → 422 且 errors[0].field=="accept_tos"；⑤ 返回 access_token 调 GET /auth/me → 200 且 email 一致，且审计出现 action=="auth.register"；⑥ 验证开启时正确码 → `email_verified=true` 且码只能消费一次；⑦ 错码 1~9 次 422、第 10 次 410，前置错误（弱密码/TOS/邮箱已存在）不消耗次数。
#### API-117 POST /auth/email-codes
- 用途：发送注册/找回邮箱验证码；FR-L2；认证：公开；幂等：不支持；同步。
- 请求：body `email`(必填,≤254) / `purpose`(可选，默认 `register`，枚举 `register|reset_password`)。
- 响应 200：`email` / `purpose` / `expires_in`(600) / `resend_after`(60) / `max_attempts`(10) / `code_length`(6) / `expires_at`。
- 错误码：VALIDATION_ERROR(422)、EMAIL_TAKEN(409，仅 register)、EMAIL_NOT_REGISTERED(404，仅 reset_password 邮箱未注册)、RATE_LIMITED(429，IP/register 邮箱)、EMAIL_SEND_FAILED(503，仅 register)；`reset_password` 对未注册邮箱返回 404 EMAIL_NOT_REGISTERED（不发信、不落码），对禁用/邮箱配额/DM 失败保持 200 通用响应，仅 IP 限流 429。
- 验收断言：① 首次发送 200 且邮件只发请求邮箱；② 同 IP 60s 内第二次 429 且 `Retry-After` 1..60；③ 同邮箱同用途 60s 内第二次 register 429 / reset 通用 200；④ 60s 后重发旧码失效；⑤ 已注册邮箱 register 409 且不发信；⑥ 未注册邮箱 reset 404 EMAIL_NOT_REGISTERED、不发信、不落码；禁用邮箱 reset 200、不发信、不落码；⑦ DM 失败 register 503、reset 200；⑧ 响应/日志不含验证码。
#### API-118 GET /auth/verification-policy
- 用途：公开认证验证策略；FR-L2；认证：公开；同步；`Cache-Control: no-store`。
- 响应 200：`email_verification_required` / `password_reset_enabled` / `code_length`(6) / `code_ttl_seconds`(600) / `resend_after_seconds`(60) / `max_attempts`(10)。
- 错误码：仅现有 500/503；无业务错误。
- 验收断言：① 两个开关可独立 true/false；② 即使 false 也返回参数；③ 不缓存。
#### API-119 POST /auth/password-reset
- 用途：校验找回码并设置新密码；FR-L2；认证：公开；幂等：不支持（码一次性）；同步。
- 请求：body `email`(必填) / `email_code`(6 位数字) / `new_password`(12~128，≥3 类字符)。
- 响应 204（无 body，不签发 token）；`Cache-Control: no-store`。
- 错误码：VALIDATION_ERROR(422)、WEAK_PASSWORD(422)、EMAIL_CODE_INVALID(422)、EMAIL_CODE_EXPIRED(410)、INTERNAL_ERROR(500)。
- 验收断言：① 正确码 204，旧密码登录 401、新密码登录 200；② 1~9 次错码 422、第 10 次 410；③ 过期/已消费/无记录/用户不存在或禁用 → 410；④ 弱密码/新旧相同不消耗次数；⑤ 成功后 refresh 全部失效、PAT 全部失效、该邮箱验证码行删除、`email_verified_at` 为空则补写；⑥ 并发重置最多一个 204，另一个 410；⑦ 响应/日志/审计不含验证码或新密码。
#### API-002 POST /auth/login
- 用途：登录签发令牌；FR-L2；认证：公开；幂等：不支持；同步。
- 请求：body `email`(必填) / `password`(必填) / `device_name`(可选,≤64)。
- 响应 200：`access_token` / `expires_in:900` / `token_type:"Bearer"` / `user{id,email,role}`；refresh 经 `Set-Cookie: sa_refresh` 下发，不返回 `refresh_token`。
- 错误码：INVALID_CREDENTIALS(401)、LOGIN_RATE_LIMITED(429)、VALIDATION_ERROR(422)。
- 验收断言：① 200 且 access_token 为三段式 JWT、`exp-iat==900`；② 错密码 1~4 次 401，第 5 次 429 且 Retry-After 为正整数；③ 无 token 调 GET /trades → 401 且 WWW-Authenticate 含 Bearer；④ admin 登录后调 GET /trades → 403 ADMIN_CANNOT_READ_TRADES；⑤ user 调 GET /admin/system/status → 403。
#### API-003 POST /auth/refresh
- 用途：refresh 换新 access（轮换+复用检测）；FR-L2；认证：`sa_refresh` HttpOnly cookie；同步。
- 请求：无 body；每次成功通过 `Set-Cookie: sa_refresh` 轮换**新** refresh，旧值立即失效。
- 响应 200：`access_token` / `expires_in:900`（**不含** `refresh_token`）。
- 错误码：TOKEN_EXPIRED(401)、TOKEN_REVOKED(401)、TOKEN_REUSED(401)；失败由客户端清会话，cookie 在下次登录或登出时被覆盖/清除。
- 验收断言：① R0 换得 R1 且 R1≠R0（cookie 值变化）；② R0 再用 → 401 TOKEN_REUSED 且 R1 同时失效（令牌族撤销）；③ 新 access 调 /auth/me → 200；④ 登出后原 refresh cookie → 401；⑤ 响应/Set-Cookie 不含密码或哈希。
#### API-007 POST /tokens
- 用途：创建 PAT；FR-A1；认证：会话 Bearer；幂等：**不适用**（明文只出现一次，超时用 GET /tokens 对齐）；同步。
- 请求：body `name`(必填,1~64) / `scopes`(必填,枚举数组 ⊆["read","write"]) / `expires_at`(可选,默认 now+90d,≤365d)。
- 响应 201：`token{token_id,name,prefix,token,scopes,expires_at,created_at}`；`token` 以 `pat_` 开头，此后不再返回。
- 错误码：VALIDATION_ERROR(422)、INSUFFICIENT_SCOPE(403)、RATE_LIMITED(429)。
- 验收断言：① 201 且 token 匹配 `^pat_[A-Za-z0-9]{43}$`；② GET /tokens 200 响应体不含明文字段，仅 prefix（前 8 位）；③ 该 PAT 调 GET /metrics → 200；④ read PAT POST /imports → 403 INSUFFICIENT_SCOPE；⑤ expires_at 超 365d → 422，撤销事件进审计（action=="token.revoke"）。
#### API-010 POST /imports/preview
- 用途：解析账单、列映射建议、质量预检（不落业务数据）；FR-L3；认证：write；幂等：支持；同步。
- 请求：multipart `file`(必填,.xls/.xlsx/.csv,≤20MB) / `broker`(默认 auto) / `date_format`(可选) / `reuse_template`(默认 true) / `template_id`(可选)。上传后进入「映射 → 类型 → 就绪」两段式，不再有单步兼容入口。
- 响应 200：`preview_id`(24h) / `file{name,sha256,bytes}` / `columns[]{index,key,name,sample[],suggested_field,suggested_options,confidence}` / `date_format` / `warnings[]{code,row,column,message}` / `estimated{parsed,inserted,skipped,quarantined}` / `cash_balance_available` / `stage` / `can_commit`（仅 `stage=ready`）。
- 错误码：IMPORT_UNSUPPORTED_FILE(415)、IMPORT_FILE_TOO_LARGE(413)、IMPORT_CHAIN_DISCONTINUOUS(422)、VALIDATION_ERROR(422)、RATE_LIMITED(429)。
- 验收断言：① 200 且 estimated.inserted 等于 fixture 期望；② 缺资金余额列 → warnings 含 MISSING_CASH_BALANCE 且 cash_balance_available==false；③ 预览前后 GET /trades?limit=1 的 total_estimate 与首行不变；④ 未知摘要进入 `types[]` 待确认，不计入 `estimated.quarantined`；⑤ 同一文件二次 preview → sha256 相同、inserted 预估为 0。
#### API-011 POST /imports
- 用途：按确认映射提交导入（bag 去重 + 批次）；FR-L3；认证：write；幂等：**必需**；异步。
- 请求：body `preview_id`(必填) / `mode`(full|replace_range) / `range{from,to}`(replace_range 必填)；头 `Idempotency-Key`(必填)。提交只接受 `stage=ready` 的预览。
- 响应 202：`job_id` / `type:"import_commit"` / `batch_id` / `status:"pending"` / `links{self,events}`；`Location: /api/v1/jobs/{job_id}`、`Retry-After: 1`。
- 错误码：IDEMPOTENCY_KEY_REUSED(422)、IDEMPOTENCY_IN_PROGRESS(409)、IMPORT_PREVIEW_EXPIRED(410)、IMPORT_STAGE_CONFLICT(409)、IMPORT_BILL_TYPES_UNRESOLVED(409)、IMPORT_CHAIN_DISCONTINUOUS(422)、JOB_ALREADY_RUNNING(409)、QUOTA_EXCEEDED(429)。
- 验收断言：① 202 且 job.type=="import_commit"、batch_id 非空；② 轮询至 succeeded 后 GET /imports/{batch_id}.counts.inserted == preview.estimated.inserted；③ 同文件再 commit → inserted==0 且 skipped>0；④ 同 Idempotency-Key 并发两次 → 同一 job_id 且 trades 只增一次；⑤ 首行非买入 → commit 成功且 batch.assumptions 含 back_solved 或 warnings 含 NAV_UNRELIABLE；⑥ 断链账单 commit 收尾自动对账：批次 `filled_count≥1`、`warnings` 含 `RECONCILIATION_AUTOFILLED`、`fills[]` 行号/金额/日期精确，且补差行 `side=missing/source=system/batch_id=本批次`。
#### API-013 GET /imports/{batch_id}
- 用途：批次详情、计数与**导入收尾对账的系统补差清单**；FR-L3；认证：read；同步。
- 请求：path `batch_id`。
- 响应 200：`batch_id` / `status(pending…revoked)` / `mode` / `broker` / `file_name` / `counts{parsed,inserted,skipped,quarantined}` / `filled_count` / `fills[]{trade_id,trade_date,line_no,amount,cash_balance,summary}` / `warnings[]` / `assumptions{reconciliation{status,filled_count}}` / `created_at` / `finished_at` / `revoked_at` / `can_revoke`。`filled_count` 只统计未软删的 `side=missing` 补差行；撤销后归零、`fills=[]`。
- 错误码：NOT_FOUND(404)。
- 验收断言：① 200 且 counts.inserted==412、file_sha256 匹配；② 用户 B 访问 A 的 batch → 404；③ 断链账单导入后 `filled_count==len(fills)≥1` 且每项 `summary=="对账自动补差"`、金额为分转元的定点字符串；④ 正常账单 `filled_count==0`、`fills==[]` 且 warnings 不含 `RECONCILIATION_AUTOFILLED`；⑤ 撤销后 `filled_count==0`、`fills==[]`。
#### API-014 GET /imports/{batch_id}/quarantine
- 用途：隔离区（未知摘要、全零金额等未入库行）；FR-L5；认证：read；同步；游标分页。
- 请求：path `batch_id`；query `limit`(默认 50) / `cursor` / `reason_code`(可选，∈`UNKNOWN_SUMMARY/UNMAPPED_COLUMN/INVALID_ROW/DUPLICATE_IN_FILE/INVALID_AMOUNT/ZERO_AMOUNT_INFO/BILL_TYPE_DISCARDED/RECONCILIATION_BREAK`；中文文案以 `QUARANTINE_REASON_LABELS` 为准)。
- 响应 200：`items[]{line_no,raw{date,security_code,summary,quantity,price,amount,cash_balance},reason_code,suggested_rule_id}` / `next_cursor` / `total_estimate`。
- 错误码：NOT_FOUND(404)、INVALID_CURSOR(400)、VALIDATION_ERROR(422)。
- 验收断言：① 200 且 fx_quarantine 第 7 行被隔离（line_no==7）；② 每项 raw.summary 与原始文件逐字一致；③ 用户 B 访问 A 的 batch → 404 且响应不含 A 任何字段；④ 新增匹配规则并 reclassify 后隔离区条目减少；⑤ 「佣金/印花税/其他费/发生金额/资金余额」五字段全为 0 的行 → `reason_code=="INVALID_AMOUNT"` 且 `line_no` 精确、该行不在 `GET /trades`；同内容重复的全零行也只记 `INVALID_AMOUNT`（判定先于 `DUPLICATE_IN_FILE`）。
#### API-015 POST /imports/{batch_id}/revoke
- 用途：撤销本次导入（软删该批次写入行 + 归属该批次的系统补差行）；FR-L3；认证：write；幂等：支持；同步。
- 请求：path `batch_id`；body `reason`(可选,≤200)；重复调用 → 409。
- 响应 200：`batch_id` / `status:"revoked"` / `reverted{inserted,updated}` / `revoked_at` / `affected_metrics[]{metric_id,status:"stale"}`。
- 错误码：NOT_FOUND(404)、IMPORT_ALREADY_REVOKED(409)、VALIDATION_ERROR(422)。
- 验收断言：① 200 后 GET /trades 行数 == 导入前行数（含补差行一起回退）；② batch.status=="revoked"；③ 再次 revoke → 409 IMPORT_ALREADY_REVOKED；④ GET /trades?include_deleted=true 可见被软删行且 batch_id 匹配；⑤ 审计出现 action=="import.revoke"；⑥ 本批次补差行被一并软删（`GET /trades?side=missing&batch_id=…` 为空，`include_deleted=true` 可见），`reverted.inserted` 包含补差行数。
#### API-098 PUT /imports/previews/{preview_id}/mapping（2026-11-13 导入映射 v2）
- 用途：保存列映射并重跑类型分析（两阶段确认的第 1 步）；认证：write；同步；乐观锁 `If-Match: "<mapping_version>"`（缺省回退 body `mapping_version`）。
- 请求：`items[]{column_key,target_field,options}`（`other_fee` 可多列合并 ≤8；`amount_signed` 仅 amount）/ `ignored[]` / `acknowledge_unmapped`（存在未确认列时必填 true）/ `date_format` / `broker`。
- 响应 200：完整 PreviewOut（additive：`stage/broker/signature/mapping_version/mapping_fingerprint/mapping_items/ignored_columns/catalog/categories/types/verification/blocking/discarded_count/requires_reimport_ack`）；`mapping_version` 递增，`stage` 依结果为 `mapping|types|ready`。
- 错误码：VERSION_CONFLICT(409)、IMPORT_PREVIEW_NOT_FOUND(404)、IMPORT_MAPPING_INVALID(422)、IMPORT_UNMAPPED_COLUMNS_UNCONFIRMED(422)、IMPORT_FEE_MERGE_INVALID(422)、IMPORT_STAGE_CONFLICT(409)、IMPORT_PROFILE_REQUIRED(422)、VALIDATION_ERROR(422)。
- 验收断言：① 保存后 mapping_version+1 且 items 原样回显；② 过期 If-Match → 409 VERSION_CONFLICT；③ 未映射必需列 → 200 但 stage=="mapping" 且 blocking 非空；④ 未确认列且 acknowledge_unmapped=false → 422；⑤ 用户 B 的 preview → 404。
#### API-099 PUT /imports/previews/{preview_id}/types
- 用途：保存账单类型确认（Category / 废弃二选一）；认证：write；同步；`If-Match` 同 API-098。
- 请求：`resolutions[]{type_key,category,discard}`。
- 响应 200：PreviewOut；全部类型已确认 → `stage=="ready"`，否则停留 `types`。
- 错误码：VERSION_CONFLICT(409)、IMPORT_PREVIEW_NOT_FOUND(404)、IMPORT_BILL_TYPES_UNRESOLVED(422)、IMPORT_CATEGORY_INVALID(422)、IMPORT_STAGE_CONFLICT(409)、VALIDATION_ERROR(422)。
- 验收断言：① 全确认后 stage=="ready" 且 can_commit==true；② 存在未确认类型 → 422 IMPORT_BILL_TYPES_UNRESOLVED；③ 非法 category → 422 IMPORT_CATEGORY_INVALID；④ 过期版本 → 409。
#### API-100 GET /imports/templates
- 用途：本人列映射模板列表（表头指纹 → MappingPlan）；认证：read；同步；游标分页。
- 响应 200：`items[]{template_id,broker,signature,header_count,date_format,items[],ignored[],origin_batch_id,last_batch_id,created_at,updated_at}` / `next_cursor` / `has_more`。
- 错误码：VALIDATION_ERROR(422)、INVALID_CURSOR(400)。
- 验收断言：① commit 后新增/更新一条模板且 header_count 等于文件列数；② 用户 B 列表为空（不串号）。
#### API-101 DELETE /imports/templates/{template_id}
- 用途：删除本人模板（下次同格式账单回到系统建议）；认证：write；幂等；同步。
- 响应 204；错误码：IMPORT_TEMPLATE_NOT_FOUND(404)。
- 验收断言：① 删除后同文件 preview 不再复用模板；② 用户 B 删 A 的模板 → 404。
#### API-102 GET /admin/import-column-rules
- 用途：管理员查看列规则（系统行 + 用户自定义行，RLS 允许 user_id IS NULL 全局行）；认证：admin；同步；游标分页。
- 响应 200：`items[]{rule_id,broker,header_norm,match_type,is_fingerprint,priority,target_field,options,version,is_system}` / `next_cursor` / `has_more`。
- 错误码：VALIDATION_ERROR(422)、INVALID_CURSOR(400)、INSUFFICIENT_SCOPE(403)。
- 验收断言：① 非 admin → 403；② 返回包含 seed 的通用别名（priority 300）与华泰指纹（priority 100）。
#### API-103 POST /admin/import-column-rules
- 用途：新增列规则；认证：admin；同步。
- 请求：`broker/header_norm/match_type/exact|prefix|regex/is_fingerprint/priority/target_field/options`；`target_field` 必须在字段目录内，`options` 仅 amount 允许 `amount_signed`。
- 响应 201：ImportRuleOut；错误码：VALIDATION_ERROR(422)、IMPORT_RULE_CONFLICT(409)。
- 验收断言：① 重复（broker,header_norm,match_type）→ 409；② 非法 target_field/options → 422；③ 审计留痕 `import_rule.create`。
#### API-104 PATCH /admin/import-column-rules/{rule_id}
- 用途：修改列规则（系统行禁改 target_field）；认证：admin；同步；`If-Match` 必填。
- 响应 200：ImportRuleOut（version 递增）；错误码：VERSION_CONFLICT(409)、NOT_FOUND(404)、IMPORT_RULE_CONFLICT(409)、VALIDATION_ERROR(422)。
- 验收断言：① 缺 If-Match → 422；② 过期版本 → 409；③ 系统行改 target_field → 422。
#### API-105 DELETE /admin/import-column-rules/{rule_id}
- 用途：删除自定义列规则（系统行 422）；认证：admin；幂等；同步。
- 响应 204；错误码：NOT_FOUND(404)、VALIDATION_ERROR(422)。
- 验收断言：① 系统行删除 → 422；② 删除后建议不再命中该别名。
#### API-106 GET /imports/previews/{preview_id}
- 用途：刷新预览（只读落库状态，不重算）；认证：read；同步。
- 响应 200：PreviewOut（含 mapping_items/ignored_columns/blocking）；错误码：IMPORT_PREVIEW_NOT_FOUND(404)。
- 验收断言：① 与保存后返回的 mapping_version/stage 一致；② 用户 B 访问 → 404。
#### API-017 GET /trades
- 用途：交易流水查询（完整 REST）；FR-L8/L4；认证：read；同步；游标分页。
- 请求：query `limit`(1~200) / `cursor` / `sort`(白名单 trade_date,-trade_date,amount,-amount,created_at) / `trade_date_from`、`trade_date_to` / `security_code` / `side`(∈{buy,sell,unknown,missing}) / `category`(账单分类，可逗号分隔多选；`buy` 同时命中打新中签 `new_stock`，`sell` 命中卖出，其余按分类精确匹配，非法值 422) / `batch_id` / `include_deleted`(默认 false) / `fields` / `include_total`。
- 响应 200：`items[]{trade_id,trade_date,security_code,security_name,side,quantity,price,amount,commission,stamp_tax,other_fee,cash_balance,cash_balance_available,account_masked,dedupe_key,version,source,deleted_at}` / `next_cursor` / `has_more` / `data_as_of`（最近有效流水业务日，无流水为 null）；响应头 `ETag`。
- 错误码：INVALID_SORT_FIELD(400)、INVALID_CURSOR(400)、INVALID_FIELD_SELECTION(400)、UNKNOWN_QUERY_PARAM(400)、VALIDATION_ERROR(422)。
- 验收断言：① limit=100 时 next_cursor 非空，游标翻全集无重复无遗漏（trade_id 集合与服务端总数一致）；② sort=foo → 400 INVALID_SORT_FIELD；③ fields=id,trade_date → 响应键集合恰为这两个；④ 带上次 ETag 的 If-None-Match → 304 且空 body；⑤ 用户 B 的结果集为 0 条；⑥ `side=missing` → 仅返回对账补差行，且每项 `source=="system"`、`batch_id==null`、`summary=="对账自动补差"`；⑦ `category=buy` 同时返回 `buy` 与 `new_stock`，`category=sell` 仅返回卖出，`category=buy,sell` 返回三者并集，`category=foo` → 422 VALIDATION_ERROR。
#### API-018 PATCH /trades/{trade_id}
- 用途：单行修正（乐观并发）；FR-L4；认证：write；幂等：支持；同步。
- 请求：path `trade_id`；头 `If-Match`(**必填** `"<version>"`)；body 可改 `summary_code/trade_date/quantity/price/commission/stamp_tax/other_fee/amount/cash_balance/note`，禁改 `trade_id/dedupe_key`。
- 响应 200：完整 Trade（version 递增 1）/ `affected_metrics[]{metric_id,status:"stale"}`；响应头新 `ETag`。
- 错误码：VERSION_CONFLICT(409)、NOT_FOUND(404)、VALIDATION_ERROR(422)、IDEMPOTENCY_KEY_REUSED(422)。
- 验收断言：① 200 且 version==旧 version+1；② 用旧 version 再 PATCH → 409 VERSION_CONFLICT；③ 改 dedupe_key → 422；④ 修改后 GET /trades/{id}/history 多一条版本记录；⑤ 跨用户 PATCH → 404 且目标行未被修改。
#### API-020 POST /trades/{trade_id}/restore
- 用途：恢复软删行并触发派生复算；FR-L4；认证：write；幂等：幂等；同步。
- 请求：path `trade_id`；可选 body `reason`；响应头新 ETag。
- 响应 200：`trade`(deleted_at=null,version+1) / `recompute_job_id` / `status:"restored"`。
- 错误码：NOT_FOUND(404)、VERSION_CONFLICT(409)、VALIDATION_ERROR(422)。
- 验收断言：① restore 后默认查询可见该行；② 等 recompute_job_id succeeded 后 GET /metrics?ids=win_rate&period=… 与删除前 diff≤0.01/1bp；③ 对未删除行 restore → 422 VALIDATION_ERROR；④ 重复 restore → 200 且状态不变。
### 2.2 规则、对账、回合与净值
#### API-026 GET /reconciliation
- 用途：余额链对账、断链精确定位与**自动补差**；FR-L6；认证：read；同步。
- 请求：query `period`(YYYY-MM) 或 `from`/`to`；`include_ok_rows`(默认 false)。
- 响应 200：`period` / `status(ok|degraded|blocked)` / `break_count` / `filled_count`（本次调用新增的补差流水数）/ `breaks[]{trade_id,line_no,trade_date,expected,actual,diff,filled,filled_trade_id}`（`filled=true` 表示该断链已由补差流水修复；`filled_trade_id` 为补差流水 ID，未补差为 null）/ `checked_rows` / `epsilon:"0.01"` / `data_as_of` / `generated_at`。
- 补差语义：检出断链时，对**带账单行号的导入行**逐条写入补差流水 `side=missing`、`source=system`、`security_code=CASH`、`security_name=对账补差`、`summary=对账自动补差`、`category=other`（导入收尾对账写入的补差 `batch_id`=该导入批次；对账 GET 触发的补差 `batch_id=null`）；`trade_date`=断链行日期、`amount`=实际余额−(上一行余额+本行发生金额)、`cash_balance`=本行余额−本行发生金额、`line_no`=断链行行号，排序保证补差行在断链行之前。落库一次后链即闭合，重复调用不再新增（幂等）。
- 状态语义：本次补差成功或区间内存在 `side=missing` 行 → `status=degraded`（不再 `blocked`）；导入收尾已补差的批次可经 API-013 的 `filled_count/fills` 与 `RECONCILIATION_AUTOFILLED` 警告获知；存在**无法补差**的断链（如手工录入行 `line_no=null`）→ `blocked` 且对应 `breaks[].filled=false`；无断链且无补差行 → `ok`；无资金余额列 → `degraded`（200 降级语义，对应 `IMPORT_MISSING_CASH_BALANCE`）。
- **副作用**：该 GET 是自愈写端点——首次调用会写入补差流水；调用方/网关不得假设它只读、也不得长期缓存响应。
- 错误码：INVALID_PERIOD(422)、VALIDATION_ERROR(422)。
- 验收断言：① fx_base → status=="ok"、break_count==0、filled_count==0；② fx_broken 首次 → status=="degraded"（不再 blocked）、break_count==1、filled_count==1、breaks[0].filled==true 且 breaks[0].filled_trade_id 非空、line_no 与 fixture 一致、|diff|≤0.01；③ 同一请求再次调用 → break_count==0、filled_count==0、status=="degraded"（区间内存在 missing 行），补差行仍只有 1 条；④ GET /trades?side=missing → 可查到该补差行（source=="system"、summary=="对账自动补差"、batch_id==null）；⑤ 缺资金余额列 → status=="degraded"、break_count==0（降级而非错误体）。
#### API-027 GET /reconciliation/bridge
- 用途：桥接恒等式（期初 + 现金流 + 损益 = 期末）；FR-R2；认证：read；同步。
- 请求：query `period`(必填) / `as_of`(可选业务日，只用该业务日及以前的数据)。
- 响应 200：`period` / `balanced`(bool) / `identity{initial_cash,initial_open_cost,cashflows,realized_pnl,dividends,interest,fees,other,open_cost,ending_value,residual}` / `tolerance:"0.01"` / `status(ok|degraded|blocked)` / `data_as_of` / `inputs_hash`。
- 恒等式（Period2-02 实现口径，金额均为定点字符串；`realized_pnl` 为**不含股息**的交易损益，股息单列，避免二次计入）：
  ```
  residual = initial_cash + initial_open_cost + cashflows + realized_pnl
             + dividends + interest - fees + other - ending_value
  ending_value = 期末现金 + open_cost（期末未平仓成本；P2-03 换为市值后同一恒等式仍成立）
  ```
  `cashflows` 为净外部资金流（资金划转等 transfer 净额）；`fees` 为未分摊费用（fee 类行，正=费用）；`other` 为无法归类的现金流（打新/补差/未知），非零时 `status=degraded` 并自然体现在 `residual`。期初/期末现金取账单 `cash_balance` 锚点，锚点缺失时按现金流推导并降级；完全无 `cash_balance` 时 `status=blocked`。
- 错误码：INVALID_PERIOD(422)、VALIDATION_ERROR(422)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① balanced==true；② |identity.residual|≤0.01；③ 断链 fixture（cash_balance 不连续）→ balanced==false 且 residual≠0；④ 相同输入重复调用 balanced/residual/inputs_hash 完全相同。
#### API-028 POST /jobs/rebuild-rounds
- 用途：异步重建回合/净值/派生指标；FR-R2；认证：write；幂等：必需；异步。
- 请求：body `scope`(full|period,默认 full) / `period`(scope=period 必填) / `reason`(可选)；头 `Idempotency-Key`。
- 响应 202：`job_id` / `type:"rebuild_rounds"` / `status:"pending"` / `links{self,events}`；`Location: /api/v1/jobs/{job_id}`；同参复用（G2 语义）时 `X-Job-Reused: true`。
- 错误码：IDEMPOTENCY_KEY_REUSED(422)、JOB_ALREADY_RUNNING(409)、QUOTA_EXCEEDED(429)、VALIDATION_ERROR(422)、INVALID_PERIOD(422)。
- 验收断言：① 202 + Location；② 同参数并发 3 次 → 同一 job_id（第 2/3 次 `X-Job-Reused: true`）；③ 单飞范围内**异参**并发第 2 个 → 409 `JOB_ALREADY_RUNNING`（G2 收口：静默复用会跑错参数）；并发任务数超用户配额 → 429 QUOTA_EXCEEDED + Retry-After；④ 终态 succeeded 后 GET /rounds 立即可见新结果；⑤ 运行中 POST /jobs/{id}/cancel → 终态 cancelled。
#### API-016 POST /imports/{batch_id}/reclassify
- 用途：用户新增/修改摘要规则后，对指定批次重跑分类（未知摘要重新命中、隔离区条目减少）；FR-L5；认证：write；幂等：必需；异步。
- 请求：path `batch_id`；body `{}` 或 `{reason?}`；头 `Idempotency-Key`（缺失 → 422 VALIDATION_ERROR）。
- 响应 202：`job_id` / `type:"reclassify"` / `status:"pending"` / `batch_id` / `links{self,events}`；`Location: /api/v1/jobs/{job_id}`。
- 错误码：NOT_FOUND(404)、IMPORT_ALREADY_REVOKED(409)、VALIDATION_ERROR(422)、JOB_ALREADY_RUNNING(409)、QUOTA_EXCEEDED(429)。
- 验收断言：① 202 且 job.type=="reclassify"；② 新增用户规则命中后重跑 → 隔离区未解决条目减少且 trade.category/summary_code 更新；③ 跨用户 batch_id → 404 且不产生 job；④ 已撤销批次 → 409 IMPORT_ALREADY_REVOKED。
#### API-022 GET /summary-rules
- 用途：摘要分类规则列表（系统默认 + 本人规则）；FR-L5；认证：read；同步。
- 请求：query 无（可选 `include_system=true`，默认 true）。
- 响应 200：`items[]{rule_id,code,name,category,side,match_type,pattern,priority,enabled,is_system,version,created_at}` / `total`；系统规则 `user_id IS NULL` 对所有人生效。
- 错误码：VALIDATION_ERROR(422)。
- 验收断言：① 200 且系统默认规则覆盖 buy/sell/dividend/transfer/fee/interest/rights/new_stock 等类别；② 同用户 `code` 唯一（系统规则 code 也唯一）；③ 跨用户列表仅含系统规则 + 自己的规则（0 条他人规则）。
#### API-023 POST /summary-rules
- 用途：新建用户摘要规则；FR-L5；认证：write；幂等：支持；同步。
- 请求：body `name/category/side/match_type/pattern/priority/enabled`；`code` 由服务端生成（`usr_`+8hex，≤16）。
- 响应 201：`SummaryRuleOut`；响应头 `ETag: W/"1"`。
- 错误码：VALIDATION_ERROR(422)。
- 验收断言：① 201 且 `is_system=false`、`version=1`；② 下一次分类/API-016 重跑即生效；③ 非法 category/side/match_type/regex → 422。
#### API-024 PATCH /summary-rules/{rule_id}
- 用途：修改本人规则；FR-L5；认证：write；幂等：支持；同步。
- 请求：path `rule_id`；头 `If-Match` 必填（`"<version>"`）；body 可改 `name/category/side/match_type/pattern/priority/enabled`（`code`/`is_system` 不可改）。
- 响应 200：`SummaryRuleOut`（version+1）+ 新 `ETag`。
- 错误码：NOT_FOUND(404)、VERSION_CONFLICT(409)、VALIDATION_ERROR(422)。
- 验收断言：① version 递增 1；② 旧 If-Match → 409 VERSION_CONFLICT；③ 系统规则/他人规则 → 404（不可改）；④ `code` 字段被改 → 422。
#### API-025 DELETE /summary-rules/{rule_id}
- 用途：删除本人规则（删除后系统默认规则自然回退）；FR-L5；认证：write；幂等：幂等；同步。
- 请求：path `rule_id`；无 body。
- 响应 204；重复删除 → 204。
- 错误码：NOT_FOUND(404)、VALIDATION_ERROR(422)。
- 验收断言：① 204；② 删除后该摘要回到系统规则命中/隔离行为；③ 系统规则/他人规则 → 404。
#### API-029 GET /rounds
- 用途：回合列表（FIFO 配对结果，按平仓日倒序）；FR-R1/R2；认证：read；同步；游标分页。
- 请求：query `security_code?` / `status?(open|closed|data_error)` / `from?`/`to?`（按 close_date 半开）/ `limit`(1~200,默认 50) / `cursor?`。
- 响应 200：`items[]Round{round_id,security_code,security_name,status,open_date,close_date,quantity,cost,proceeds,dividend,pnl,return_rate,holding_days,open_trade_id,close_trade_id,data_error,oversell_quantity,fills_count,rebuilt_at}` / `next_cursor` / `has_more`。
- 错误码：INVALID_CURSOR(400)、INVALID_SORT_FIELD(400)、VALIDATION_ERROR(422)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① 200；rebuild job succeeded 后立即可见；② 跨用户 0 条；③ `pnl` 与 golden 差 ≤0.01；④ 游标翻页无重无漏；非法游标 400 INVALID_CURSOR。
#### API-030 GET /rounds/{round_id}
- 用途：回合详情；FR-R2/D1；认证：read；同步。
- 请求：path `round_id`。
- 响应 200：`Round`（同上，含 `fills_count`）；可选 `fills[]`（`include_fills=true` 时内联）。
- 错误码：NOT_FOUND(404)、VALIDATION_ERROR(422)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① 200 且 pnl/return_rate/holding_days 与列表一致；② 跨用户/不存在 → 404 且 body 不含他人 `security_code/pnl`；③ admin → 403 ADMIN_CANNOT_READ_TRADES。
#### API-031 GET /rounds/{round_id}/fills
- 用途：FIFO 配对明细（可追溯到买卖流水）；FR-R2；认证：read；同步。
- 请求：path `round_id`。
- 响应 200：`items[]{fill_id,sequence,buy_trade_id,sell_trade_id,quantity,open_date,close_date,holding_days}` / `total`。
- 错误码：NOT_FOUND(404)、VALIDATION_ERROR(422)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① `buy_trade_id/sell_trade_id` 集合与 golden/FIFO 期望 100% 一致；② 跨用户 → 404。
#### API-032 GET /nav
- 用途：单位净值序列 + TWR/MWR 与基准指标；FR-R3；认证：read；同步。
- 请求：query `from`/`to`(与 `period`=YYYY-MM 二选一) / `benchmark`(默认 hs300_tr) / `granularity`(本期仅 daily)。
- 口径（Period2-03 实现）：`twr` 为区间累计份额法 TWR（小数），`annualized_twr` 按自然日年化；`mwr` 为 XIRR（ACT/365，CF 含期初投入负/期末市值正）；`mwr_minus_twr = mwr − annualized_twr`（两端均年化，方能对齐比较，PRD 附录 A6）。期初锚点取 `period_start − 1`（值 = 期初现金 + 期初持仓按上一交易日收盘价），只参与 TWR 计算，不落 `nav_daily`、不出现在响应 `points` 中；`points` 首个可见点仍为区间首日（其 `prev_total_assets` 即该锚点值）；非交易日按「当日或之前最近收盘价」估值；只有 A 股/场内基金读取行情（`needs_quote`），债券与伪代码（如 `A40006`/`970172`/`119924`）不请求行情、不阻断，按含费成本估值（与资产表/指标/归因同口径）；行情品种缺行情 → 该日 `blocked` 且不输出资产值（不整段报错）。期初现金锚点：`period_start` 前最后一条余额行直取（`assumption="statement"`）；否则取 `period_start` 当日或之后第一条余额行反推（`assumption="back_solved"`，PRD 附录 A1）；全历史无余额行 → 整段 `blocked`。本期不含基准对比，`beta/alpha_annual/t_value/tracking_error/ir` 返回 null。
- 响应 200：`points[]{date,unit_nav,twr_daily,twr_daily_pct,cashflow,blocked,blocked_reason,total_assets,prev_total_assets,daily_pnl,holdings[]}` / `summary{mwr,twr,annualized_twr,mwr_minus_twr,beta,alpha_annual,t_value,tracking_error,ir,n_days,assumption}` / `status(ok|blocked|degraded)` / `blocked_ranges[]{from,to,reason}` / `benchmark_id` / `data_as_of` / `definition_version`。`summary.assumption ∈ statement|back_solved`，blocked 时为 null。`twr_daily_pct` 为两位小数的百分比字符串（如 `"0.62%"`）；`total_assets/prev_total_assets/daily_pnl` 为三位小数定点字符串，`daily_pnl = total_assets − cashflow − prev_total_assets`（超卖回合的未配对卖款已进总资产，但既不算收益也不计 `cashflow`，计算时在收益侧另行剔除）；首个净值点的 `prev_total_assets` 取「期初现金 + 期初持仓按上一交易日收盘价」估值（缺行情或前一点 blocked 时为 null，首点 `twr_daily_pct` 按该日盈亏/昨日资产计算）；`holdings[]` 的 `quantity/avg_cost/close_price/market_value` 为最多三位小数、去掉尾零的字符串（如 `"9.1"`）；`avg_cost` 为**含费买入均价**（累计成本 ÷ 持仓数量，成本取净现金流出，已含佣金/印花税/其他费）。
- 错误码：INVALID_PERIOD(422)、UNKNOWN_BENCHMARK(422)、VALIDATION_ERROR(422)。
- 验收断言：① points 按 date 严格升序、twr_daily 为十进制小数；② 与独立 oracle 逐日收益差 ≤1bp；③ 被阻断区间 status=="blocked" 且 summary 中资产类字段缺省；④ 未传 benchmark 时 benchmark_id=="hs300_tr" 并出现在 assumptions；⑤ 首行非余额行、区间内含余额行的月份 → 构建成功且 `summary.assumption=="back_solved"`，期初现金 = 余额行余额 − 该行发生额 − 区间内该行之前流水发生额之和。
#### API-081 GET /assets
- 用途：每日资产快照列表（“资产变化”展示 + 后续回撤族数据源）；FR-D1；认证：read；同步；游标分页。
- 请求：query `limit`(1~200，默认 50) / `cursor` / `from`/`to`(业务日**闭区间** `[from,to]`) / `status`(∈`ok|blocked|degraded`) / `sort`(白名单 `trade_date`、`-trade_date`，默认 `-trade_date`)。
- 响应 200：`items[]{date,cash,market_value,total_assets,holding_cost,unrealized_pnl,holding_count,cashflow,prev_total_assets,daily_pnl,daily_return,daily_return_pct,status,status_reason,remark}` / `next_cursor` / `has_more` / `build{state,last_status,last_built_at,last_built_through,last_mode,last_rebuild_from,last_rows_written,rows_count,assumption,status_reason,has_new_market_data,definition_version,session_notice}` / `definition_version` / `data_as_of`。金额为 2 位定点字符串；`total_assets = cash + market_value`（资产口径 2.1：只有 A 股/场内基金读取行情，债券与伪代码按含费成本估值、不 blocked/degraded，仅用 `remark` 留痕「按买入价估值：…」）；`daily_return` 为 8 位比率串、`daily_return_pct` 为两位百分比串（后端算，前端零口径）；**blocked 行数值字段一律显式 `null`**（非 `"0.00"`、非省略键）、`holding_count=0`、`status_reason` 非空。`build.state ∈ missing|current|stale|blocked`：无 state → `missing`（`rows_count=0`、`last_mode=null`）；全局无现金锚点 → `blocked`（`last_status="blocked"`、`last_built_through=null`、`status_reason` 非空）；指纹/行情 as_of/自然日前进 → `stale`。行只返回与 `state.definition_version` 同版本的口径（版本 bump 后不混排）。**收盘口径（2026-11-02，additive）**：资产表只在已收盘的工作日写行——工作日 15:00（Asia/Shanghai）前构建终点为前一工作日、stale 判定同样不含未收盘当日；`build.session_notice ∈ market_open|sync_pending|null`（只读提示，不参与 stale 判定）：`market_open`=工作日未收盘（资产表不含当日数据），`sync_pending`=工作日已收盘但行情未同步到当日（前端提示 `make sync-market`），非工作日或无需提示为 `null`。
- 错误码：INVALID_CURSOR(400)、INVALID_SORT_FIELD(400)、UNKNOWN_QUERY_PARAM(400)、INVALID_PERIOD(422)、VALIDATION_ERROR(422)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① 200 且 `items` 按 date 倒序、06-30 行与手算 oracle 一致（`cash="-70000.00"`、`market_value="170620.00"`、`total_assets="100620.00"`、`daily_pnl="620.00"`、`daily_return="0.00620000"`、`daily_return_pct="0.62%"`）、`build.state=="current"`、`definition_version=="1.1"`；② 未构建 → `items==[]`、`build.state=="missing"`、owner 直查两表无新增行；③ 跨用户 0 条泄露、admin → 403 `ADMIN_CANNOT_READ_TRADES`、无 token → 401；④ blocked 行数值字段全 `null` 且 `status_reason` 非空；⑤ 游标翻全集无重无漏、篡改 cursor → 400 INVALID_CURSOR；⑥ `limit=1/200` 可用、`limit=0/201` → 422、`from>to` → 422 INVALID_PERIOD、`status=foo` → 422、`sort=foo` → 400、未知 query → 400；⑦ `from/to` 闭区间含端点、`status` 过滤与 `sort=trade_date` 升序（与默认倒序互逆）；⑧ 构建后插流水/推进行情/时钟跨日 → `build.state=="stale"`，重建后回到 `current`。
#### API-082 POST /assets/build
- 用途：构建/增量更新每日资产表（长任务）；FR-D1；认证：write；幂等：**必需**；异步。
- 请求：头 `Idempotency-Key`(必填 16~128)；body 可选 `{mode:"auto"|"full"}`（默认 `auto`；`auto`=首次全量/后续按指纹与水位线增量）。`request_hash` 基于**解析默认值后**的规范 body（缺省 body 与 `{"mode":"auto"}` 视为同一请求）。
- 响应 202：`job_id` / `type:"build_assets"` / `status:"pending"` / `links{self,events}`；`Location: /api/v1/jobs/{job_id}`、`Retry-After: 1`；同参复用 `X-Job-Reused: true`；幂等重放 `Idempotency-Replayed: true`（重放路径同样带 Location/Retry-After）。`type` 保持 `"build_assets"`（决策不变）；`job_id` 指向入口 `sync_asset_quotes` job，后续 `build_assets` job id 通过前置 job 终态 `result_ref=/api/v1/jobs/{id}` 暴露（前端 `useStaleAssetBuild` 据此续订）。
- 响应 200（**缺行情，未入队**）：`job_id:null` / `type:"build_assets"` / `status:"failed"` / `message`（可读说明，含缺失原因与窗口）/ `missing[]{field:"market_data",code:"MARKET_DATA_MISSING",reason,what_to_do}`。判定口径：行情端口具备本地缓存读能力（live+cache）且 `market.daily_bar` 最新交易日早于用户资产表窗口起点（或缓存为空）→ 整段窗口无行情、构建必然全表 blocked，因此**不入队 doomed job**、不占用幂等键；返回 `status="failed"` 沿用 job 状态语义。**个别日期/标的缺行情仍是既有 blocked/degraded 行语义**（设计 §4.1 AT-08），不触发该 200 分支；replay/透传行情端口不受影响。前端自动触发路径读到该 200 失败体时静默记为「本次未执行」，不弹错误、不自动重试，等 stale 指纹/行情条件变化后再试；手动触发路径可展示 `message`。
- Job（2026-12-30 重构，设计 `2026-12-30-assets-quote-prefetch-and-worker-lanes.md`）：入口 `kind=sync_asset_quotes`（单飞 `scope_key={user_id}:assets`，`params={"mode":<真实值>,"follow_up":"build_assets"}`），阶段 `detecting → pulling → chaining`，完成后链式入队 `build_assets`（`params={"mode", "quotes_pull_attempted"}`，`quotes_pull_attempted` 为内部参数不参与单飞 digest）；`build_assets` 阶段 `recomputing → writing → finalizing`（progress 单调不减、粒度 ≥5），**不再检测/补拉行情**，结果写入 `platform.job.result`（键 `mode/rebuild_from/rows_written/rows_total/built_through/status/assumption/data_as_of`），**不扩 `GET /jobs` 响应**，对外摘要统一读 `GET /assets` 的 `build` 块。所有 job kind 统一 300s 最大执行时长，超时终态 `failed` + `JOB_TIMEOUT`、不重试。
- 错误码：IDEMPOTENCY_KEY_REUSED(422)、IDEMPOTENCY_IN_PROGRESS(409)、JOB_ALREADY_RUNNING(409)、QUOTA_EXCEEDED(429)、VALIDATION_ERROR(422)、INSUFFICIENT_SCOPE(403)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① 202 + Location/Retry-After 且 `type=="build_assets"`；drain 后 `GET /assets` 行可见、`build.last_mode/last_rows_written/last_built_through` 齐全；② 同 key 同 body → 同一 `job_id` + `Idempotency-Replayed`，重复构建不产生重复行；缺省 body 与 `{"mode":"auto"}` 同 key 不 422；③ 不同 key 同参（首个待执行）→ 同一 `job_id` + `X-Job-Reused`；`auto` 运行中发 `full` → 409 `JOB_ALREADY_RUNNING`；④ read PAT → 403 `INSUFFICIENT_SCOPE`、admin → 403 `ADMIN_CANNOT_READ_TRADES`、无 token → 401、跨用户 job 不可见（404）；⑤ 缺 `Idempotency-Key`/`mode=bad` → 422 VALIDATION_ERROR、同 key 异体 → 422 IDEMPOTENCY_KEY_REUSED；⑥ 增量摘要：`build.last_mode=="incremental"`、`last_rows_written == end - last_rebuild_from + 1 < build.rows_count`，owner 直读 job.result 断言 `rows_written/rows_total`，结果与全量逐行相等；⑦ 无流水/无现金锚点 → 202→succeeded，`build.rows_count==0`，无锚点时 `build.last_status=="blocked"`；⑧ 进度事件 `stage ∈ {recomputing,writing,finalizing}` 且单调（平台 claim=parsing、finish=done 属既有行为）；⑨ 行情缓存完全没有覆盖资产表窗口 → **200** 且 `status=="failed"`、`job_id==null`、`message` 含「缺少行情数据」、`missing[0].code=="MARKET_DATA_MISSING"`，owner 直查 `platform.job` 无 `sync_asset_quotes/build_assets` 行（未入队）；⑩ `sync_asset_quotes` 终态 `result_ref=/api/v1/jobs/{build_job_id}`，补拉 job 取消时不投递后续 build job。
#### API-083 POST /jobs/rebuild-period
- 用途：按月一键构建编排——单 job 内顺序执行 rounds（脏窗口）→ assets（auto 增量）→ nav → metrics（默认核心 10 个，`include_exploratory=true` 含 M1 探索 8 个）；FR-R2/D1；认证：write；幂等：**必需**；异步。NAV 页面的“构建净值与收益”（API-032 链路）行为不变，本端点独立入口。
- 请求：头 `Idempotency-Key`(必填 16~128)；body `period`(必填，统期间 token：`YYYY-MM` 自然月 / `YYYY` 自然年 1/1~12/31 / `YYYY-MM-DD..YYYY-MM-DD` 自定义闭区间，上限 366 天) / `include_exploratory`(默认 false)。`request_hash` 基于规范化后的 period token + 解析默认值后的 body。年度/月度结果物化落 `metric_result`；自定义区间只计算不落库（cacheable=false，statuses 仍统计）。
- 响应 202：`job_id` / `type:"rebuild_period"` / `status:"pending"` / `links{self,events}`；`Location: /api/v1/jobs/{job_id}`、`Retry-After: 1`；同参复用 `X-Job-Reused: true`；幂等重放 `Idempotency-Replayed: true`。`type` 保持 `"rebuild_period"`；`job_id` 指向入口 `sync_asset_quotes` job，链尾 `rebuild_period` job id 通过前置 job 终态 `result_ref=/api/v1/jobs/{id}` 暴露。
- Job（2026-12-30 重构）：入口 `kind=sync_asset_quotes`（单飞 `scope_key={user_id}:assets`，`params={"mode":"auto","follow_up":"rebuild_period","period","include_exploratory","rf_annual"}`；同用户跨 period 并发/异参 → 409 `JOB_ALREADY_RUNNING`），行情补拉完成后链式入队 `rebuild_period`（`params` 透传 `quotes_pull_attempted`，仅影响缺行情提示）；`report_generate` 自身不拉取行情（报告链的行情由入口 `sync_asset_quotes` 补拉，见 API-039；本端点入口补拉 job 不带报告参数，与报告入口异参并发 → 409 `JOB_ALREADY_RUNNING`）。`rebuild_period` 单飞 `scope_key={user_id}:period:{period}`（与同 period 的 API-028 rebuild_rounds 不共享 scope_key；报告生成前置链同样复用该 scope，见 API-039；带报告参数的前置重建与 API-083 异参 → 409）；阶段 `rounds(10) → assets(40) → nav(60) → metrics(85)`（progress 单调不减），阶段间检查取消标记（API-064 检查点语义）。整 job 单事务：任一阶段失败整体回滚，重跑即阶段级恢复（各阶段幂等：rounds 确定性 ID 删后重插、assets 指纹/水位线增量、nav UPSERT、metrics UPSERT）。带 `params.follow_up="report_generate"` 的报告前置调用在成功同事务链式入队 `report_generate` 并 `result_ref=/api/v1/jobs/{report_job_id}`；API-083 自身不传该参数，`job.result` 仍为原四阶段键集。
- 一致性：metrics 阶段前置校验 `asset_build.state=="current"`（不 current → 指标按状态矩阵评估为 blocked/stale 落库，不硬算）；`data_as_of = min(clock.today, market.as_of, asset_build.data_as_of)`（与 `_build_context` 同口径）；交叉断言：job 内 nav 与 metrics 消费同一事务内的 asset_daily（同一资产口径）。
- 结果：`job.result` 键 `{period, include_exploratory, rounds{rounds_rebuilt}, assets{mode,rows_written,status,data_as_of}, nav{status}, metrics{computed,persisted,statuses,data_as_of}}`；metrics 物化写 `metric_result`（**含 blocked/stale 状态行**，与读路径 E-01 只写 ok 不同——构建路径显式落状态供指标页展示；缓存读取仍按 `is_stale` 把非 ok 行视为过期）；自定义区间 token 不落库（`persisted` 计 0，`statuses` 照常返回）。
- 错误码：IDEMPOTENCY_KEY_REUSED(422)、IDEMPOTENCY_IN_PROGRESS(409)、JOB_ALREADY_RUNNING(409)、QUOTA_EXCEEDED(429)、VALIDATION_ERROR(422)、INVALID_PERIOD(422)、INSUFFICIENT_SCOPE(403)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① 202 + Location/Retry-After 且 `type=="rebuild_period"`；② 同 key 同 body → 同 `job_id` + `Idempotency-Replayed`；不同 key 同参 → `X-Job-Reused`；运行中异参（改 include_exploratory 或 period 同月不同 body）→ 409 `JOB_ALREADY_RUNNING`；跨 period 并发同用户 → 409 `JOB_ALREADY_RUNNING`（入口补拉 job 单飞共享 `{user_id}:assets`）；③ drain 后 `job.result` 四阶段键齐全、`metric_result` 该 period 恰含核心 10 行（`include_exploratory=false` 无 M1 行）；`include_exploratory=true` 含 18 行；④ 资产表非 current 时 metrics 状态行为 blocked/stale 而非硬算；⑤ 缺 `Idempotency-Key` → 422、`period` 非法/未来 → 422 INVALID_PERIOD、read PAT → 403、admin → 403、无 token → 401；⑥ 运行中 cancel → 阶段边界停止，终态 cancelled；⑦ 年度 token `period="2026"` → `metric_result` 落该年 1/1~12/31 的 10/18 行；自定义区间 `period="2026-01-01..2026-06-30"` → `job.result.metrics.persisted==0` 且 `metric_result` 无匹配行（`statuses` 仍齐全）；超 366 天/起止倒置 → 422 INVALID_PERIOD；⑧ 入口 `sync_asset_quotes` 终态 `result_ref=/api/v1/jobs/{rebuild_job_id}`。
### 2.3 度量、诊断与报告
#### API-033 GET /metrics
- 用途：三域指标批量查询；FR-R5/R6/R8；认证：read；同步。
- 请求：query `ids`(逗号,与 domain 二选一) / `domain`(selection|timing|behavior|all) / `period`（统期间 token：`YYYY-MM` / `YYYY` / `YYYY-MM-DD..YYYY-MM-DD`）或 `from`/`to` / `benchmark` / `include_exploratory`(默认 false)。月度、年度读 `metric_result` 缓存；自定义区间按需计算，不读缓存、不落库。
- 响应 200：`items[]MetricResult(metric_id,definition_version,scope,period,value?,unit,n,ci_low,ci_high,sample_status,status,assumptions,data_as_of,inputs_hash,computed_at,presentation?)` / `period` / `data_as_of` / `definition_version` / `assumptions{benchmark_id,rf_rate,A:244}`。`presentation`（2026-10-30 新增，additive）为后端渲染的呈现层：`display_name/direction/confidence{level,label,reason}/progress{current,required,remaining,unit,unit_label,label}|null/verdict{level,label,rationale}/bands[{level,label,from,to}]/window{kind,label}/interpretation{fact,meaning,action}/caveats[]`；blocked/unreliable 也给 presentation（confidence=unavailable、verdict=unavailable），但不出 value。
- 错误码：METRIC_NOT_FOUND(404)、INVALID_PERIOD(422)、VALIDATION_ERROR(422)。
- 304 快速路径（2026-10-30）：`If-None-Match` 命中时仅用本地数据指纹（参数/注册表/流水/回合/资产/行情缓存内容）判 ETag，**不读取行情、不执行指标计算、不写库**；ETag 与 200 响应一致。
- 验收断言：① ids=win_rate&period=2026-09 → n==12、sample_status=="ok"、value 为小数、definition_version 匹配 `^\d+\.\d+$`；② ids=nav_return&断链 fixture → status=="blocked" 且该 item **无 value 键**；③ fx_n5 → sample_status=="insufficient" 且无 ci_low/ci_high；④ fx_n30 的 de → ci_low<value<ci_high；⑤ domain=behavior 返回 de 且 CI 不含 0（fx_de_pos），且 include_exploratory=false 时不含 exploratory 指标；⑥ 每个 item 含 `presentation.display_name/direction/verdict/interpretation`；n<min_n 时 `verdict.level=="unknown"` 且 `progress.remaining>0`；blocked 时 `confidence.level=="unavailable"`；⑦ 年度 token `period=2026` → 200 且 `item.scope.period=="year"`、`presentation.window.kind=="year"`、`period=="2026"`；自定义区间 `period=2026-01-01..2026-06-30` → 200、`item.period=="2026-01-01..2026-06-30"`、`window.kind=="custom_range"`，且 `metric_result` 无该 label 行；未来端点/超 366 天/起止倒置 → 422 INVALID_PERIOD。
#### API-034 GET /metrics/{metric_id}/explain
- 用途：三段式（conclusion/method/drilldown）+ 人话术语；FR-D3；认证：read；同步。
- 请求：path `metric_id`；query `period`(必填) / `benchmark`(可选)；头 Accept-Language。
- 响应 200：`metric_id` / `definition_version` / `period` / `meaning`（指标含义，**恒非空**，含 status!="ok"）/ `conclusion`(string|null，本期结论，仅样本可用时) / `method` / `domain` / `unit` / `precision` / `sample{n,n_pending,sample_status,min_n,ci_min_n,ci}` / `drilldown{endpoint,params,description}` / `status` / `reason?` / `what_to_do?` / `assumptions` / `data_as_of` / `presentation{display_name,direction,confidence,progress?,verdict,bands?,window,interpretation{fact,meaning,action},caveats[]}`（2026-10-30 新增，additive）。
- 错误码：METRIC_NOT_FOUND(404)、INVALID_PERIOD(422)、VALIDATION_ERROR(422)。
- 验收断言：① conclusion/meaning 不含裸术语（DE/BHAR/PGR/PLR/TWR/MWR/FIFO/HHI 均不出现）；② status!="ok" 时 conclusion==null 且 reason/what_to_do 非空，但 meaning 仍非空；③ drilldown.endpoint + params 直接调用 → 200 且 items 非空；④ Accept-Language=en-US 时文案变化但 code/数值不变；⑤ sample.min_n/ci_min_n/ci 与 def 的 sample_policy 一致，sample.n 与同 period GET /metrics 的 n 一致；⑥ presentation.interpretation 三字段非空、数值与 item.value/n/CI 同源；样本不足时 verdict.level=="unknown" 且不出买卖动词。
#### API-035 GET /metrics/{metric_id}/drilldown
- 用途：指标可追溯下钻明细；FR-D3；认证：read；同步；游标分页。
- 请求：path `metric_id`；query `period`(必填) / `round_id?` / `security_code?` / `limit` / `cursor`。
- 响应 200：`metric_id` / `definition_version` / `items[]`(金额定点字符串、含 trade_id/round_id) / `total` / `source_endpoints[]` / `params` / `next_cursor`。
- 错误码：METRIC_NOT_FOUND(404)、VALIDATION_ERROR(422)、INVALID_CURSOR(400)。
- 验收断言：① items 非空；② 每项金额匹配 `^-?\d+\.\d{2}$`；③ items 中 trade_id 均可在 GET /trades 查到（本人）；④ params 回填 period 与 metric_id。
#### API-036 GET /attribution
- 用途：归因拆解（P0 五因子，P1 行业 Brinson）；FR-R7；认证：read；同步。
- 请求：query `period`(必填，月/年/自定义 ≤366 天) / `model`(five_factor|brinson_industry,默认 five_factor) / `benchmark`(可选) / `classification_lookahead`(deny|allow,默认 deny；allow 需部署 `SECTOR_LOOKAHEAD_ENABLED=true`)；头 `Accept-Language`（只换文案不换数字，§5.5）。
- 响应 200：`model` / `ratio_basis` / `period` / `period_start` / `period_end` / `status`(ok|degraded|blocked) / `definition_version` / `total_pnl_basis` / `total_pnl` / `ratio_na_reason` / `base_capital` / `factors[]{code,name,amount,ratio,share,rank,conclusion,presentation{bar_pct,ratio_pct,share_pct,tone,sector_bar_fallback}}`（固定 5 项、固定顺序，含 `sector`）/ `summary`(string|null) / `summary_na_reason` / `residual` / `residual_ratio` / `residual_ratio_pct` / `residual_breakdown{corporate_action_pnl,unattributed_price_pnl,dividend_without_position,interest,ipo_pnl,other_cashflow,valuation_gap}` / `residual_breakdown_labels` / `residual_reconciliation{unattributed_symbols_total,listed_total,others_count,others_total,display_limit,account_level_total,residual}` / `sample{n_segments,n_attributed_segments,n_rounds,n_symbols,min_n,sample_status}` / `coverage{capital_total,capital_attributed,capital_excluded,capital_ratio,capital_ratio_pct,base_basis,segments_total,segments_attributed,symbols_total,symbols_attributed,symbols_participating,unattributed[]{security_code,security_name,symbol_class,reason_code,amount}}` / `missing[]{field,field_label,code,severity(blocker|warning|info),reason,what_to_do}` / `assumptions`（18 键，见设计 §6.2）/ `data_as_of` / `inputs_hash` / `links{dashboard,sectors,rounds,reports}`。金额/占比均为定点字符串（`^-?\d+\.\d{2}$` / `^-?\d+\.\d{8}$`）。
- blocked 缺省（冻结）：`total_pnl`/`base_capital`/`summary`/`residual`/`residual_ratio`/`residual_breakdown`/`residual_reconciliation`/`coverage` 与 `factors[].amount/ratio/share` 整个键缺省；`factors[].code/name/rank` 保留、`conclusion=null`、`presentation=(null,null,"flat")`。`missing[]` 是响应字段（不是 `ErrorCode`）。
- 当前口径（2026-11-04）：`new_stock` 按本期窗口判定，其损益只进账户级 `ipo_pnl`（不落 `per_symbol`/`unattributed[]`）；降级判定基数只取未归因标的损益（`corporate_action_pnl + unattributed_price_pnl`），账户级桶（利息/分红/其他/打新/估值差）超容差不改变 `status`；`VALUATION_GAP_ABOVE_TOLERANCE`（估值差超容差）、`SECTOR_BAR_FALLBACK`（期初缺行业指数 bar 回退节后首根）、`SECTOR_CLASSIFICATION_LOOKAHEAD`（lookahead）均为 `severity=info`，只披露不改 `status`。
- 错误码：INVALID_PERIOD(422)、MODEL_NOT_AVAILABLE(422，含 lookahead 未开)、UNKNOWN_BENCHMARK(422)、VALIDATION_ERROR(422)、UNKNOWN_QUERY_PARAM(400)、ADMIN_CANNOT_READ_TRADES(403)、401 认证族。
- 验收断言：① Σfactors.amount+residual==total_pnl（≤0.01）；② rank 1..5 连续无重复；③ Σfactors.ratio+residual_ratio==1（≤1bp）；④ `factors[]` 恰 5 项且含 `sector`；⑤ blocked → 200、金额键缺省、`missing[]` 带 reason/what_to_do；⑥ degraded → 200、五因子照给且 coverage/missing 披露；⑦ 空账户/无可归因 A 股 → 后端固定 `summary` 句（金额 0 照给）；⑧ `sample_status=insufficient` → `summary` 只给事实句、不生成结论（金额照给）；⑨ `Accept-Language=en-US` 只换文案不换数值；⑩ 确定性：同输入两跑（含 `inputs_hash`）一致；⑪ 跨账号隔离（A/B 各自 200 且互不泄漏）；⑫ admin → 403、未认证 → 401；⑬ 参数校验 5 组 → 422/422/422/422/400；⑭ `data_as_of=min(资产/行情/板块)`、`assumptions` 18 键齐全；⑮ 边界：周末月末不误判 stale、`V_begin` blocked → blocked；⑯ bridge 对账 `|MTM−桥接式|≤1 分` 或 degraded+`BRIDGE_MISMATCH`。
- 当前口径验收（2026-11-04）：⑰ `new_stock` 按本期窗口判定；其损益只进 `ipo_pnl`，`unattributed[]` 不含 `new_stock`，`unattributed_symbols_total + account_level_total == residual`；⑱ 账户级桶（利息/分红/其他/打新/估值差）超容差不改变 status，`RESIDUAL_LARGE`/`RESIDUAL_WITHIN_TOLERANCE` 文案以「未归因标的损益」为主语；⑲ `VALUATION_GAP_ABOVE_TOLERANCE`/`SECTOR_BAR_FALLBACK`/`SECTOR_CLASSIFICATION_LOOKAHEAD` 均 `severity=info` 且 status 不变；⑳ 明细展示前 `display_limit`（5）条 + `others_count`/`others_total`。
#### API-037 GET /trends
- 用途：季度/月趋势（口径断点必须断开）；FR-D5；认证：read；同步。
- 请求：query `metric`(必填) / `granularity`(month|quarter) / `from`/`to` / `benchmark`(可选)。
- 响应 200：`points[]{period,value,n,sample_status,definition_version,segment}` / `breaks[]{at,from_version,to_version,reason}` / `metric` / `granularity`。
- 错误码：METRIC_NOT_FOUND(404)、INVALID_GRANULARITY(422)、INVALID_PERIOD(422)。
- 验收断言：① points 按 period 升序且 segment 单调递增；② 口径断点处 breaks 非空，断点两侧 segment 不同（不跨断点连线）；③ 每个 point.value 与 GET /metrics 同 period 一致；④ granularity=week → 422。
#### API-038 POST /diagnostics/selection
- 用途：选股能力诊断（PIT/cohort/BHAR）；FR-R4；认证：write；幂等：必需；异步。
- 请求：body `period` 或 `from`/`to` / `benchmark`(默认 hs300_tr) / `as_of`(可选回测日)；头 `Idempotency-Key`。
- 响应 202：`job_id` / `type:"diagnostics_selection"` / `status:"pending"` / `links`。
- 错误码：IDEMPOTENCY_KEY_REUSED(422)、JOB_ALREADY_RUNNING(409)、QUOTA_EXCEEDED(429)、INVALID_PERIOD(422)。
- 验收断言：① 202 且 job.type 正确；② succeeded 后 GET /metrics?domain=selection&period=… 返回 bhar_20/bhar_60 的均值、中位数、t、n、sample_status；③ 传 as_of=2024-06-30 时 data_as_of≤该日且不含更晚财报（fixture 断言）；④ 同 spec 重复提交 → 复用同一 job_id。
#### API-039 POST /reports
- 用途：异步生成月报/年报（LLM 按可编辑 `skill.md` 指令 + 只读工具取数自由生成 Markdown）；FR-D2；认证：write；幂等：必需（`Idempotency-Key` 重放返回同一 `report_id`）；异步。
- 请求：body `type`(必填，`monthly|annual`) / `period`(必填，monthly=`YYYY-MM`、annual=`YYYY`)；头 `Idempotency-Key`。
- 响应 202：`report_id` / `job_id` / `type:"report_generate"` / `status:"pending"` / `links{self,events}`；头 `Location: /api/v1/jobs/{job_id}`。`type` 保持 `"report_generate"`（2026-12-30 起入口为前置链 `sync_asset_quotes` job，`job_id` 指向入口 job；后续 `rebuild_period` / `report_generate` job id 逐段通过 `result_ref=/api/v1/jobs/{id}` 暴露）。
- Job（2026-12-30 重构，设计 `2026-12-30-assets-quote-prefetch-and-worker-lanes.md` §2.3）：报告前置链为 `sync_asset_quotes` → `rebuild_period` → `report_generate`。入口 `kind=sync_asset_quotes`（单飞 `scope_key={user_id}:assets`，与 API-082/083/自动调度统一共享入口补拉 scope），`params={mode:"auto", follow_up:"rebuild_period", period, include_exploratory:false, rf_annual:"0.015", report_id, report_type, trigger}`；补拉后链式入队 `rebuild_period`（`scope_key={user_id}:period:{period}`，`params` 含 `quotes_pull_attempted` 与 `follow_up:"report_generate"` + `report_id/report_type/trigger`，`exclude_job_id` 排除自身配额），成功同事务再链式入队 `report_generate`（`scope_key={user_id}:report:{type}:{period}:{trigger}`）并 `finish result_ref=/api/v1/jobs/{report_job_id}`；前置任一段取消/失败**不投递**后续段。`report_generate` 不再内嵌 `build_period`（只做只读工具取数 + LLM 生成），终态 `result_ref=report_id`。自动调度入队同样以前置 `sync_asset_quotes` 入口链为准。
- 统一单飞语义：同用户共享入口 `{user_id}:assets`（sync 同参复用、异参/跨入口 409）；同 period 共享 `{user_id}:period:{period}`（rebuild，含 API-083 与报告链；异参 409）；同 `{user_id}:report:{type}:{period}:{trigger}` 单飞 `report_generate`。API-039 入队前先查活跃 `report_generate`（同 report scope）与活跃 `rebuild_period`（同 period scope），命中即 409 `JOB_ALREADY_RUNNING`；入口 sync 的异参冲突由 `enqueue` 单飞挡下（409）。
- 错误码：INVALID_PERIOD(422)、VALIDATION_ERROR(422)、IDEMPOTENCY_KEY_REUSED(422)、QUOTA_EXCEEDED(429)、JOB_ALREADY_RUNNING(409)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① 202 且 `report_id` 非空、`Location` 指向 job；② 同 `Idempotency-Key` 重放 → 同一 `report_id`；③ `type`/`period` 不匹配（如 annual 给 `YYYY-MM`）→ 422 INVALID_PERIOD；④ 跨用户不可见（404）；admin → 403；⑤ 入口 `sync_asset_quotes` 终态 `result_ref` == `/api/v1/jobs/{rebuild_job_id}`，`rebuild_period` 终态 `result_ref` == `/api/v1/jobs/{report_job_id}`，`report_generate` 终态 `result_ref` == `/api/v1/reports/{report_id}`；任一段取消/失败不产生后续 job；⑥ API-129 SSE 在入口补拉、重建成功后同流逐段切换到 `report_generate` 并最终收到 `done`（每段切换发 `build_done`）；⑦ 链路运行中再次发起（新幂等键）→ 409 `JOB_ALREADY_RUNNING`；与同 period API-083 并发共享 `{user_id}:assets` / `{user_id}:period:{period}` → 409。
#### API-040 GET /reports
- 用途：报告列表（按 period 倒序分组，默认每 period 最新 2 份）；FR-D2；认证：read；同步。
- 请求：query `type`(必填，`monthly|annual`) / `period`(可选，精确过滤) / `include_all`(可选，默认 false；为 true 时必须带 `period`，返回该 period 全部历史) / `limit`(可选，每 period 条数，默认 2、上限 20)。
- 响应 200：`items[]{report_id,type,period,trigger,status,generated_at,data_as_of,preview}` / `next_cursor?`；按 `period DESC, generated_at DESC` 排列，默认只取最近 N 个 period（N 由服务端配置，防无界增长）。
- 错误码：VALIDATION_ERROR(422)、INVALID_PERIOD(422)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① 每 period 最多 2 份且为最新 2 份；② `include_all=true&period=...` 返回该期全量；③ 仅本人数据（跨用户 0 行）；④ `include_all=true` 缺 `period` → 422。
#### API-041 GET /reports/{report_id}
- 用途：报告详情（薄元数据 + Markdown 正文 + 执行 trace 入口）；FR-D2；认证：read；同步。
- 请求：path `report_id`。
- 响应 200：`report_id` / `type` / `period` / `trigger` / `status` / `data_as_of` / `skill_hash` / `generated_at` / `content`（Markdown 正文，取自该 turn 的 assistant 消息；未成功时可为 null）/ `turn_id`（供前端调 `GET /chat/turns/{turn_id}/trace` 渲染执行过程）。
- 错误码：NOT_FOUND(404，跨用户同 404)、REPORT_NOT_READY(409，`status∈{pending,running}` 且无正文时)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① succeeded 报告 `content` 非空且 `turn_id` 可调 trace；② 跨租户 → 404 NOT_FOUND；admin → 403；③ pending/running 且无正文 → 409 REPORT_NOT_READY。
#### API-129 GET /reports/{report_id}/events
- 用途：报告生成进度 SSE（与 `GET /jobs/{job_id}/events` 同源读 `platform.job_event`，按 `report_id` 聚合）；FR-D2；认证：read；异步（长连接）。
- 请求：path `report_id`；头 `Accept: text/event-stream` / `Last-Event-ID?`（优先，兼容同名 query；断线续传，必须为非负整数）。
- 响应 200：`text/event-stream`，帧格式 `id: N` / `event: <name>` / `data: <单行 JSON>`，事件：
  - `meta`（id=0）：`report_id` / `type` / `period` / `status` / `turn_id` / `job_id` / `latest_message` / `timeline_version=1`。
  - `step`（id=job_event.seq）：报告生成时间线事件，`data{report_id,period,seq,kind,phase,payload,message,latest_message,status,at}`；`kind∈{report.started, report.plan.created, report.plan.tool_skipped, tool.call.started, tool.call.succeeded, tool.call.failed, model.thinking.started, model.thinking.completed, report.compose.started, report.validation.failed, report.completed, report.failed}`。
  - `progress`（id=job_event.seq）：任务进度，`data{report_id,period,seq,progress,stage,message,latest_message,status,at}`（含 `queued` 排队态；前置 `sync_asset_quotes` 阶段 `detecting/pulling/chaining`、`rebuild_period` 阶段 `rounds/assets/nav/metrics` 与每段切换提示 `build_done`，之后 `generate` 阶段）。任一非 `report_generate` job 成功且 `result_ref` 指向后续 job 时，同一条流自动切换并重置事件游标继续推送，不发中间 `done`（支持多段链）。
  - `done`：终态成功/取消，`data{report_id,period,status,turn_id,data_as_of,message,latest_message}`。
  - `error`：终态失败，`data{report_id,period,status,code,user_message,what_to_do,retryable,detail,error,message,latest_message}`。
  - 心跳：`:keep-alive`（15s 无事件）。
- 错误码：NOT_FOUND(404，报告不存在/跨租户/无生成任务；**不建立事件流**)、INVALID_CURSOR(400，`Last-Event-ID` 非整数/负数；**建立流之前**拒绝，不挂起)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① 未知 report_id 或跨租户 → 404 且不返回 event-stream；② 生成中订阅收到 `meta` + `step`（含 `report.started`）→ 终态 `done`；③ 失败任务推送 `error` 且含 code/detail；④ 断开后带 `Last-Event-ID` 重连只补发 `seq > Last-Event-ID` 的事件；⑤ 既有 `GET /jobs/{job_id}` 与 `GET /reports/{report_id}` 行为不变；⑥ 前置 `sync_asset_quotes`（`detecting/pulling/chaining`）与 `rebuild_period`（`rounds,assets,nav,metrics`）阶段收到 progress，每段成功后同流收到 `build_done` 并依次切换到下一 job，最终收到 `report_generate` 的 `step`/`done`。
#### API-043 POST /reports/{report_id}/shares
- 用途：创建报告分享链接（永久到撤销、可撤销；一报告一活跃）；FR-D8；认证：write；幂等：支持；同步。
- 请求：无 body（不设有效期、不导出 PDF）；头 `Idempotency-Key` 可选（当前实现天然幂等）。
- 响应 201：`{"share":{share_id,url,token_prefix,created_at,expires_at}}`；已有活跃链接 → **200** 返回同一形状（不新建）。
- 响应字段：`url = PUBLIC_WEB_BASE_URL + "/s/" + token`（`PUBLIC_WEB_BASE_URL` 缺省回退 `STOCK_PUBLIC_URL`，再缺省才 `http://localhost:5173`）；`token_prefix` 为 `shr_` + 前 4 位；`expires_at` 恒 `null`（永久到撤销）。
- 错误码：REPORT_NOT_READY(409，未 succeeded 或无正文)、NOT_FOUND(404，不存在/跨租户)、VALIDATION_ERROR(422)、ADMIN_CANNOT_READ_TRADES(403)、INSUFFICIENT_SCOPE(403)。
- 验收断言：① 201 且 url 含高熵 token；② 重复创建 → 200 且 `share_id` 不变、DB 仍一行活跃；③ 匿名 GET 该 url → 200 且仅含快照内容（无 user/email/account/turn_id）；④ 撤销后匿名 GET → 410 SHARE_EXPIRED；⑤ 该 token 无法访问其他报告。
#### API-044 GET /shares/{share_token}
- 用途：匿名读取分享快照（创建时完整 Markdown，含附录）；FR-D8；认证：公开（bearer 能力 token）；同步。
- 请求：path `share_token`（`shr_` + 43 位 base62，47 字符）。
- 响应 200：`report{type,period,data_as_of,generated_at}` / `content` / `expires_at`；响应头 `Cache-Control: private, no-store`、`X-Robots-Tag: noindex, nofollow, noarchive`。
- 错误码：NOT_FOUND(404，未知/畸形 token)、SHARE_EXPIRED(410，已撤销/已过期)、RATE_LIMITED(429，超限附 `Retry-After`)、VALIDATION_ERROR(422，path 长度非法)。
- 安全：只按 `token_hash` 精确查询；不返回 trace/工具调用/LLM 原文/用户或账户信息；访问计数 + 最近访问时间（1 小时节流），不写审计；日志与指标对路径 token 脱敏。
- 验收断言：① 200 正文 = 创建时快照（报告重生成后不变）；② 撤销/过期 → 410；③ 未知 token → 404；④ 响应头含 `no-store` 与 `noindex`；⑤ 超限 → 429。
#### API-045 DELETE /shares/{share_id}
- 用途：撤销分享（立即生效，软撤销保留行）；FR-D8；认证：write；幂等：是；同步。
- 请求：path `share_id`。
- 响应 204：无 body；重复撤销仍 204。
- 错误码：NOT_FOUND(404，不存在/跨租户)、VALIDATION_ERROR(422)、ADMIN_CANNOT_READ_TRADES(403)、INSUFFICIENT_SCOPE(403)。
- 验收断言：① 204 后匿名 GET 立即 410；② 重复 DELETE → 204；③ 跨租户 404；④ 撤销后可再 POST 生成新链接（新 token，旧 token 仍 410）。
#### API-130 GET /reports/{report_id}/share
- 用途：当前活跃分享链接（刷新回显完整 url）；FR-D8；认证：read；同步。
- 请求：path `report_id`。
- 响应 200：`{"share":{share_id,url,token_prefix,created_at,expires_at}}`；未分享 → `{"share":null}`。
- 错误码：NOT_FOUND(404，报告不存在/跨租户)、VALIDATION_ERROR(422)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① 未分享 200 且 `share=null`；② 创建后 200 且 `url` 可直接点击；③ 撤销后回到 `share=null`。

#### API-168 POST /persona/shares
- 用途：按指定时间区间开启人物画像分享；F-D8；认证：write；幂等：支持（一区间一活跃）；同步。
- 请求：body `{period_start, period_end}`（DATE，`period_start <= period_end`）。
- 响应 201：`{"share":{share_id,url,token_prefix,period_start,period_end,created_at,expires_at}}`；已有活跃链接 → **200** 返回同一形状（不新建）。
- 响应字段：`url = PUBLIC_WEB_BASE_URL + "/s?token=" + token + "&type=persona"`；`share_id` 以 `psh_` 开头；`expires_at` 恒 `null`（永久到撤销）。
- 错误码：PERSONA_NOT_READY(409，该区间无精确快照)、VALIDATION_ERROR(422，区间倒置/非法日期)、NOT_FOUND(404，跨租户/不存在)、ADMIN_CANNOT_READ_TRADES(403)、INSUFFICIENT_SCOPE(403)。
- 验收断言：① 有精确区间快照 201 且 url 指向 `/s?token=...&type=persona`；② 重复创建 200 且 `share_id/url` 不变、仅一行活跃；③ 无精确快照 409 PERSONA_NOT_READY；④ 跨租户/越权 404、admin 403；⑤ 审计 `persona.share.create` 不含明文 token。
#### API-169 GET /persona/share
- 用途：刷新回显指定区间当前活跃分享链接；F-D8；认证：read；同步。
- 请求：query `period_start`、`period_end`（DATE，必填）。
- 响应 200：`{"share":{...}}`；未开启/已撤销 → `{"share":null}`。
- 错误码：VALIDATION_ERROR(422，缺参/区间倒置)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① 未开启 200 且 `share=null`；② 创建后 200 含完整 url；③ 撤销后回到 `share=null`。
#### API-170 DELETE /persona/shares/{share_id}
- 用途：撤销人物画像分享（立即生效，软撤销保留行）；F-D8；认证：write；幂等：是；同步。
- 请求：path `share_id`（`psh_` 开头）。
- 响应 204：无 body；重复撤销仍 204。
- 错误码：NOT_FOUND(404，不存在/跨租户)、VALIDATION_ERROR(422)、ADMIN_CANNOT_READ_TRADES(403)、INSUFFICIENT_SCOPE(403)。
- 验收断言：① 204 后匿名访问立即 410 SHARE_EXPIRED；② 重复 DELETE 204；③ 跨租户 404；④ 撤销后可重新 POST 生成新 token，旧 token 仍 410。
#### API-171 GET /persona-shares/{token}
- 用途：匿名只读人物画像分享（该区间最新快照，仅返回概览与证据所需的快照/短评数据）；F-D8；认证：公开（能力 token）；同步。
- 请求：path `token`（`shr_` + 43 位 base62）。
- 响应 200：`{snapshot, comment}`；响应头 `Cache-Control: private, no-store`、`X-Robots-Tag: noindex, nofollow, noarchive`。
- 错误码：NOT_FOUND(404，未知/畸形 token 或区间已无快照)、SHARE_EXPIRED(410，已撤销/已过期)、RATE_LIMITED(429，超限附 `Retry-After`)、VALIDATION_ERROR(422，path 长度非法)。
- 安全：先按 `token_hash` 查能力表，再以分享归属 `user_id` 开租户会话读最新快照；不返回 user/email/persona_id 之外账号字段与实时缺口诊断；访问计数 1 小时节流、不写审计；日志/指标脱敏 `/persona-shares/<token>`。
- 验收断言：① 同区间重建画像后匿名 200 返回最新快照/短评；② 撤销/过期 → 410；③ 未知 token → 404；④ 响应头含 `no-store` 与 `noindex`；⑤ 超限 → 429。
#### API-172 POST /shares/screenshot
- 用途：登录用户把本站分享页（报告 `/s/<token>` 或画像 `/s?token=...&type=persona`）用 Playwright Chromium 截成整页 PNG，供前端下载保存；F-D8；认证：write；同步。
- 请求：body `{url, device?}`：`url` string 1~2048（必须与 `PUBLIC_WEB_BASE_URL` 同源且路径为上述两种分享页之一，否则 422）；`device` 为 `desktop`（默认，viewport 1200×900）或 `mobile`（viewport 440×956，按 440 设备宽度排版），其他值 422。
- 响应 200：二进制 `image/png`（`device_scale_factor=2`：桌面 2400px 宽 / 移动端 880px 宽）；响应头 `Cache-Control: private, no-store`（nosniff 由全局中间件统一加）；截图时隐藏 `[data-screenshot-hide]` 控件（如截图操作入口）。
- 错误码：VALIDATION_ERROR(422，非本站/非分享页/畸形 URL)、SCREENSHOT_FAILED(502，浏览器加载/截图失败或超时)、RATE_LIMITED(429，按用户限流或截图队列等待超时，附 `Retry-After`)、ADMIN_CANNOT_READ_TRADES(403)、INSUFFICIENT_SCOPE(403)、TOKEN_REVOKED(401)。
- 安全：仅允许同源分享页并规范化 URL，禁止任意 URL/内网地址（防 SSRF）；浏览器进程内懒启动、并发信号量 `SHARE_SCREENSHOT_MAX_CONCURRENCY`（默认 1）、排队等待超时 `SHARE_SCREENSHOT_WAIT_TIMEOUT_SECONDS`（默认 10s）、按用户限流 `SHARE_SCREENSHOT_USER_RATE_LIMIT`（默认 10/60s，0 关闭）、单次截图超时 `SHARE_SCREENSHOT_TIMEOUT_SECONDS`（默认 20s）；客户端断开/取消在排队前后与截图前检查，取消时释放信号量并关闭上下文（返回 499）；不落盘、不写审计。
- 验收断言：① 登录用户对报告/画像分享页 200 且 `Content-Type=image/png`、`Cache-Control=private, no-store`；② 非本站或非分享路径 422 且不启动浏览器；③ 截图失败/超时 502 SCREENSHOT_FAILED；④ 未登录 401、admin 403、无 write scope 403；⑤ 同用户超过窗口限流 → 429 RATE_LIMITED + 正整数 `Retry-After` 且不调用浏览器，其他用户不受影响。
### 2.4 日志、导出、任务、运维与对话
#### API-050 GET /journal/prompts
- 用途：卖出后"理由还成立吗"待对照项；FR-D4；认证：read；同步。
- 请求：query `status`(pending|done) / `round_id?` / `limit` / `cursor`。
- 响应 200：`items[]{prompt_id,round_id,security_code,closed_at,question,status,expected_review_at}` / `next_cursor`。
- 错误码：INVALID_CURSOR(400)、VALIDATION_ERROR(422)。
- 验收断言：① 回合平仓后 200 含该回合 prompt；② question 为完整问句且不含买卖建议词（合规词表）；③ 关联 journal 后 status 变 done（P1）；④ 跨用户不可见（0 条）。
#### API-059 POST /exports
- 用途：用户全量导出（Excel + JSON，异步 + 有效期下载）；FR-L7；认证：write；幂等：必需；异步。
- 请求：body `format[]`(xlsx|json) / `scope[]`(trades|rounds|journal|reports|settings,默认 all) / `include_files`(默认 false)；头 `Idempotency-Key`。
- 响应 202：`job_id` / `export_id` / `type:"export_create"` / `status:"pending"` / `links{self,events,download}`。
- 错误码：IDEMPOTENCY_KEY_REUSED(422)、EXPORT_EMPTY(422)、QUOTA_EXCEEDED(429)、JOB_ALREADY_RUNNING(409)。
- 验收断言：① 202；② 完成后 GET download → 200 + Content-Disposition（filename 含日期）；③ 包内 meta 含 definition_version/data_as_of/schema_version；④ expires_at 之后下载 → 410 EXPORT_EXPIRED；⑤ 用户 B 下载 A 的 export → 404。
#### API-063 GET /jobs/{job_id}/events
- 用途：SSE 任务进度流；FR-R2；认证：read；同步→流式。
- 请求：path `job_id`；头 `Accept: text/event-stream` / `Last-Event-ID?`（优先，兼容同名 query）。
- 响应 200：`Content-Type: text/event-stream`；事件 `progress`(`{job_id,progress,stage,message,at}`) / `done`(`{job_id,status,result_ref}`) / `error`(`{job_id,error}`) / 心跳 `:keep-alive`（15s）/ 关闭前 `event: reconnect`。
- 错误码：NOT_FOUND(404)、INVALID_CURSOR(400，`Last-Event-ID` 非整数/负数，建立流之前拒绝)、TOKEN_REVOKED(401)、RATE_LIMITED(429)。
- 验收断言：① Content-Type 以 text/event-stream 开头；② progress 单调不减且 ∈[0,100]，stage 属固定枚举；③ 终态收到 done，result_ref 直接 GET → 200；④ 带 Last-Event-ID 重连不重复已收事件；⑤ 订阅他人 job → 404 且**不建立事件流**。
#### API-065 GET /audit-logs
- 用途：本人审计（登录、登录失败、Token、导入/撤销、修改/删除、导出、注销）；FR-A4；认证：read；同步；游标分页；**读取不留痕**。
- 请求：query `action?`（注册表精确匹配）/ `target_type?` / `from`/`to`（RFC3339 带时区，UTC，半开）/ `limit`（默认 50，1~200）/ `cursor?`。
- 响应 200：`items[]{event_id,actor{id},action,target{type,id}|null,at,request_id|null,ip_hash|null,source(api|null),metadata}` / `next_cursor` / `has_more`；时间统一 UTC（`Z`）。
- 错误码：INVALID_CURSOR(400)、UNKNOWN_QUERY_PARAM(400)、VALIDATION_ERROR(422)、TOKEN_EXPIRED/TOKEN_REVOKED(401)、RATE_LIMITED(429)。
- 验收断言：① 200 含刚才的 login 与 token.revoke 事件，字段 actor/action/target/at/request_id 齐全且 `at` 为 UTC；② 用户 A 查不到 B 的事件；③ action 非法 → 422；④ `source=null` 字段存在且为 null；⑤ 游标翻页无重复/无遗漏，末页 `has_more=false`。
#### API-066 GET /admin/audit-logs
- 用途：管理员系统级审计聚合（无明细）；FR-A4；认证：admin；同步；游标分页。
- 请求：query `from?`（默认 now-24h）/ `to?`（默认 now）/ `bucket?`(hour|day，默认 day；hour 区间 ≤7 天) / `action?` / `source?`(api；不提供 NULL 过滤) / `limit`（默认 50，1~200）/ `cursor?`。
- 响应 200：`items[]{bucket_start,action,source|null,events,actors,failures,first_at,last_at}` / `summary{total_events,distinct_actors,top_actions[]{action,events}}` / `next_cursor` / `has_more`。`bucket_start` 为 UTC 瞬时，日/时桶按 `Asia/Shanghai` 切分（上海日桶 = 前一日 16:00Z）。
- 响应**不得**出现 `target/target_type/target_id/metadata/meta/ip_hash/request_id/actor_id/amount/security_code`。
- 错误码：NOT_FOUND(404，非 admin/跨租户)、INVALID_CURSOR(400)、UNKNOWN_QUERY_PARAM(400)、VALIDATION_ERROR(422)、TOKEN_EXPIRED/TOKEN_REVOKED(401)、RATE_LIMITED(429)。
- 副作用：读取成功写 `audit.admin_read`（同事务，写失败则请求失败）；`failures` 仅统计 `auth.login_failed`；不支持按 actor 过滤。
- 验收断言：① admin 200 且响应无交易/明细字段；② user → 404（不泄露端点存在性），匿名 → 401；③ 上海日桶边界正确；④ 登录失败计入 `failures`；⑤ 读取后存在 `audit.admin_read` 且不含返回内容；⑥ 聚合游标翻页无重复/无遗漏。
#### API-072 GET /readyz
- 用途：就绪探针（DB 可连、迁移版本匹配、非 drain）；FR-L1；认证：公开；同步。
- 请求：无；超时 2s。
- 响应 200：`{status:"ok",db:"ok",schema_version:"0042",draining:false,worker_heartbeat_age_s}`；DB 异常/迁移不匹配 → 503 + 对应 code。
- 错误码：DB_UNAVAILABLE(503)、SCHEMA_VERSION_MISMATCH(503)。
- 验收断言：① 200 且 db=="ok"、schema_version 与 /version 一致；② 停 DB → 503 DB_UNAVAILABLE；③ 迁移落后 → 503 SCHEMA_VERSION_MISMATCH；④ `SIGTERM` 后立即 503 且 draining==true；⑤ 滚动重启期间采样 5xx<0.1%。
#### API-075 GET /api/v1/openapi.json
- 用途：OpenAPI 3.1 契约快照（只读）；FR-A2；认证：公开；同步。
- 请求：无；响应头 `ETag`、`Cache-Control: no-cache`。
- 响应 200：`openapi:"3.1.0"` / `info.version` / `paths{}` / `components.schemas{Error,MetricResult,Job,...}` / 每 operation 的 operationId、示例、`x-error-codes`。
- 错误码：INTERNAL_ERROR(500)。
- 验收断言：① info.version == GET /version 的 api_version；② paths 集合与本文档 §1 端点集合完全相等；③ 每个 operationId 唯一且与 `openapi/operationId.lock.json` 一致；④ 每 operation ≥1 个 2xx 示例与 ≥1 个 4xx（引用 Error schema）；⑤ 元测试：删除任一端点示例 → `make api-contract-check` 非 0。
#### API-077 POST /chat/sessions
- 用途：确保当前用户单会话存在；FR-D7；认证 write；同步；operationId `createChatSession`。
- 响应 201（首次）/200（已存在）：`{conversation_id,created,title,window_turns}`；同一用户不会创建第二条。
- 错误码：TOKEN_EXPIRED/TOKEN_REVOKED/MULTIPLE_CREDENTIALS(401)、INSUFFICIENT_SCOPE(403)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收：首次 201；再次 200 且 conversation_id 相同；admin 403；跨用户不可见。

#### API-078 POST /chat/sessions/{session_id}/messages
- 用途：复盘问答（工具取数 + 金额后端填充 + 出站守卫）；FR-D7；认证：write；幂等：支持；同步。
- 请求：path `session_id`；body `message`(必填,1~2000) / `context{period?,round_id?}`；头 `Idempotency-Key`(推荐)。
- 响应 200（JSON）：`conversation_id` / `turn_id` / `message_id` / `answer` / `answer_format` / `citations[]{number,citation_id,label,value,source_endpoint,source_params,definition_version,data_as_of}` / `claims[]{claim_id,text,citation_ids}` / `status` / `degrade_reason` / `degrade_message` / `what_to_do` / `retryable` / `llm_used` / `fallback` / `understanding` / `context_usage` / `timeline[]{seq,kind,phase,call_id?,step?,at,payload}` / `timeline_summary{events,steps,tool_calls,total_ms,complete}` / `timings`。
- SSE 变体：同一路径请求头 `Accept: text/event-stream` 时返回 `text/event-stream`，事件实时依次 `meta`（turn_id/status/llm_used/degrade_reason/timeline_version）→ `step`（图运行中产生即推送，可多次）→ `delta`（`{"text": "分片"}`，可多次）→ `done`（`{"message": ChatMessageOut,"timeline":ChatTimelineSummaryOut}`）；错误发生在流建立前仍走 RFC 7807，流内异常发 `error` 事件。前端按 delta 增量渲染，done 用完整消息补充 citations/来源。
- 错误码：NOT_FOUND(404)、MESSAGE_TOO_LONG(422)、VALIDATION_ERROR(422)、RATE_LIMITED(429)、QUOTA_EXCEEDED(429)、CHAT_TURN_IN_PROGRESS(429，+Retry-After)、LLM_UNAVAILABLE(503)、IDEMPOTENCY_*(409/422)。
- 未完成旧轮次处置（2026-12-07 起）：开启新 turn 前，若本会话存在 `paused` / `awaiting_input` 的旧 turn，则把该旧 turn 置为 `abort`（终结态）并清空 `pending_prompt`，**不可再 resume / clarify**（恢复返回 409 `CHAT_TURN_NOT_RESUMABLE`）；仍在 running 的旧 turn 由在途闸门拦截（429），不会被静默终结。
- 验收断言：① 200 且 answer 非空；② 回答中每个金额都能在 citations 找到来源，且 source_endpoint 可调用返回一致值；③ LLM 关闭（`llm_provider=none`）时金额类问题仍 200 且 answer 金额正确（fallback==true）；④ 出站守卫：测试钩子捕获的出站 payload 不含金额/股东账号；⑤ 跨用户 session → 404；⑥ 同 `Idempotency-Key` 重放返回同一 `turn_id`，不重复调用工具/LLM；⑦ LLM 故障时 `degrade_reason` 非空且模板数字仍正确；⑧ `Accept: text/event-stream` 返回 meta/step*/delta*/done，done.message.answer 与 JSON 版本一致；step.seq 单调；⑨ 存在 paused/awaiting_input 旧轮次时发新消息 → 旧轮次变 abort、`pending_turn` 清空，旧轮次 resume/clarify 返回 409。

#### API-112 GET /chat/conversation
- 用途：读取当前用户唯一对话与分页消息；FR-D7；认证 read；operationId `getChatConversation`。
- 请求：query `limit`(1~100,默认 50) / `before_id`(游标)。
- 响应 200：`{conversation_id,title,summary,turn_count,window_turns,messages[]{message_id,turn_id,role,content,content_json,status,created_at},next_cursor,pending_turn?}`；`pending_turn` 为本会话最新一条 `paused` / `awaiting_input` 轮次（含 `turn_id,status,question,pending_prompt`），无则 `null`；开启新 turn 后旧 pending 轮次被置为 `abort`，不再出现在此字段。
- 错误码：NOT_FOUND(404)、TOKEN_*(401)、INSUFFICIENT_SCOPE(403)、ADMIN_CANNOT_READ_TRADES(403)。

#### API-113 GET /chat/turns/{turn_id}/trace
- 用途：回放单轮完整轨迹；FR-D7；认证 read；operationId `getChatTrace`。
- 响应 200：`{turn,tool_calls[],llm_calls[],events[]ChatTimelineEvent,answer}`。
  - `tool_calls[]`：`seq` / `tool` / `args`（入参）/ `result`（结果）/ `status` / `error_code` / `error_message`（读时取 `result.error_message`）/ `retry_count`（工具层无重试来源，固定 0）/ `row_count` / `result_bytes` / `result_tokens`（读时按 result JSON 估算）/ `latency_ms` / `call_id` / `event_seq` / `event_kind`。
  - `llm_calls[]`：`seq` / `purpose` / `provider` / `model` / `prompt_version` / `request`（输入消息）/ `response`（输出内容）/ `prompt_tokens` / `completion_tokens` / `total_tokens`（供应商实际 usage，可能为 null）/ `prompt_tokens_estimated` / `completion_tokens_estimated`（读时按 request/response 估算）/ `retry_count`（按 `chat_turn_event` 的 `model.thinking.started.retry` 聚合）/ `status` / `error_code` / `error_message`（读时取 `response.error`）/ `latency_ms` / `event_seq` / `event_kind`。
  - 关联字段（读取时派生，不落库、可为 null；不按时间戳猜测）：`tool_calls[].call_id` 取 `tool.call.*` 事件 payload 的 `call_id`，`tool_calls[].event_seq` / `event_kind` 指向对应 `tool.call.succeeded|failed` 事件；`llm_calls[].event_seq` / `event_kind` 按 `purpose+status` 顺序指向对应 `model.thinking.completed` 事件；事件侧反向回填 `ref_type`（`tool_call|llm_call`）与 `ref_id`（调用主键）。旧回合/时间线关闭时由合成时间线建立同样的关联。
  - 报告 turn（`conversation.kind=report`）复用同一查询与聚合；上述派生字段不落库（DB head 保持 `0030_report_auto_prefs`）。
  - token 估算口径：读取时按 request/response/result JSON 计算；CJK 按 1 token/字，其余字符按 3.5 字/token，另加 10% 安全系数与固定 8 token；仅用于可观测性，不是计费口径，不落库。
- 错误码：NOT_FOUND(404)、ADMIN_CANNOT_READ_TRADES(403)、INSUFFICIENT_SCOPE(403)。

#### API-114 POST /chat/turns/{turn_id}/replay
- 用途：回放单轮；FR-D7；认证 write；operationId `replayChatTurn`。
- 请求：body `mode=deterministic|llm|full`（默认 deterministic）/ `persist=false`。
- 响应 200：`{mode,match,diffs[],replayed,status,error}`；`deterministic` 用存储 understanding+工具参数重跑；`llm` 用存储 answer request 重调模型；`full` 用存储 understanding 结果 + tools + answer request。
- 错误码：NOT_FOUND(404)、VALIDATION_ERROR(422)、LLM_UNAVAILABLE(503)、ADMIN_CANNOT_READ_TRADES(403)。

#### API-115 DELETE /chat/conversation
- 用途：用户删除当前用户对话；硬删 `chat_conversation` 并级联删除消息/轮次/工具/LLM/时间线事件；FR-D7；认证 write；幂等；operationId `deleteChatConversation`。
- 响应 204；重复调用 204；删除后 trace/events 404；审计只保留 `chat.conversation.delete` 元数据。
- 错误码：TOKEN_*(401)、INSUFFICIENT_SCOPE(403)、ADMIN_CANNOT_READ_TRADES(403)。

#### API-116 GET /chat/turns/{turn_id}/events
- 用途：读取单轮执行过程时间线（P0-4）；FR-D7；认证 read；同步；operationId `getChatTurnEvents`。
- 请求：path `turn_id`；query `after_seq`(>=0,默认 0) / `limit`(1~100,默认 100)。
- 响应 200：`{items[]{seq,kind,phase,call_id?,step?,at,payload},next_seq,complete,synthetic}`；事件按 `seq` 升序。
- 错误码：NOT_FOUND(404)、TOKEN_*(401)、INSUFFICIENT_SCOPE(403)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① 一次问答后 items 含 understanding/tool/answer/turn 事件且 seq 单调；② `after_seq` 只返回更大 seq；③ 跨用户/删除后 404；④ 事件超过 180 天返回空并由 trace 合成。

#### API-120 GET /chat/capabilities
- 用途：能力发现目录（助手能做什么/怎么问）；FR-D7；认证 read；同步、只读、部署级静态目录（不落库、不联网）。
- 响应 200：`domains[]{code,label,description,intents[]{code,label,definition,examples[],available}}` / `tools[]{tool_id,title,answers,user_examples[],source,trust,available}` / `limits{can_advice,advice_note,external_tools_enabled}` / `suggestions[]`。
- 口径：`domains/intents/examples` 来自 `stock_contracts.chat.catalog`（Intent Catalog）；`tools` 来自已挂 `ToolDataContract` 的 `BUILTIN_SPECS`；`suggestions` 为后端配置的 `SUGGESTION_CASES`，与空态建议 chips 同源。
- 错误码：TOKEN_*(401)、INSUFFICIENT_SCOPE(403)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① 200 且 `suggestions` 非空并与零对话 chips 完全一致；② 每个 `intents[].examples` 非空且能在 catalog 找到；③ `limits.can_advice=false` 且 `advice_note` 非空；④ admin 403、无 token 401；⑤ 响应只读（无 job/写表副作用）。

#### API-122 POST /chat/turns/{turn_id}/stop
- 用途：停止用户当前在途对话（**语义=暂停**，可恢复）；FR-D7；认证 write；幂等；同步；operationId `stopChatTurn`。
- 口径（2026-12-07 起）：`CHAT_CHECKPOINTER_ENABLED=true` 时 turn 保留 LangGraph checkpoint；停止时协作式置位 `cancel_event` + 中断后台 `task`，发送方在独立会话把 turn 置 `paused`（`ChatStatus.PAUSED`）并释放槽位，可随后 `resume` 续跑。关闭 checkpointer 时退化为暂停标记（无断点，不可续跑）。多副本退化为副本内 1 在途。
- 请求：path `turn_id`。
- 响应 200：`{status: paused|already_terminal, already_terminal: bool}`。本在途且属本人 → `paused`；不在途 / 非本人 / 不存在 / 已结束 → 一律 `already_terminal`（不泄露轮次存在性）。兼容旧客户端：`cancelled` 为 `paused` 的别名。
- SSE 流终止：暂停后发送方追加 `step`（`kind=turn.paused`）+ `done`（`message.status=paused`），不再发 `delta`；JSON 路径返回 `status=paused` 的 `ChatMessageOut`。暂停不写 assistant 终结消息（避免恢复后重复）。
- 错误码：TOKEN_*(401)、INSUFFICIENT_SCOPE(403)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① 运行中 stop → 200 `paused`，流以 `turn.paused`+`done(paused)` 收尾，`GET /chat/conversation` 的 `pending_turn.status=paused` 且无 assistant 终结消息，槽位释放（再发不 429）；② 停止已结束/不存在/他人 turn → 200 `already_terminal`；③ 并发第二条 send（首条在途）→ 429 `CHAT_TURN_IN_PROGRESS` + `Retry-After`；④ 轮次执行异常也释放槽位；⑤ 停止后 trace 仍含已产生的工具/LLM/事件日志。
- 编号说明：原独立 `/pause` 别名与 API-122 完全重复，2026-12-07 合并删除；resume / clarify 顺延编号为 API-123 / API-124。

#### API-123 POST /chat/turns/{turn_id}/resume
- 用途：从最近 checkpoint 继续暂停的对话；认证 write；同步（SSE）；operationId `resumeChatTurn`。
- 前置：turn 属本人且 `status ∈ {paused, awaiting_input}`；否则 404 `NOT_FOUND` 或 409 `CHAT_TURN_NOT_RESUMABLE`。
- 请求：path `turn_id`；query `from_seq`（默认 0，仅推 `seq > from_seq` 的 step，去重）。
- 行为：`compiled_graph.aget_state(thread_id=turn_id)` 取断点 → `restore_from_state` 回灌 → `ainvoke(None, config)` 续跑未完成节点 → `persist` 幂等落库（若已落 assistant 消息则跳过）。
- 响应 200：SSE `meta(status=resuming, from_seq)` → `step(seq>from_seq)` → `delta` → `done`；JSON 返回完整 `ChatMessageOut`。
- 错误码：CHAT_TURN_NOT_RESUMABLE(409)、CHAT_TURN_IN_PROGRESS(429+Retry-After)、NOT_FOUND(404)。
- 验收断言：① 暂停轮 resume → done 为 ok/degraded，assistant 消息落库，`pending_turn` 消失；② 他人/不存在 turn → 404；③ 已结束 turn → 409；④ 并发 resume → 429；⑤ 旧 `graph_version` 断点 → 409（提示重新提问）。

#### API-124 POST /chat/turns/{turn_id}/clarify
- 用途：提交澄清补充，`Command(resume={text})` 恢复挂起在 `await_clarification` 的节点并续跑；认证 write；同步（SSE）；operationId `clarifyChatTurn`。
- 请求：path `turn_id`；body `{answer_text: str}`；query `from_seq`。
- 前置：turn `status=awaiting_input`；否则 409 `CHAT_TURN_NOT_RESUMABLE`。
- 澄清上限：最多追问 `CHAT_CLARIFY_MAX_ROUNDS`（默认 2）轮；超限则结束本轮（`abort`）并提示用户重新提问。
- 响应 200：同 API-123 的 SSE/JSON 形态；`done.message.pending_prompt` 在再次挂起时回填。
- 错误码：CHAT_TURN_NOT_RESUMABLE(409)、CHAT_TURN_IN_PROGRESS(429)、NOT_FOUND(404)。
- 验收断言：① 触发澄清的轮次 → 流以 `done(status=awaiting_input, pending_prompt)` 收尾，`GET /chat/conversation.pending_turn.status=awaiting_input`；② clarify 提交 → 续跑至终态并落 assistant 消息；③ 超 2 轮 → abort 并提示重新提问；④ 非 awaiting_input → 409；⑤ 他人 → 404。

### 2.5 板块（2026-10-31 新增）
#### API-087 GET /sectors/overview
- 用途：板块概览（行业三级市值分布/集中度/偏好偏离；概念多归属暴露）；FR-D1；认证：read；同步、只读。
- 请求：query `as_of`(可选，默认最新资产日) / `taxonomy`(industry|concept,默认 industry) / `level`(1|2|3，industry；concept=0) / `parent`(父代码) / `benchmark`(默认设置项) / `limit`(1~500,默认 100)。
- 响应 200：`as_of` / `taxonomy` / `level` / `status`(ok|degraded|stale|insufficient|missing|blocked) / `asset_build_state` / `sector_data_state`(current|stale|missing) / `definition_version` / `sector_dataset_version` / `data_as_of` / `sector_data_as_of` / `benchmark_id` / `benchmark_as_of` / `weight_mode`(additive|overlapping) / `portfolio{total_assets,holding_market_value,equity_market_value,mapped_market_value,unclassified_market_value,non_stock_market_value,coverage,equity_position,holding_count,classified_holding_count,coverage_pct,equity_position_pct,coverage_basis}` / `sectors[]SectorRow` / `others` / `unclassified` / `concentration{method,status,hhi,effective_n,top1_weight,top3_weight,benchmark_hhi,n_sectors}` / `preference{deviation,method,max_overweight,max_underweight,top_overweight[],top_underweight[]}` / `concept{coverage,tagged_market_value,multi_tag_market_value,multi_tag,overlap,hhi_tag,top1_concept,top5_concepts[],caveat,filters,filtered_market_value,filtered_holding_count}` / `missing[]` / `links{dashboard,sectors,attribution}` / `classification_version` / `inputs_hash` / `assumptions`。
- 概念过滤（2026-11-13 additive，P1-3）：仅 `taxonomy=concept` 且用户偏好 `concept_filters.mode != off` 时输出。`filters{mode(off|hide|exclude),applied,excluded[]{code,name,resolved}}`；`applied = mode != off && excluded 非空`；`resolved=false` 表示概念目录中已不存在（悬空 code）。`hide` 只裁剪 `sectors[]`/`top1_concept`/`top5_concepts`/`others`/`n_sectors`，`coverage/overlap/multi_tag/hhi_tag/caveat/tagged/unclassified` 保持**全量**；`exclude` 同 hide 且额外输出 `filtered_market_value`（被排除概念市值合计，可重叠、不宣称可加总）与 `filtered_holding_count`（被排除概念下持仓去重数）。非 off 时 `assumptions.concept_filter_hash` 出现并进入 `inputs_hash`/ETag；`off` 时以上字段全部不出现（严格零变化）。
- `sectors[]`（SectorRow）口径：industry 用 `weight/active_weight/direction`；concept 用 `exposure/overlap`，并携带 additive 字段 `holdings[]{symbol,name}`（该概念下的持仓标的明细，按成分股市值降序；同一标的属于多个概念时每个概念行各计一次，合计可大于持仓数；行业行为 `null`）。
- 错误码：TOKEN_EXPIRED/TOKEN_REVOKED/MULTIPLE_CREDENTIALS(401)、ADMIN_CANNOT_READ_TRADES(403)、UNKNOWN_QUERY_PARAM(400)、VALIDATION_ERROR(422)、UNKNOWN_BENCHMARK(422)。降级码走 200 `missing[].code`（`SECTOR_*` 22 码，不新增 ErrorCode；概念过滤新增 `SECTOR_CONCEPT_FILTER_APPLIED`/`SECTOR_CONCEPT_FILTER_UNRESOLVED`）。
- ETag：`W/"<as_of>-<sector_checksum>-<inputs_hash 前 16 位>"`。中间段为板块数据源 provenance 中 `sha256:` 标记后、`#` 前部分的前 16 位；replay/缓存源 provenance 不含 `sha256:` 时该段为空（出现连续 `--`，如 `W/"2026-11-12--d1295be24206a430"`），属正常形态。末段为 `inputs_hash` 前 16 位（含资产/持仓指纹）；概念过滤非 off 时 `inputs_hash` 追加 `concept_filter_hash`（ETag 随之变化），并带 `Cache-Control: private, no-cache`（off 不加，避免默认行为变化）；`If-None-Match` 命中 → 304 空 body。
- 验收断言：① 行业互斥分区 `Σ sector.market_value + unclassified == equity_market_value`，`Σ weight == 1`（差 ≤ n/2 units）；② 概念 `Σ exposure > 1` 时 `caveat` 非空且 `weight_mode=="overlapping"`；③ 未同步 → 200 + `sector_data_state="missing"` + 数字全 `null`；④ `coverage<0.90` → `status="insufficient"` + `hhi=null`；⑤ 未来 `as_of`/`level`/`taxonomy` 非法 → 422；`benchmark=nope` → 422 UNKNOWN_BENCHMARK；⑥ 前后 `job/asset_daily/sector_member` 计数不变（只读）；⑦ concept 每个 `sectors[]` 行 `holdings[].symbol` 均为该概念成分且 `len(holdings)==holding_count`，多归属标的在各概念行重复出现（行业行 `holdings=null`）；⑧ 偏好 `hide/exclude` 后行/TopN/`n_sectors` 不含被排除概念、`coverage/overlap/caveat` 不变，`exclude` 的 `filtered_market_value`/`filtered_holding_count` 与手算一致，悬空 code → `resolved=false` + `SECTOR_CONCEPT_FILTER_UNRESOLVED`，ETag 变化且带 `Cache-Control: private, no-cache`；`off` 时无 `filters`/无 `assumptions.concept_filter_hash`/ETag 不变。
#### API-088 GET /sectors
- 用途：板块目录树（行业多级/概念列表），供筛选、面包屑、三级钻取与深链参数校验；FR-D1；认证：read；同步、只读、公共数据。
- 请求：query `taxonomy`(industry|concept,默认 industry) / `level`(1|2|3；concept=0) / `parent`(父代码) / `q`(1~32 名称包含) / `active_only`(默认 true) / `limit`(1~200,默认 50) / `cursor`。
- 响应 200：`as_of` / `taxonomy` / `catalog_version`(16 hex) / `sector_data_state` / `items[]{sector_code,sector_name,taxonomy,level,parent_code,path[],member_count,source(sw|em),classification_version,is_active}` / `next_cursor` / `has_more` / `missing[]`。
- 错误码：401、ADMIN_CANNOT_READ_TRADES(403)、UNKNOWN_QUERY_PARAM(400)、VALIDATION_ERROR(422)、INVALID_CURSOR(400)。
- 验收断言：① 目录未同步 → 200 + `items=[]` + `catalog_version=null` + `SECTOR_DATA_MISSING`；② `items` 按 `(level, sector_code)` 升序，L3 的 `path` 恰 3 层；③ L1/L2 `member_count` 为后代 L3 成分去重求和；④ `is_active=false` 默认不返回；⑤ 损坏 cursor → 400 INVALID_CURSOR；⑥ admin 403、无 token 401。

### 2.6 回合洞察、人工理由与超卖修订（已实现）

> 设计依据：[FIFO 回合分析增强设计 v1.0](../2026-11-04-fifo-round-insights.md)（§4 数据模型、§6 API、§8 验收）。
> 状态：**API-090~095 已实现并验收（2026-11-05/09）**；API-107~109（超卖人工修订）于 2026-11-15 实现并验收。OpenAPI 快照、SDK、§6 用例、隔离矩阵与 DEV-PLAN 已同步。
> **路由顺序**：`GET /rounds/insights` 必须注册在 `GET /rounds/{round_id}` 之前（FastAPI 按注册序匹配），否则会被动态路由吞掉；前端静态路由同理。

#### API-090 PUT /trades/{trade_id}/reason
- 用途：新增/更新一笔买入/卖出理由；FR-D4；认证：write；幂等：支持（按 `trade_dedupe_key`）；同步；operationId `upsertTradeReason`。
- 请求：header `If-Match` 更新时必填（理由 version）；body `reason_code`(必填,枚举) / `reason_text`(≤500) / `emotion_code`(可选) / `tags`(≤8,每个≤16字)；**不接收 `annotated_at`**（服务端 Clock）。
- 响应 201/200：`{trade_id, trade_dedupe_key, side, reason_code, reason_label, reason_text, emotion_code, tags, annotated_at, late_annotated, version, updated_at, etag}`；`late_annotated` 服务端计算。
- 错误码：NOT_FOUND(404)、VALIDATION_ERROR(422)、VERSION_CONFLICT(409)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收：201/200；If-Match 旧值 409；跨用户 404；理由写入后 `/trades` ETag 变化（理由 version 纳入）；审计无 reason_text 明文；重导入后按 dedupe_key 仍关联。

#### API-091 DELETE /trades/{trade_id}/reason
- 用途：软删理由；FR-D4；认证：write；幂等：幂等；同步；operationId `deleteTradeReason`。
- 请求：path only；可选 `If-Match`。
- 响应 204（无 body）；重复删除 204。
- 错误码：NOT_FOUND(404)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收：204；列表/详情不再返回；跨用户 404；审计存在。

#### API-092 GET /rounds/insights
- 用途：回合洞察列表 + 汇总；FR-R1/R8；认证 read；同步；operationId `listRoundInsights`。
- 请求 query：`period`（默认 close_date 归属）/`bucket=all|scalp|short|position|long`/`flag`（`bottom_buy`、`stop_loss_sold_early`、`profit_sold_early`、`sold_too_early`、`drawdown`、`intraday_t`、`swing_t`、`intraday_rebalance_out`、`intraday_rebalance_in`、`reason_missing`、`horizon_pending`、`corporate_action`）/`has_reason`/`reason_code`/`security_code`/`security_type`（`stock`/`fund`/`convertible_bond`/`other`，逗号分隔或重复参数；缺省不过滤，非法值 422）/`sort`（combined_20、buy_excess_20、sell_avoid_20、close_date 及负向）/`limit`/`cursor`/`include_summary`。
- 响应 200：`period`、`period_basis`、`definition_version`、`bucket_basis="round"`、`data_as_of`、`ranking_as_of`、`benchmark_id`、`basis="benchmark_excess_20d"`、`item_total`、`summary{swing,fill_swing,holding_by_pnl,addon,sell_fly,reason_coverage,ranking,flag_round_counts,pending}`、`items[]`、`next_cursor`、`has_more`、`missing[]`、`assumptions`、`disclaimer`、`flag_glossary[]`、`flag_config{window_trading_days,near_equal_tolerance_pct,chase_margin_pct,stop_loss_margin_pct,short_term_margin_pct,flags_hash,is_default,stale}`（additive，2026-11-13：用户生效阈值；列表页与 `items[]` 各带一份，`stale` 恒 false，重算提示见 API-093）。
- 旗标词表（2026-11-12，breaking）：`flag_glossary[]` 由 `stock_core.insights.flags` 单点维护，覆盖 `items[].flags` 的 8 个回合旗标（`bottom_buy`/`stop_loss_sold_early`/`profit_sold_early`/`drawdown`/`intraday_t`/`swing_t`/`intraday_rebalance_out`/`intraday_rebalance_in`）与 `?flag=` 的 4 个查询别名（`sold_too_early`/`reason_missing`/`horizon_pending`/`corporate_action`），每项含 `code/label_zh/label_en/description_zh/description_en/kind`（`kind=item_flag|filter_alias`）。列表与详情同源返回，前端零口径直接渲染。旧码 `addon`/`dip_sequence`/`below_avg`/`continued_decline`/`profit_taking`/`profit_take_fly`/`stop_loss_rebound`/`rising_sell_sequence`/`full_exit`/`partial_exit`/`same_day` 与别名 `addon_decline` 不再输出。
- 加仓口径（2026-11-08；2026-11-12 收缩）：加仓 = **买入前该标的已有持仓**（按 FIFO 稳定序 `(trade_date, line_no, summary, quantity, price, id)` 推演，同日多笔以流水文件行号为准）。回合从 0 股开启，因此开仓笔永远不是加仓。加仓/加仓后下跌仅保留在 `summary.addon`（`count`/`declined_after_addon`/`declined_pct`）的内部口径，**不再输出为 `items[].flags`**。
- 证券类型筛选（2026-11-08，2026-11-15 修订）：类型由代码区段判定（`stock_platform.symbols`），名称含「货币」的标的归入 `fund`（不再依赖已删除的 `money_fund_balance_units`）；国债/企业债及无法识别的标的统一归入 `other`。四类互斥且**完备**（四类计数之和恒等于全量回合，单测/API 测试双重断言），任何标的都不会因分类不出来而从筛选项中消失。筛选作用于 `items`，`summary`/`item_total`/`fill_swing` 全部基于过滤后的集合计算。
- 卖飞金额（2026-11-12 移除）：带符号原值、绝对值串与少赚/多赚标签等反事实金额字段因统计意义不足，已从 `summary.sell_fly` 与 `items[]` 一并删除；卖飞只保留计数（`profit_take_fly`/`stop_loss_rebound`）与占比（`fly_pct`）。
- 统计单位（AC-S3）：`bucket_basis="round"` 表示 `summary.swing` 的 `closed/scalp/short/position/long` 以**回合**为单位；`summary.fill_swing` 是**fill 级**波段配对（`bucket_basis="fill"`），字段 `pairs/win_rate_pct/avg_holding_trading_days/avg_pnl_display/total_pnl_display`，两种单位**不可相加**（页面必须标注）。
- 旗标回合计数（2026-11-12，additive）：`summary.flag_round_counts[]` 覆盖词表全部 8 个回合旗标 `{flag,count}`，顺序沿用 `ITEM_FLAG_CODES`（`bottom_buy`、`stop_loss_sold_early`、`profit_sold_early`、`drawdown`、`intraday_t`、`swing_t`、`intraday_rebalance_out`、`intraday_rebalance_in`），`count` 是筛选后**全量回合**中 `items[].flags` 含该旗标的回合数，同一回合只计一次、不累加次数，0 也返回。数据质量/缺口三态（`reason_missing`/`horizon_pending`/`corporate_action`）是查询别名而非行为旗标，不进入该数组，仍由 `quality`/`pending` 与筛选参数承载。列表接口是游标分页（默认 `limit=50`），前端只能看到当前页 `items`，累加会少计，因此必须由后端在 `_summary`（分页切片之前）聚合；`summary` 本身不随 `cursor` 变化。
- 持有期分桶（2026-11-12，breaking）：`bucket` 由三档改为四档，按**交易日**闭区间划分：超短线 `0–3`（口径 1–3 日）、短线 `4–10`、中线 `11–126`、长线 `≥127`；非 closed 或缺日历为 `unknown`。换算按 5 交易日/周、约 21 交易日/月：126 交易日 ≈ 6 个月。口径空档处理：① 10–21 交易日（约 2 周–1 个月）归入中线，保持短线严格止于 10 日；② 3–6 个月（63–126 交易日）归入中线，即中线取「1 个月–6 个月」延伸口径，长线从超过 6 个月起算（保守口径的 1 年起算为长线子集）。`definition_version` 随之升为 `1.1`；旧版 `short/swing/trend` 值不再返回，调用方需同步映射。
- 回合状态（2026-11-12，breaking，`definition_version=1.2`）：`items[].flags` 只保留目标清单内的状态，并新增固定三键 `items[].status_counts`（整数，缺省为 0）承载计数：
  - `bottom_buy`（抄底，计数）：回合内买入账单命中「即时抄底」或「短期抄底」账单旗标的**账单个数**，同一账单同时命中两者只计 1 次。
  - `stop_loss_sold_early` / `profit_sold_early`（止损卖飞 / 止盈卖飞，计数）：回合内卖出账单命中「短期卖飞」账单旗标后，用**含费净卖价**与**卖出前持仓含费均价**分侧；净卖价 ≤ 均价归止损侧（**等号归止损侧**），严格高于归止盈侧；成本缺失/负成本不分侧。
  - `drawdown`（收益回撤，布尔）：回合内按数量加权的平均卖出价 < 区间最高收盘 × 95%（**严格**）；区间为「首笔买入日（含）至末笔卖出日（不含）」，即排除卖出当日。
  - `intraday_t`（日内做T，布尔）：同一交易日内先部分卖出（卖出数量严格小于卖出前持仓）再买入同一证券。
  - `swing_t`（波段做T，布尔）：回合内部分卖出后在更晚交易日再买入；同一笔卖出当日已被买入配对的（日内做T）不重复计入。
  - `intraday_rebalance_out` / `intraday_rebalance_in`（日内调仓卖出/买入，布尔）：回合内先卖出当前证券、同日再买入其它证券 / 先卖出其它证券、同日再买入当前证券。判定范围为**当前用户同日全部流水、不按账户切分**（退化口径：所有账户合并为一条时间线），但对手方只认**真实二级市场证券成交**（2026-11-12 收紧）：`CASH` 资金行（转账/费用/利息/红利税补缴）、公司行动（分红/送转/配股）、新股申购都不算「买入/卖出其它证券」（2026-11-15 起货基不再单独占「货基余额」字段：资产口径把货基份额按 1.0000 折算进现金、不进 FIFO；但其申赎仍计入对手方）；只判方向与全局行序，不要求金额匹配（清仓换股仍计为调仓卖出）。
  - `sold_too_early`（别名）= `stop_loss_sold_early > 0 或 profit_sold_early > 0`；`reason_missing`/`horizon_pending`/`corporate_action` 三个别名口径不变。
  - 账单级旗标（即时抄底/短期抄底/短期卖飞）在洞察读路径内联重算，行情回看比账单最早交易日多取 45 天，与账单旗标月度构建同口径。
- 盈亏 × 持有期（2026-11-10，additive）：`summary.holding_by_pnl{flat_tolerance_display, classes[]}` 为「持有期分布」图表数据源。`classes[]` **恒定三条**、顺序 `loss → flat → win`，每项 `code`(`loss|flat|win`)/`label`(亏损/保本/盈利)/`count`/`avg_holding_trading_days`(一位小数串或 null)/`avg_holding_trading_days_x10`(交易日 × 10 的定点整数，供图表直接用；与展示串同源)。**盈亏判定与「保本」容差在后端**：`|pnl| ≤ flat_tolerance_display`（常量 `stock_core.insights.aggregate.PNL_FLAT_TOLERANCE_UNITS`，默认 100.00 元，边界含在内）即保本；前端不得重算分类或容差。无样本的类别仍返回（`count=0`、均值为 `null`，不输出 0）；`Σcount` 恒等于 `summary.swing.closed`。
- `items[]` 关键字段（实现口径，详见设计 §6.3/附录 C）：`round_id/security_code/status/open_date/close_date/holding_days_legacy/holding_trading_days/bucket/pnl/return_rate_pct/buy_trade/sell_trade/buy_excess_pct/sell_avoid_pct/combined_pct/rank/quadrant/flags[]/status_counts{}/quality[]`；`buy_trade`/`sell_trade` = `trade_id/date/price_display/quantity_display/amount_display/reason/reason_label/forward{"5","10","20"}`，其中每档前瞻含 `horizon/status/base_shifted/b0_pct/b0_net_pct/b1_pct/b2_pct/b3_pct/max_close_display/min_close_display/price_jump_review`。
- 错误码：INVALID_PERIOD(422)、VALIDATION_ERROR(422)、UNKNOWN_QUERY_PARAM(400)、INVALID_SORT_FIELD(400)、INVALID_CURSOR(400)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收：`/rounds/insights` 返回 200（非动态路由 404）；所有数值有 `_pct/_display/label`；缺失 null 不 0；n<30 不排名；`sort` 白名单；summary 不随 cursor 变化；跨用户仅本人；`holding_by_pnl.classes` 恒三条且 `Σcount == swing.closed`，保本边界 `|pnl| == flat_tolerance_display` 归入保本。

#### API-093 GET /rounds/{round_id}/insights
- 用途：单回合逐笔理由/前瞻/标签/排序详情；FR-R8；认证 read；同步；operationId `getRoundInsight`。
- 响应 200：回合基础 + `holding_trading_days` + `fills[]{fill_id,sequence,buy,sell,quantity_display,pnl_display,open_date,close_date,holding_trading_days,bucket}` + 每笔 buy/sell `reason` + `forward{5,10,20}` + `flags` + `status_counts{}` + `ranking` + `quality[]` + `data_as_of` + `flag_glossary[]`（与 API-092 同源同序，供详情页末尾渲染旗标说明）+ `trade_flag_glossary[]`（按**当前生效阈值**渲染的 20 码账单旗标文案）+ `flag_config{...}`（additive，2026-11-13；`stale=true` 表示该回合账单仍存在旧 `flags_hash` 行，需重算后才是新阈值结果）。`fills[].holding_trading_days/bucket` 用真实交易日历，与回合级 `bucket` 同一口径。
- 错误码：NOT_FOUND(404)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收：字段齐全；跨用户 404；理由/前瞻逐笔可追溯；不混旧 `holding_days` 与真实 TD。

#### API-094 POST /rounds/insights/refresh
- 用途：手动补算/失效重算前瞻收益；FR-R8；认证 write；幂等：**必需**（Idempotency-Key）；同步/异步；operationId `refreshRoundInsights`。
- 请求：header `Idempotency-Key`；body `period`(可选)/`scope="missing"`（默认；`all` 仅内部维护）。
- 响应 200：`{computed,skipped,pending,no_calendar,no_bar,corporate_action,divisor_missing,data_as_of}`；预估 >5000 trade → 202 + `{job_id,type,status,links}` + `Location: /api/v1/jobs/{job_id}`。
- 错误码：VALIDATION_ERROR(422)、IDEMPOTENCY_KEY_REUSED(422)、IDEMPOTENCY_IN_PROGRESS(409)、JOB_ALREADY_RUNNING(409)、QUOTA_EXCEEDED(429)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收：同 key 重放同一结果；并发单飞；只读行情缓存不联网；`data_as_of` 用 daily_bar 最大日；202 时 job 可查。

#### API-095 GET /dashboard/trade-flags
- 用途：看板两张账单旗标图表的数据源；只读 `review.trade_flag`（当前 `definition_version`），不重算、不联网、不建 job；operationId `getDashboardTradeFlags`。
- 请求 query：`months` ∈ `6|12|24`（默认 6）。
- 口径：**完整月** = 服务端业务日（东八区）所在月之前、已自然结束的日历月；最新完整月固定为上一个月；区间连续 N 个月（升序，缺失月份显式 0）。
- 响应 200：`{window_months,start_month,end_month,latest_complete_month,months_basis,definition_version,has_data,has_flag_data,has_state_data,series[],state_series[],total_labels,items[],months_without_data[],stale_months[],flag_config{window_trading_days,near_equal_tolerance_pct,chase_margin_pct,stop_loss_margin_pct,short_term_margin_pct,flags_hash,is_default,stale},has_return_data,return_basis,return_labels}`。
  - **用户阈值（additive，2026-11-13）**：`flag_config` 回显该用户生效的 4 个 bps 阈值 + 窗口 + `flags_hash` + `is_default`；`flags[]`/`states[]` 只统计 `review.trade_flag.flags_hash` 等于当前生效指纹的行。`stale_months[]` = 区间内「有旗标行（当前 `definition_version`）但没有当前指纹行」的月份（阈值改过但未重算），与 `months_without_data[]`（完全没有旗标行）区分开；`buy_count/sell_count` 与阈值无关，不受过滤影响。
  - `series[]`（折线口径）：`{code,label_zh,label_en,side,lookahead}`（买侧 4 个：`chase/instant_bottom/short_term_bottom/short_term_underwater`；卖侧 5 个：`stop_loss/sell_drawdown/instant_top/short_term_top/short_term_sold_early`）。
  - `state_series[]`（柱状图口径）：买卖两侧的**互斥**状态——买侧 4 个 `first_entry/addon_average/addon_dip/addon_chase`；卖侧 6 个 `reduce_breakeven/reduce_profit/reduce_loss/full_exit_breakeven/full_exit_profit/full_exit_loss`。
  - `items[]`：`{month,label,buy_count,sell_count,flags[]{code,count},states[]{code,count},monthly_return{...}}`；`buy_count/sell_count` = 当月去重账单数；`flags[]`/`states[]` 的 `count` = 当月 `status='hit'` 的账单数（同一账单可命中多个趋势旗标，分别计数；`states[]` 每侧状态互斥）。
  - **口径**：`definition_version` 当前为 `1.4`（2026-11-12：新增 `short_term_underwater`=短期被套、`short_term_sold_early`=短期卖飞、`sell_drawdown`=回撤，词表共 20 码；`short_term_win` 更名 `short_term_bottom`=短期抄底，不保留旧 code 别名；`stop_loss` 增加「净卖价严格低于持仓均价」条件，破位但价格不低于均价的部分由 `sell_drawdown` 承接；即时类与短期类共用 `SHORT_TERM_MARGIN_BPS`=500，`INSTANT_MARGIN_BPS` 已删除，判据数值不变；含费均价改为按 `amount`（已含费）只计一次费用，不再叠加佣金/印花税/其他费；零成本持仓视为有效成本）。新版定义只读取/聚合当前 `definition_version` 的账单旗标行，历史月份需按月重建后才会以新码/新文案返回。买侧 `first_entry` 只在买入前持仓为 0 时命中；`addon_*` 只对非首次买入成立。卖侧清仓时 `reduce_*` 降为 `not_applicable/full_exit`，由 `full_exit_breakeven/profit/loss` 三选一接管，清仓与减仓互斥；`full_exit` 仍记录清仓事实，但不参与柱状图叠放。
  - **止损 / 回撤判据（2026-11-12）**：两者共用「含费净卖价低于卖出前 5 个行情日最低收盘价 1% 以上」的破位条件；`stop_loss` 另需净卖价**严格低于**卖出前持仓含费均价，`sell_drawdown` 要求净卖价**不低于**均价。恰等于均价归入回撤（不归止损）。**成本三态**：`0`（零成本持仓，如纯送转/红利再投）视为有效成本——止损恒不命中（净卖价不可能为负），回撤按破位正常命中，减仓/清仓按「高于成本」判为盈利型；`None` 表示无持仓（`reason=no_position`）或成本缺失（`reason=no_cost_basis`），`< 0` 表示数据异常（`reason=invalid_cost_basis`），后两类均以 `no_cost_basis` 状态透出、不参与止盈/止损判定。
  - **短期事后旗标判据**：`short_term_underwater` = 买入后连续 5 个行情日（不含当日）**每个**交易日收盘价都低于含费净买价（任一日收盘价不低于净买价即不命中，持平不算负收益）；`short_term_sold_early` = 含费净卖价低于卖出后第 5 个行情日收盘价的 5% 以上（严格大于 5%，恰低 5% 不命中）；两者均使用未来行情，窗口未走完时状态为 `pending`。
  - **残余口径**：两侧叠放合计理论上严格等于该侧笔数，唯一已知残余是「已有持仓但成本不可得」的买入（`addon_*=no_cost_basis`，既非首次建仓也非加仓三态）与「无持仓卖出」（`reduce_*=not_applicable/no_position`）；接口如实按原状态计数，禁止并入任一状态类别。
  - `has_data` = 区间内有任何买卖笔数；`has_flag_data` = 任一月任一趋势旗标 count > 0；`has_state_data` = 任一月任一互斥状态 count > 0；图表按各自数据判空，不得画空白坐标轴。
  - **单月收益（additive，2026-11-10）**：`items[].monthly_return = {month,value_bp,pct,display,sign,available,days,partial,note,amount,amount_display}`。口径 = 当前资产口径版本（`asset_build_state.definition_version`）的 `asset_daily.daily_return_units` 在自然月内复利（TWR，已剔除出入金）；`value_bp` 为基点整数（2.35% → 235，供图表柱高）；`pct`/`display` 为后端定点串（`2.35%`/`+2.35%`）；`sign ∈ pos|neg|flat|none`。**无可用日收益的月份显式 `value_bp=0`（图上 0 高度）且 `available=false`、`pct/display=null`、`sign=none`、`amount/amount_display=null`，禁止用 0 冒充 0% 收益或 0 金额**；`partial=true` 表示资产表未覆盖整月（按已覆盖区间复利），`note` 为后端说明文案。**金额（additive，2026-11-10）**：`amount` = 当月每日 `asset_daily.daily_pnl_units` 的累加（**已剔除出入金**：daily_pnl 只剔除资金划转，分红/打新等投资损益仍计入），两位小数定点串；`amount_display` 为千分位展示串；与收益率同源同日行，blocked 行与非当前口径版本行不参与累加。顶层 `has_return_data`、`return_basis`（口径说明，前端展示在图表上方：两者均已剔除出入金）、`return_labels`（`pos/neg/none` 图例文案）、`return_metric_labels`（tooltip 指标名：`return`=收益率、`amount`=金额）均由后端给出。
  - **为什么不复用 `/nav` 月度 TWR**：`nav_daily` 是 `GET /nav` 的派生缓存——只覆盖被请求过的日期（按月稀疏），每次请求都会按本次区间重建点集、并在同事务内清理区间内不属于本次点集的陈旧行，点集随请求区间变化，因此不能作为稳定的月度收益序列数据源（该理由取决于派生缓存的写入方式，不依赖 `/nav` 的收益口径是否正确，口径修复后仍成立）；指标目录（18 项）不含月度收益率指标。资产日表逐日收益是看板回撤族已使用的 TWR 数据源，按月复利结果唯一。
- 错误码：VALIDATION_ERROR(422，`months` 非 6/12/24)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收：`months=6/12/24` 月边界正确（跨年）；只返回本人数据；未构建月份显式 0 且列入 `months_without_data`；旧指纹月份旗标计数为 0 且列入 `stale_months`、笔数不受影响；`flag_config` 回显生效阈值与 `flags_hash`；`states[]` 每侧状态互斥（买侧首次建仓与加仓互斥、卖侧清仓与减仓互斥）；只读（调用前后表行数不变）；单月收益按日收益复利且符号/展示串由后端给出，无资产行月份 `available=false`+`value_bp=0`+`amount=null`，blocked/旧口径版本行不参与复利与金额累加，覆盖不足标 `partial`；金额为 `daily_pnl` 当月累加（已剔出入金，含分红/打新损益）。
#### API-107 GET /trades/{trade_id}/oversell-revision（2026-11-15 超卖人工修订）
- 用途：查询一笔卖出仍未配对的数量与人工修订状态，供回合/流水页发起补录；operationId `getOversellRevision`；认证 read；同步只读。
- 响应 200：`sell{trade_id,trade_date,security_code,security_name,quantity,amount,oversell_quantity,note}` / `status ∈ none|revised|superseded|not_oversell` / `cost` / `is_new_stock` / `cash_trade` / `buy_trade` / `round_id`。`none`=可修订；`revised`=已有注入行；`superseded`=真实账单已覆盖注入行；`not_oversell`=无需修订。
- 错误码：NOT_FOUND(404)、VALIDATION_ERROR(422)、ADMIN_CANNOT_READ_TRADES(403)、INSUFFICIENT_SCOPE(403)。
- 验收：纯超卖卖出返回未配对数量=卖出数量；非超卖/买入/跨用户 404 或明确状态；只读不改行。

#### API-108 PUT /trades/{trade_id}/oversell-revision（2026-11-15 超卖人工修订）
- 用途：补录/覆盖该卖出未配对部分的总成本；服务端在同一事务内注入一条资金腿 + 一条无费用买入腿（`revision_of=<sell_id>`），再派发回合/资产重算；operationId `upsertOversellRevision`；认证 write；幂等：支持（同一卖出至多一条修订，重复 PUT 更新注入行不叠加）。
- 请求：body `cost`（正数定点字符串，2 位小数）/ `is_new_stock`（bool，默认 false；true 时注入买入腿 `category=new_stock`，打新损益进账户级桶）。
- 响应 200：`{revision{...同 API-107}, rebuild_job_id, assets_job_id}`；注入行以 `note` 标明人工修订，不混入真实成交。
- 口径：注入买入腿排在卖出之前参与 FIFO；部分超卖只补未配对数量，修订后回合转 closed，`pnl = 卖款 −（原有成本 + 修订成本）`；`is_new_stock` 只影响分类与归因桶，不改变现金/成本金额。
- 错误码：NOT_FOUND(404)、VALIDATION_ERROR(422)、JOB_ALREADY_RUNNING(409)、QUOTA_EXCEEDED(429)、ADMIN_CANNOT_READ_TRADES(403)、INSUFFICIENT_SCOPE(403)。
- 验收：注入两条腿字段/来源/去重键正确；重复 PUT 不叠加；非超卖/买入/跨账号 422/404；重算后回合 closed 且 pnl 等于卖款减修订成本。

#### API-109 DELETE /trades/{trade_id}/oversell-revision（2026-11-15 超卖人工修订）
- 用途：撤回人工修订（软删注入的两条行），恢复超卖状态并派发重算；operationId `deleteOversellRevision`；认证 write；幂等：幂等（重复删除 200 同状态）。
- 响应 200：`{revision{status:"none",...}, rebuild_job_id, assets_job_id}`。
- 口径：只软删 `revision_of` 指向该卖出的注入行；真实账单行与其他批次不被误删；撤回后回合/资产按原超卖口径重算。
- 错误码：NOT_FOUND(404)、VALIDATION_ERROR(422)、JOB_ALREADY_RUNNING(409)、QUOTA_EXCEEDED(429)、ADMIN_CANNOT_READ_TRADES(403)、INSUFFICIENT_SCOPE(403)。
- 验收：删除后注入行不可见、超卖数量恢复；重复删除幂等；跨用户 404；区间覆盖/撤销批次不误删注入行。

#### API-055 GET /settings · API-096 PATCH /settings（2026-11-13 用户偏好 v2.1；2026-11-22 增 `llm` 组）
- 用途：读取/局部更新用户偏好（外观与显示、账单旗标阈值与窗口、行情时段、概念板块过滤、助手模型）；operationId `getSettings` / `patchSettings`。
- `GET` 响应 200：`{version,updated_at,appearance{theme,density,trend},bill_flags{near_equal_tolerance_pct,chase_margin_pct,stop_loss_margin_pct,short_term_margin_pct,window_trading_days,flags_hash,is_default},market_sessions{sessions[{open,close}],data_ready_after,session_notice_enabled,timezone},concept_filters{mode,excluded[{code,name,resolved}]},llm{provider,model,enabled,default_provider,default_model,providers[{id,name,available,models[]}]},benchmark_id,privacy_flags}`；阈值一律百分比串、窗口为十进制整数字符串；无 `user_setting` 行时返回默认视图（`version=1`、`updated_at=null`）。响应头 `ETag: W/"<version>"`，支持 `If-None-Match` → 304。
- `llm` 组（2026-11-22 动态切换）：`provider`/`model` 为用户原始选择，**空字符串 = 跟随部署默认**（`default_provider`/`default_model` 来自 `config/llm_providers.json`）；`enabled` 为部署 LLM 开关（`LLM_PROVIDER=none/local` 时 false）；`providers[].available` 表示该供应商 API key 环境变量已配置（**不含** base_url / api_key_env / key 本身）。
- `PATCH` 请求：header `If-Match: W/"<int>"`（必填，`*`/缺失/非法 422）、可选 `Idempotency-Key`；body 为五组任意子集：typed 列只更新出现键、`null` 恢复默认；JSONB 按 RFC 7396 合并（`null` 删键、数组整体替换）；顶层组 `null` 整组重置；未知键/只读键（`benchmark_id`/`privacy_flags`/`timezone`/`flags_hash`/`is_default`）422；空 body 422；值全等于当前 → 200 不 bump（`X-Settings-Changed: false`）。
- `llm` 组写规则：`provider` 与 `model` 必须**同时提交**（值或同时 `null` 恢复默认），只给一个 422；取值必须命中目录（provider 存在且 model 属于该 provider），否则 422 `llm.provider`/`llm.model`；保存后下一条聊天消息即按新模型路由（无需重启）。
- 并发：`UPDATE ... WHERE user_id=:uid AND version=:expected` 单条 CAS；首次缺行 `INSERT ... ON CONFLICT DO NOTHING` 后 version=2；旧版本 409 `VERSION_CONFLICT`。`Idempotency-Key` 重放返回缓存 body，`Idempotency-Replayed: true`；请求指纹含 If-Match + body。
- 审计：有实际变更才写 `audit_log(action="settings.patch", meta={changed[],from_version,to_version})`。
- 错误码：VALIDATION_ERROR(422)、VERSION_CONFLICT(409)、IDEMPOTENCY_KEY_REUSED(422)、IDEMPOTENCY_IN_PROGRESS(409)、INSUFFICIENT_SCOPE(403)。

#### API-097 POST /settings/trade-flags/rebuild（2026-11-13 用户偏好 P1）

- 用途：按**当前生效阈值**重建账单旗标；operationId `rebuildTradeFlags`；worker `rebuild_trade_flags` 逐月「先删后插」，每行落当前 `flags_hash`。
- 请求：header `Idempotency-Key`（必填 16~128）、body `{scope:"all"|"months", months:["YYYY-MM",...], mode:"auto"|"full"}`。
  - `scope=months`：必须给 `months`；`YYYY-MM` 格式/去重后 ≤120，否则 422。
  - `scope=all`：覆盖首笔交易月到最近交易月，服务端只取最近 120 个月（超出在 job result 标 `truncated=true`）；此时传 `months` 422。
  - `mode=full`（缺省，兼容旧调用）：按 scope 全时段/指定月覆盖重建。
  - `mode=auto`（仅 `scope=all`，否则 422）：当前口径无行或存在旧 `definition_version` 行 → 全时段重建；否则只重建「`status=pending` 且未来行情已覆盖」的月份；无可更新月份 → job 成功空跑（`result.no_op=true`、`months=[]`）。
- 响应 202：`{job_id,type:"rebuild_trade_flags",status:"pending",links{self,events}}` + `Location: /api/v1/jobs/{job_id}` + `Retry-After: 1`；同参数复用已有任务 → `X-Job-Reused: true`；同 scope 异参 → 409 `JOB_ALREADY_RUNNING`；配额超限 429。
- 幂等：`Idempotency-Key` 重放返回缓存 body（`Idempotency-Replayed: true`）；请求指纹含规范化后的 `scope+months`。
- 口径：`DEFINITION_VERSION` 不升；重建范围只覆盖所选月份（区间外月份保留旧指纹，仍会出现在 API-095 `stale_months[]`）；不改写偏好本身（阈值仍走 API-096）。
- 错误码：VALIDATION_ERROR(422)、JOB_ALREADY_RUNNING(409)、IDEMPOTENCY_KEY_REUSED(422)、IDEMPOTENCY_IN_PROGRESS(409)、INSUFFICIENT_SCOPE(403)、RATE_LIMITED(429)。

#### API-110 POST /settings/reset-bill-data（2026-11-19 重置账单数据）

- 用途：清空**本人** `ledger` 与 `review` schema 的业务数据（账单/历史/隔离行/对账/汇总规则/导入批次与模板/回合/净值/资产/指标/旗标/理由/前瞻收益），用于从头重导；operationId `resetBillData`。
- 请求：无 body；header `Idempotency-Key`（必填 16~128）；需 write scope；admin 调用 403 `ADMIN_CANNOT_READ_TRADES`。
- 响应 200：`{deleted:{<table>:<行数>,...}, total}`，`deleted` 只列实际删除行数 > 0 的表；无数据时为 `{}` + `total=0`。
- 删除顺序：先子表后父表（`metric_dependency`→`metric_result`、`round_fill`→`round`、`trade_history`→`trade`），单事务内完成，任一失败整体回滚。
- 不可撤销：前端必须二次确认；服务端不提供备份/恢复。
- 幂等：`Idempotency-Key` 重放返回首次删除计数（`Idempotency-Replayed: true`）。
- 审计：`audit_log(action="settings.reset_bill_data", meta={deleted,total})`。
- 错误码：VALIDATION_ERROR(422)、IDEMPOTENCY_KEY_REUSED(422)、IDEMPOTENCY_IN_PROGRESS(409)、INSUFFICIENT_SCOPE(403)、ADMIN_CANNOT_READ_TRADES(403)。

#### API-111 GET /settings/trade-flags/status（2026-11-19 看板更新账单旗标）

- 用途：告诉前端「是否需要重建账单旗标」及原因，并给出库内旗标统计（纯读，不改库）；operationId `getTradeFlagRebuildStatus`；需 read scope；admin 403 `ADMIN_CANNOT_READ_TRADES`。
- 需要重建（`needs_rebuild=true`）的触发原因（`reasons[].code` 稳定、`message` 可直接展示）：
  - `NO_CURRENT_FLAGS`：用户有账单（`bill_count>0`）但当前 `definition_version` 无任何旗标行；
  - `INCOMPLETE_COVERAGE`：存在 analyzed 账单（`side∈{buy,sell}` 且非公司行动）当前口径没有任何旗标行，即旗标未完全覆盖账单；`uncovered_count`/`uncovered_months` 给出未覆盖范围；
  - `PENDING_MARKET_COVERED`：存在 `status=pending` 旗标，且基准交易日历已推进到窗口末日（`market_as_of` 覆盖），可重算。
- 响应 200：`{needs_rebuild, reasons[], definition_version, flags_hash, has_bill_data, bill_count, current_flag_rows, legacy_flag_rows, pending_count, pending_covered_count, pending_months[], uncovered_count, uncovered_months[], market_as_of|null, flag_kinds, flag_total, flags[]{code,label_zh,count}}`。
  - `flags` 只统计当前 `definition_version` 的行，按词表顺序；`flag_kinds=len(flags)`、`flag_total=Σcount`。
- 口径：
  - `pending` 覆盖判定与 `_future_status` 一致（`calendar[bisect_right(calendar, trade_date)+window-1] <= market_as_of`）；
  - 未覆盖判定与写入端 `build_trade_flags_for_user` 同语义：SQL 反连接筛出「无当前口径旗标」的账单，再用同一 `_is_analyzed_trade` 过滤剔除公司行动，保证查询与写入口径一致。
- 自动更新（API-097 `mode=auto`）：`NO_CURRENT_FLAGS`/版本变更 → 全时段；否则合并 `uncovered_months` 与 `pending_months` 重建，二者皆空则空跑成功。
- 错误码：VALIDATION_ERROR(422)、INSUFFICIENT_SCOPE(403)、ADMIN_CANNOT_READ_TRADES(403)。


### 2.7 通用提示词模板与自动报告状态（2026-12-13 新增；2026-12-28 通用化）
#### API-125 GET /prompt-templates/{purpose}/{template_key}
- 用途：取当前生效的通用提示词模板（用户副本；未编辑时回退系统默认）；`report/monthly`、`report/annual`、`persona/comment`；认证：read；同步；`Cache-Control: no-store`。
- 请求：path `purpose`(`report|persona`)、`template_key`（report：`monthly|annual`；persona：`comment`）。
- 响应 200：`purpose` / `template_key` / `content`（用户或默认正文）/ `default_content` / `content_hash`（`sha256:...`）/ `is_default`(bool) / `variables`([]|5 个占位符) / `system_prompt`（report 为 null；persona 固定只读文本）/ `max_length` / `updated_at`(datetime|null)。
- 错误码：VALIDATION_ERROR(422，非法 purpose/template_key 组合)、ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① 未编辑 → 返回系统默认且 `is_default=true`；② 编辑保存后 → `is_default=false` 且内容生效；③ 跨用户互不可见（RLS）；admin → 403。
#### API-126 PUT /prompt-templates/{purpose}/{template_key}
- 用途：保存用户提示词模板覆盖（乐观锁）；认证：write；幂等：支持；同步。
- 请求：path `purpose`/`template_key`；头 `If-Match: <content_hash>`（必填）；body `content`(必填，长度与占位符校验按用途执行)。
- 响应 200：`purpose` / `template_key` / `content` / `default_content` / `content_hash`（新）/ `is_default`(false) / `variables` / `system_prompt` / `max_length` / `updated_at`。
- 错误码：PROMPT_TEMPLATE_CONFLICT(412，`If-Match` 与当前 `content_hash` 不符)、VALIDATION_ERROR(422，缺 If-Match/非法组合/空/超长/未知或未闭合占位符/缺少上下文占位符)。
- 验收断言：① 正确 `If-Match` 保存成功、`content_hash` 更新；② 过期 `If-Match` → 412 且不覆盖；③ 非法内容 → 422；④ 跨用户不影响他人模板。
#### API-127 POST /prompt-templates/{purpose}/{template_key}/revert
- 用途：把用户模板重置为系统默认；认证：write；幂等：是；同步。
- 请求：path `purpose`/`template_key`。
- 响应 200：默认视图（`is_default=true`，`content=default_content`）。
- 错误码：VALIDATION_ERROR(422，非法组合)。
- 验收断言：① revert 后 `is_default=true` 且 `content` 等于系统默认；② 重复 revert 仍 200。
#### API-128 GET /reports/auto/status
- 用途：自动报告调度状态（用户维度可观测）；FR-D2；认证：read；同步。
- 响应 200：`monthly{enabled,last_tick_at,next_expected_at,last_result}` / `annual{...}` / `recent_missed[]{type,period,reason,created_at}`。
- 错误码：ADMIN_CANNOT_READ_TRADES(403)。
- 验收断言：① 返回上次 tick 时间、下次预计触发日与最近 missed 事件（可为空数组）；② 未开启时 `enabled=false`；③ admin → 403。

## §3 错误码总表

> `GET /api/v1/errors` 返回本表机器可读版本；`code` 发布后不得改名或复用。`SAMPLE_INSUFFICIENT`/`NAV_UNRELIABLE`/`IMPORT_MISSING_CASH_BALANCE` 为 200 降级/警告码。

| code | HTTP | 触发条件 | user_message（人话） | what_to_do | retryable |
|---|---|---|---|---|---|
| INVALID_CREDENTIALS | 401 | 邮箱或密码错误 | 邮箱或密码不对。 | 检查后重试；连续失败会触发限速。 | 否 |
| TOKEN_EXPIRED | 401 | access/PAT 过期 | 访问凭证已过期。 | 用 refresh_token 换新 access，或重建 PAT。 | 否 |
| TOKEN_REVOKED | 401 | PAT/会话已撤销 | 这个令牌已被撤销。 | 创建新令牌并更新脚本。 | 否 |
| TOKEN_REUSED | 401 | 旧 refresh 复用 | 登录状态已失效，请重新登录。 | 重新登录；该令牌族已被安全撤销。 | 否 |
| MULTIPLE_CREDENTIALS | 401 | 同时传两种凭证 | 一个请求只能用一种凭证。 | 只保留一种令牌。 | 否 |
| INSUFFICIENT_SCOPE | 403 | read PAT 调写端点 | 当前令牌只有只读权限。 | 创建带 write scope 的 PAT。 | 否 |
| ADMIN_CANNOT_READ_TRADES | 403 | admin 读交易明细 | 管理员账号不能查看交易明细。 | 用数据所有者账号访问。 | 否 |
| FORBIDDEN | 403 | 角色不足（user 调 admin） | 没有权限执行该操作。 | 使用具备权限的账号。 | 否 |
| FOREIGN_RESOURCE_IN_BATCH | 403 | 批量参数含他人资源 ID | 请求中包含不属于你的数据。 | 移除无关 ID 后重试。 | 否 |
| NOT_FOUND | 404 | 资源不存在或跨用户 | 找不到该资源。 | 确认 ID；跨账号资源按不存在处理。 | 否 |
| METRIC_NOT_FOUND | 404 | metric_id 不在目录 | 没有这个指标。 | 从指标目录选择有效指标。 | 否 |
| EMAIL_TAKEN | 409 | 注册邮箱已存在 | 该邮箱已注册。 | 直接登录或找回密码。 | 否 |
| EMAIL_NOT_REGISTERED | 404 | 找回密码邮箱未注册 | 该邮箱未注册。 | 检查邮箱是否输入正确，或先注册账号。 | 否 |
| EMAIL_CODE_INVALID | 422 | 验证码错误且未达上限 | 验证码不正确。 | 检查邮件里的 6 位数字；还可尝试剩余次数，或重新获取。 | 是 |
| EMAIL_CODE_EXPIRED | 410 | 过期/已消费/已锁定/无记录/第 10 次失败 | 验证码已过期，请重新获取。 | 点击「重新发送」获取新的验证码。 | 否 |
| EMAIL_SEND_FAILED | 503 | 注册发码时 DM 超时/5xx/凭据/配额失败 | 验证码邮件发送失败。 | 稍后重试；若持续失败请联系支持。 | 是 |
| VERSION_CONFLICT | 409 | If-Match 版本不符 | 这条数据刚被改过。 | 重新获取最新版本后再提交。 | 否 |
| IDEMPOTENCY_IN_PROGRESS | 409 | 同键请求仍在执行 | 这个请求正在处理中。 | 用返回的 job_id 轮询结果。 | 是（轮询） |
| JOB_ALREADY_RUNNING | 409 | 同类任务运行中且参数不同 | 已有一个相同任务在跑。 | 复用返回的 job_id 或等待结束。 | 是（轮询） |
| HOLDINGS_BASE_NOT_READY | 409 | 持仓/暴露基线尚未构建（API-134 sector 刷新前置） | 持仓数据还没构建好。 | 先执行完整资产构建（POST /assets/build，mode=full）再刷新行业。 | 是 |
| JOB_NOT_CANCELLABLE | 409 | 任务已终态/不可取消阶段 | 任务已结束或不可取消。 | 等待终态或查看结果。 | 否 |
| IMPORT_ALREADY_REVOKED | 409 | 批次已撤销 | 这次导入已经撤销过了。 | 无需重复操作。 | 否 |
| REPORT_NOT_READY | 409 | 报告/导出尚未生成完 | 报告还在生成中。 | 稍后重试或订阅任务事件。 | 是 |
| PERSONA_NOT_READY | 409 | 所选区间无精确人物画像快照，不可开启分享 | 所选区间还没有人物画像，暂不能分享。 | 先重建该区间的人物画像后再开启分享。 | 否 |
| PROMPT_TEMPLATE_CONFLICT | 412 | 提示词模板 If-Match 与当前 content_hash 不符 | 提示词模板刚被改过。 | 重新获取最新模板后再保存。 | 否 |
| STRATEGY_DOC_ARCHIVED | 409 | 已归档策略被编辑/抽取/激活/评估 | 策略文档已归档，只能只读查看。 | 新建或启用其他策略文档后再操作。 | 否 |
| STRATEGY_DOC_TOO_LARGE | 413 | 策略正文超过 64 KiB | 策略正文太长了。 | 精简到 64 KiB 以内后再保存。 | 否 |
| STRATEGY_EVAL_NOT_READY | 409 | 无 confirmed 规则/持仓基线未构建（P1 评估未就绪） | 还没有可评估的规则或数据。 | 先确认至少一条规则并构建好持仓/暴露基线。 | 是 |
| STRATEGY_EVAL_IN_PROGRESS | 409 | 同用户评估在途 | 这个策略已有评估在跑。 | 等待当前评估结束，或取消后再发起。 | 是 |
| STRATEGY_RULE_CONFLICT | 409 | 规则已被取代/已拒绝/同版本同类型重复（非 If-Match 版本冲突） | 这条规则当前状态不能这样操作。 | 刷新规则列表；已被取代的规则请确认最新版本，已拒绝的规则请先编辑。 | 否 |
| STRATEGY_ACTIVE_CONFLICT | 409 | 同一用户已有其他 active 策略（单激活约束） | 已有激活中的策略，同一时间只能激活一个。 | 先归档当前激活的策略，再激活新的策略。 | 否 |
| WEAK_PASSWORD | 422 | 密码强度不足 | 密码太简单。 | 至少 12 位并包含大小写与数字。 | 否 |
| VALIDATION_ERROR | 422 | 参数/字段校验失败 | 请求参数有问题。 | 按 errors[] 修正字段后重试。 | 否 |
| IDEMPOTENCY_KEY_REUSED | 422 | 同键不同 body | 幂等键被用于了不同请求。 | 换一个新的 Idempotency-Key。 | 否 |
| INVALID_PERIOD | 422 | 区间格式/范围非法 | 时间区间不合法。 | 用 YYYY、YYYY-H1、YYYY-H2、YYYY-MM 或 YYYY-MM-DD..YYYY-MM-DD。 | 否 |
| IMPORT_COLUMNS_UNRESOLVED | 422 | 必需列无法映射 | 账单缺少必需列。 | 手动指定列映射后重试。 | 否 |
| UNKNOWN_BENCHMARK | 422 | benchmark 不在目录且非历史别名 | 不支持这个基准。 | 使用目录内基准或用户设置；历史别名 hs300_tr 等仍可解析。 | 否 |
| BENCHMARK_DATA_UNAVAILABLE | 422 | 基准存在但暂无可用行情 | 该基准暂无可用行情。 | 换一个基准或联系管理员同步行情。 | 否 |
| BENCHMARK_L3_INSUFFICIENT_HISTORY | 422 | 账户或基准有效可绘制点不足（L3） | 账户或基准的历史数据不足，暂不能设为基准。 | 等账户积累更多交易日或换一个基准。 | 否 |
| MODEL_NOT_AVAILABLE | 422 | 模型未启用（如 Brinson P1） | 该归因模型暂未开放。 | 使用 five_factor。 | 否 |
| INVALID_GRANULARITY | 422 | 趋势粒度非法 | 趋势粒度不支持。 | 使用 month 或 quarter。 | 否 |
| MESSAGE_TOO_LONG | 422 | 对话消息超 2000 字 | 消息太长了。 | 精简后再发送。 | 否 |
| EXPORT_EMPTY | 422 | 无可导出数据 | 当前没有可导出的数据。 | 先导入交易记录。 | 否 |
| INVALID_SORT_FIELD | 400 | sort 不在白名单 | 不支持这个排序字段。 | 使用文档列出的字段。 | 否 |
| INVALID_CURSOR | 400 | 游标篡改/过期/跨用户 | 分页游标无效。 | 从第一页重新翻页。 | 否 |
| INVALID_FIELD_SELECTION | 400 | fields 含未知字段 | 字段裁剪参数无效。 | 只用已登记字段。 | 否 |
| UNKNOWN_QUERY_PARAM | 400 | 未知过滤/查询参数 | 请求包含未知参数。 | 移除未知参数后重试。 | 否 |
| IMPORT_UNSUPPORTED_FILE | 415 | 扩展名/内容非账单 | 不支持这个文件格式。 | 上传 .xls/.xlsx/.csv。 | 否 |
| IMPORT_FILE_TOO_LARGE | 413 | 文件 >20MB | 文件太大了。 | 拆分账单后分批导入。 | 否 |
| IMPORT_PREVIEW_EXPIRED | 410 | 预览超过 24h | 预览已过期。 | 重新上传并预览。 | 是（重做预览） |
| EXPORT_EXPIRED | 410 | 下载链接过期 | 下载链接已过期。 | 重新创建导出任务。 | 是（重建） |
| SHARE_EXPIRED | 410 | 分享链接过期/撤销 | 分享链接已失效。 | 向分享者索取新链接。 | 否 |
| RATE_LIMITED | 429 | 请求限流 | 请求太频繁。 | 按 Retry-After 等待后重试。 | 是 |
| LOGIN_RATE_LIMITED | 429 | 登录失败 5 次/5min | 尝试次数过多。 | 5 分钟后再试或重置密码。 | 是 |
| QUOTA_EXCEEDED | 429 | 长任务并发超限 | 同时运行的任务已达上限。 | 等运行中的任务结束。 | 是 |
| CHAT_TURN_IN_PROGRESS | 429 | 对话在途并发超限（每用户 `CHAT_MAX_INFLIGHT`） | 已有对话在进行中。 | 等待当前对话结束，或点击停止后再发。 | 是 |
| CHAT_TURN_NOT_RESUMABLE | 409 | 回合不可恢复（非 paused/awaiting_input、无断点或 graph_version 变化） | 该对话无法继续。 | 只有暂停或等待澄清的对话可以继续；请重新提问。 | 否 |
| INTERNAL_ERROR | 500 | 未预期异常 | 服务器出错了，已记录。 | 带 request_id 联系支持。 | 是（有限） |
| SCREENSHOT_FAILED | 502 | Playwright 浏览器启动/页面加载/截图失败或超时 | 图片生成失败，请稍后重试。 | 稍后重试；持续失败请携带 request_id 联系支持。 | 是 |
| DB_UNAVAILABLE | 503 | DB 不可连/连接池耗尽 | 服务暂时不可用。 | 等待后重试；持续则联系运维。 | 是 |
| SCHEMA_VERSION_MISMATCH | 503 | 迁移版本不匹配 | 服务正在升级。 | 30s 后重试。 | 是 |
| LLM_UNAVAILABLE | 503 | LLM 故障且无兜底 | 智能问答暂时不可用。 | 稍后重试；金额类问题可用模板回答。 | 是 |
| SAMPLE_INSUFFICIENT | 200 | n<10（降级码） | 样本太少，先给你原始值。 | 继续记录交易，样本≥10 后给结论。 | 否 |
| NAV_UNRELIABLE | 200 | 期初反推失败（降级码） | 这段时间的数据不敢给你算收益。 | 补全资金余额列或修正首行后重算。 | 是（修正后） |
| JOB_LEASE_EXPIRED | 500 | worker 租约过期 | 任务执行中断了。 | 系统会自动重试；持续失败联系支持。 | 是 |
| JOB_TIMEOUT | 500 | 任务执行超过统一上限（300s） | 任务执行超时了。 | 稍后重新发起；如持续超时请联系支持。 | 否 |
| IMPORT_PREVIEW_NOT_FOUND | 404 | 预览不存在/跨用户 | 找不到这次预览。 | 重新上传并预览。 | 否 |
| IMPORT_TEMPLATE_NOT_FOUND | 404 | 模板不存在/跨用户 | 找不到这个对应关系。 | 刷新列表。 | 否 |
| IMPORT_REIMPORT_CONFLICT | 409 | 同文件不同映射重导未确认 | 同一文件已用不同映射导入过。 | 用区间替换重导或显式确认。 | 否 |
| IMPORT_CHAIN_DISCONTINUOUS | 422 | 向前补历史时资金余额接不上现有账单链 | 账单资金余额接不上，无法并入现有账单链。 | 核对报错行号前后的资金余额；向前补历史时请导出与库内首条账单衔接更早的区间。 | 否 |
| IMPORT_STAGE_CONFLICT | 409 | 阶段不允许该操作 | 当前导入阶段不允许该操作。 | 先完成列对应/类型确认。 | 否 |
| IMPORT_RULE_CONFLICT | 409 | 管理员规则重复 | 规则已存在。 | 修改已有规则或换表头/字段。 | 否 |
| IMPORT_MAPPING_INVALID | 422 | 列对应重复/未知字段/多列非费用 | 列对应不合法。 | 检查重复字段与多列合并规则。 | 否 |
| IMPORT_UNMAPPED_COLUMNS_UNCONFIRMED | 422 | 有列未映射且未确认忽略 | 还有表格列没有对应。 | 忽略或指定字段。 | 否 |
| IMPORT_FEE_MERGE_INVALID | 422 | 其他费多列含非金额 | 其他费多列合并失败。 | 检查费用列是否都是金额。 | 否 |
| IMPORT_FEE_MERGE_VERIFY_FAILED | 422 | 费用合并后余额对不上 | 费用合并后与资金余额对不上。 | 改为只映射一列费用。 | 否 |
| IMPORT_BILL_TYPES_UNRESOLVED | 422 | 类型未确认/缺分类 | 还有账单类型没有分类。 | 为每个类型选择分类或废弃。 | 否 |
| IMPORT_CATEGORY_INVALID | 422 | 分类不在 10 值枚举 | 账单分类不合法。 | 从系统分类中选择。 | 否 |
| IMPORT_CLASSIFICATION_SOURCE_MISSING | 422 | 缺买卖标志与摘要 | 无法判断买卖方向或账单类型。 | 映射买卖标志或摘要列。 | 否 |
| IMPORT_PROFILE_REQUIRED | 422 | 画像要求映射缺失（省心投等券商能力） | 这张账单需要券商能力才能处理。 | 选择正确的券商 profile。 | 否 |
| IMPORT_LAYOUT_UNSUPPORTED | 422 | 多层表头布局不支持 | 这个表格布局暂不支持。 | 导出单行表头 CSV 后重试。 | 否 |
| IMPORT_MISSING_CASH_BALANCE | 200 | 缺资金余额列（警告码） | 账单缺少资金余额，暂时无法对账。 | 上传含资金余额列的账单。 | 是（补数据） |

## §4 关键资源 Schema（16 个；完整字段见 OpenAPI `components.schemas`）
| DTO | 字段 | 类型 | 必填 | 说明 | 示例 |
|---|---|---|---|---|---|
| MetricResult | metric_id / definition_version | string | 是 | 稳定指标 ID / 口径版本 `^\d+\.\d+$` | `win_rate` / `2.1` |
| MetricResult | value / n / sample_status / status | decimal-string / integer / enum | 否/是 | blocked 时 value 缺省；样本数；`ok/insufficient/pending_window/blocked`；`ok/stale/blocked/unreliable`；结构性无定义（如 Sxx=0）→ `ok`+`insufficient`+decomp 标记；BHAR 事件全部待定 → `pending_window` | `0.4321` / `12` / `ok` / `ok` |
| MetricResult | data_as_of / inputs_hash / computed_at | date / string / datetime | 是 | 血缘四件套 | `2026-10-01` / `sha256:9f…` / `2026-10-19T08:00:00Z` |
| Job | job_id / type | string / enum | 是 | `import_commit/rebuild_rounds/rebuild_period/diagnostics_selection/report_generate/export_create/backup/restore_drill/reclassify/build_assets/sync_asset_quotes/rebuild_trade_flags` | `job_01J9Z6` / `report_generate` |
| Job | status / progress / stage | enum / integer / string | 是 | `pending/running/succeeded/failed/cancelled`；0–100 单调；阶段码 | `running` / `60` / `rendering` |
| Job | result_ref / error | string\|null / Error\|null | 否 | 终态资源链接 / 失败原因（含 code/user_message/what_to_do） | `/api/v1/reports/rpt_…` |
| ImportPreview | preview_id / file | string / object | 是 | 24h TTL；`name/sha256/bytes` | `prv_01J9Z6` |
| ImportPreview | columns[] / warnings[] / estimated / cash_balance_available | object[] / object / bool | 是 | 列映射建议；质量预检码；`parsed/inserted/skipped/quarantined`；可对账标志 | `{"inserted":412}` / `false` |
| Round | round_id / security_code / open_date / close_date | string / date | 是 | 回合 ID、6 位代码、FIFO 首买/末卖 | `rnd_01J9Z6` / `300308` |
| Round | pnl / return_rate / holding_days | decimal-string / integer | 是 | A8 口径；收益率=pnl/买入成本；交易日计 | `"-1234.56"` / `-0.0821` / `18` |
| NavSeries | points[] / summary | object[] / object | 是 | `date/unit_nav/twr_daily/cashflow/blocked`；`mwr/twr/beta/alpha_annual/ir/assumption(statement\|back_solved，期初现金锚点来源)` | `{"twr":0.0321,"mwr":0.0288}` |
| NavSeries | status / blocked_ranges[] / benchmark_id | enum / object[] / string | 是 | `ok/blocked/degraded`；阻断区间；默认 `hs300_tr` | `blocked` / `hs300_tr` |
| Attribution | model / period / total_pnl / residual | enum / string / decimal-string | 是 | `five_factor/brinson_industry`；区间总损益；残差 | `five_factor` / `"-8921.33"` / `"12.34"` |
| Attribution | factors[] | object[] | 是 | `code/name/amount/ratio/rank/conclusion` | `[{"code":"selection","amount":"-5100.00","rank":1}]` |
| Report | report_id / type / period / status / trigger | string / enum | 是 | 报告 ID；`monthly/annual`；`YYYY-MM`/`YYYY`；`pending/running/succeeded/failed`；`manual/auto` | `rpt_01J9Z6` / `monthly` / `2026-09` / `succeeded` / `manual` |
| Report | content / turn_id / data_as_of / skill_hash | string / string / date / string | 是 | Markdown 正文（取自该 turn 的 assistant 消息）、执行 trace 入口（`GET /chat/turns/{turn_id}/trace`）、数据截止日、模板快照哈希 | `"# 2026-09 月报…"` / `turn_01J9Z6` / `2026-09-30` / `sha256:…` |
| JournalEntry | entry_id / round_id / entry_type | string / enum | 是/否 | 日志 ID；关联回合；`reason/review/lesson` | `jnl_01J9Z6` / `reason` |
| JournalEntry | content / expectations | string / object | 是/否 | 1–4000 字；可判定预期 | `"买入理由…"` / `{"target_return":0.15}` |
| Error | code / status / retryable | string / integer / boolean | 是 | §3 稳定码、HTTP、可重试 | `VERSION_CONFLICT` / `409` / `false` |
| Error | user_message / what_to_do / request_id | string | 是 | 人话、行动建议、排障 ID | `"这条数据刚被改过。"` |
| Error | errors[] | object[] | 否 | 字段级错误 `field/code/message` | `[{"field":"password","code":"too_short"}]` |
| Trade | trade_id / trade_date / side / amount | string / date / enum / decimal-string | 是 | 流水 ID、业务日、方向 `buy/sell/unknown/missing`（`missing` 为对账自动补差行，`source=system`；账单可无「买卖标志」列，此时由摘要识别，仍无则 unknown）、发生金额 | `trd_01J9Z6` / `sell` / `"19098.95"` |
| Trade | cash_balance / cash_balance_available | decimal-string\|null / bool | 否 | 缺列时 null + false | `"21415.47"` / `true` |
| Trade | source / batch_id / line_no | enum / string\|null / integer\|null | 是/否 | 数据来源 `import/manual/system`（`system` 仅对账补差，`batch_id=null`）；来源批次；账单原始行号（补差行沿用断链行行号） | `system` / `null` / `12` |
| Trade | dedupe_key / version / account_masked | string / integer / string | 是 | A27 去重键 / 乐观锁 / 股东账号 MD5 摘要（32 位 hex，空账号为 null） | `sha256:…` / `3` / `ab12…9f` |
| ImportBatch | batch_id / status / mode / counts / filled_count / fills | string / enum / object / integer / object[] | 是 | 批次；`pending…revoked`；`full/replace_range`；`parsed/inserted/skipped/quarantined`；导入收尾对账补差数；补差明细 `{trade_id,trade_date,line_no,amount,cash_balance,summary}`（撤销后清零） | `imp_01J9Z6` / `succeeded` / `{"inserted":412}` / `1` / `[{"amount":"-3000.00"}]` |
| PatToken | token_id / prefix / scopes / expires_at / last_used_at | string / enum[] / datetime | 是/否 | 元信息；prefix 前 8 位；`read/write`；最长 365d | `tok_01J9Z6` / `pat_7Fh2` / `["read"]` / `2027-01-17T00:00:00Z` |
| AssetPoint | date / total_assets / status | date / decimal-string / enum | 是 | 每日资产快照行（金额 2 位定点串）；blocked 行数值显式 `null`、`holding_count=0` | `2026-06-30` / `"100620.00"` / `ok` |
| AssetPoint | cash / market_value / holding_cost / unrealized_pnl / daily_pnl / daily_return | decimal-string\|null | 否 | 现金/持仓市值/含费成本/浮动盈亏/日盈亏/日收益率；blocked 行全为 `null` | `"-70000.00"` / `"0.00620000"` |
| AssetBuildState | state / last_status / last_mode / rows_count | enum / integer | 是 | `missing/current/stale/blocked`；`ok/degraded/blocked`；`full/incremental/noop`；当前保留行数 | `current` / `ok` / `incremental` / `125` |
| AssetPage | items[] / build / definition_version / data_as_of | object / string / date | 是 | 分页 + 构建摘要 + 口径血缘；`AssetBuildAccepted` 为 202 专用体 `{job_id,type:"build_assets",status:"pending",links{self,events}}` | `{"has_more":false}` / `"2.1"` |

## §5 异步任务与 SSE 契约
### 5.1 状态机（`platform.job`）
```
enqueue ─▶ pending ─claim(SKIP LOCKED)─▶ running ─成功─▶ succeeded
            │                             ├─ 可重试失败 & attempt<max ─▶ pending(退避)
            │ cancel                      └─ attempt=max ─▶ failed
            ▼
        cancelled
```
- 合法迁移：`pending→running/cancelled`、`running→succeeded/failed/pending(重试)/cancelled`；终态不可变，重复取消 → 409 `JOB_NOT_CANCELLABLE`。
- 租约：领取写 `heartbeat_at` 每 10s 续；>60s 无心跳回收 `pending` 且 `attempt+1`；`attempt≥max_attempts` → `failed(JOB_LEASE_EXPIRED)`。单飞：`dedupe_key=hash(user_id,type,canonical_params)`，同键运行中返回同一 `job_id`，参数不同且超并发 → 429 `QUOTA_EXCEEDED`。
- 统一超时（2026-12-30）：所有 job kind 最大执行时长 300s（`WORKER_JOB_TIMEOUT_SECONDS`）；超时回滚事务并终态 `failed(JOB_TIMEOUT)`、不重试；重计算 `build_assets/rebuild_period` 走 `assets` 车道（车道内两类各自独立并发配额，默认每进程 2+2 协程，互不占槽；多进程由 compose 编排，跨进程总并发 = 副本数 × 每进程配额），其余 kind 走协程通用车道（`sync_asset_quotes` 为无状态 handler，网络阶段不持有业务长事务）。
### 5.2 可取消性与进度
| 任务类型 | 可取消 | 说明 |
|---|---|---|
| `import_commit` / `reclassify` | 是（检查点） | 写事务前取消无副作用；写事务内不可中断，完成后按幂等回滚批次 |
| `rebuild_rounds` / `diagnostics_selection` | 是 | 计算阶段检查点取消；已提交派生数据保留并可重算 |
| `rebuild_period` | 是（阶段边界） | rounds→assets→nav→metrics 四阶段之间检查取消；整 job 单事务，取消即回滚，重跑按阶段幂等恢复 |
| `rebuild_trade_flags` | 是（逐月检查点） | 逐月「先删后插」；取消后已完成月份保留，重跑幂等 |
| `report_generate` / `export_create` | 是 | 渲染/打包前检查点取消；`report_generate` 由前置 `rebuild_period` 链式投递，前置重建取消/失败则不投递（报告按终态映射 failed） |
| `sync_asset_quotes` | 是（detecting 后 / pulling 后检查点） | 检测缺口 → 整批补拉一次 → 链式入队后续构建；取消则终态 cancelled 且不投递后续 job；补拉报错/超时仍继续投递后续 job |
| `build_assets` | 是（写事务前检查点） | 派生重建（不再检测/补拉行情）；写事务前取消无副作用，写事务内不可中断（与 `rebuild_rounds` 一致） |
| `backup` / `restore_drill` | 否（running 后） | 一致性快照，取消即损坏风险 |
- `progress`：0–100 单调不减、粒度≥5；`stage ∈ queued/parsing/writing/recomputing/rendering/finalizing`；`message` 人话；`result_ref` 只在终态出现；`attempt/max_attempts/available_at/heartbeat_at` 用于排障。
### 5.3 SSE 事件与断线续传
```
event: progress
id: 42
data: {"job_id":"job_01J9Z6","progress":60,"stage":"recomputing","message":"正在重算回合…","at":"2026-10-19T08:00:00Z"}

event: done
id: 43
data: {"job_id":"job_01J9Z6","status":"succeeded","result_ref":"/api/v1/reports/rpt_01J9Z6"}
```
- 事件类型固定 `progress`/`done`/`error` + 心跳注释 `:keep-alive`（15s）；停机/发布前发 `event: reconnect` 后断流。
- `Last-Event-ID` 续传：事件 id 为每 job 单调整数，事件存 DB（outbox），重放窗口 5min，不重发重复事件；终态后发 `done`/`error` 并关闭。SSE 只是优化：客户端以 `GET /jobs/{id}` 轮询兜底；跨用户订阅 → 404 且不建立事件流。

## §6 验收矩阵（端点 100% 有用例）
> 每 `API-NNN` 对应 `backend/tests/api/test_api_NNN_<slug>.py` + `@pytest.mark.api("API-NNN")`；每端点至少 happy path / 鉴权越权 / 一个错误码三条用例；断言分层：传输（L1）→ 业务值（L2）→ 副作用（L3）。fixture：`fx_base/fx_round30/fx_broken/fx_missing_cash/fx_dup_rows/fx_quarantine/fx_n5/fx_n30/fx_de_pos/fx_single_factor/fx_blocked/fx_version_break/fx_llm_off/fx_alert/fx_share/fx_expired_export/fx_audit/fx_empty/fx_sector`。

| API-ID | 验收用例名 | 关键断言 | fixture | P |
|---|---|---|---|---|
| API-001 | auth_register_ok | 201、role=user、expires_in=900；重复邮箱 409 | fx_empty | P0 |
| API-002 | auth_login_and_limits | 200；错 5 次→429；admin 读 trades→403 | fx_base | P0 |
| API-003 | auth_refresh_reuse_detected | 旧 cookie→401 TOKEN_REUSED 且新令牌失效；响应无 refresh_token | fx_base | P0 |
| API-004 | auth_logout | 204 且清 sa_refresh cookie；旧 cookie 刷新 401 | fx_base | P0 |
| API-005 | auth_me | 200 且 email/id/role 与登录一致，含昵称/最近登录 | fx_base | P0 |
| API-121 | auth_update_me | 200；昵称落库并在 /auth/me 回显；null/空白清除；只读 PAT 403 | fx_base | P0 |
| API-006 | account_delete_purge | 204；重新登录 401；业务表 0 行；审计留痕 | fx_base | P0 |
| API-117 | auth_email_codes_send | 200/429/409/404/503；60s 冷却；reset 未注册 404 EMAIL_NOT_REGISTERED；码不可见 | fx_base | P0 |
| API-118 | auth_verification_policy | 200 两个开关/常量；no-store | fx_base | P0 |
| API-119 | auth_password_reset | 204；旧密码失效；refresh/PAT 撤销；错码 410 | fx_base | P0 |
| API-007 | tokens_create_once | 201 token 匹配 `^pat_[A-Za-z0-9]{43}$`，之后不再返回 | fx_base | P0 |
| API-008 | tokens_list_no_secret | 200 无明文字段，仅 prefix | fx_base | P0 |
| API-009 | tokens_revoke | 204 后 PAT 调 /metrics→401 TOKEN_REVOKED | fx_base | P0 |
| API-010 | imports_preview_no_write | estimated 与期望一致；预览前后 trades 不变 | fx_missing_cash | P0 |
| API-011 | imports_commit_then_batch | 202；counts.inserted==preview；同文件再传 inserted=0；断链账单收尾对账 filled_count≥1、warning=RECONCILIATION_AUTOFILLED | fx_dup_rows/fx_broken | P0 |
| API-012 | imports_list | 200 分页含 batch_id/status；仅本人 | fx_base | P1 |
| API-013 | imports_batch_detail | 200 counts.inserted==412、file_sha256 匹配；断链导入 filled_count==len(fills)≥1、fills 含 amount/date/line_no，撤销后归零 | fx_base/fx_broken | P0 |
| API-014 | imports_quarantine_rows | 行号精确、raw 原样；跨用户 404 | fx_quarantine | P0 |
| API-015 | imports_revoke_restore_count | 200 后 trades 行数回退（含 side=missing 补差一并软删）；再撤销 409 | fx_base/fx_broken | P0 |
| API-016 | imports_reclassify | 202；新规则后隔离区条目减少；跨用户 batch 404 | fx_quarantine | P1 |
| API-098 | imports_save_mapping | 200 且 mapping_version+1；If-Match 不符 409 VERSION_CONFLICT；未确认未映射列 422 IMPORT_UNMAPPED_COLUMNS_UNCONFIRMED；跨用户 404 | fx_base | P0 |
| API-099 | imports_save_types | 200 且全部类型确认后 stage=ready；未知 type_key/category 422 IMPORT_BILL_TYPES_UNRESOLVED/IMPORT_CATEGORY_INVALID | fx_base | P0 |
| API-100 | imports_templates_list | 200 仅本人模板；签名/映射项完整 | fx_base | P1 |
| API-101 | imports_template_delete | 204 后列表为空；跨用户/不存在 404 IMPORT_TEMPLATE_NOT_FOUND | fx_base | P1 |
| API-102 | admin_import_rules_list | 200 含系统规则；非 admin 403 FORBIDDEN | fx_base | P1 |
| API-103 | admin_import_rules_create | 201 version=1；重复规则 409 IMPORT_RULE_CONFLICT；非法 target_field/options 422 | fx_base | P1 |
| API-104 | admin_import_rules_update | 200 version+1；If-Match 缺失/过期 422/409；系统行改 target_field 422 | fx_base | P1 |
| API-105 | admin_import_rules_delete | 自定义规则 204；系统行 422；跨用户不影响 | fx_base | P1 |
| API-106 | imports_preview_get | 200 回填 stage/mapping_version/types；过期 410；跨用户 404 IMPORT_PREVIEW_NOT_FOUND | fx_base | P1 |
| API-107 | oversell_revision_get | 200 返回未配对数量与状态；非超卖/买入/跨用户 404 或 `not_oversell`；只读不改行 | fx_base | P1 |
| API-108 | oversell_revision_put | 200 注入资金腿+买入腿（`revision_of`）；重复 PUT 不叠加；成本非法/非超卖 422；跨用户 404；重算后回合 closed、pnl=卖款−修订成本；`is_new_stock` 影响分类与归因桶 | fx_base | P1 |
| API-109 | oversell_revision_delete | 200 软删注入行并恢复超卖数量；重复删除幂等；跨用户 404；不误删真实账单/其他批次 | fx_base | P1 |
| API-017 | trades_cursor_sort_fields | 游标无重无漏；非法 sort 400；fields 裁剪；304 | fx_round30 | P0 |
| API-018 | trades_patch_version | version+1；旧 version 409；跨用户 404 | fx_base | P0 |
| API-019 | trades_soft_delete | 204；默认不可见；include_deleted=true 可见 | fx_base | P1 |
| API-020 | trades_restore_recompute | 200；恢复后指标与原值 diff=0 | fx_round30 | P1 |
| API-021 | trades_history | 200 含 ≥2 条版本记录 | fx_base | P1 |
| API-022 | summary_rules_default | 200 含 5 类默认规则且 code 唯一；仅系统+本人规则 | fx_base | P0 |
| API-023 | summary_rules_create | 201；下一次分类生效 | fx_quarantine | P0 |
| API-024 | summary_rules_update_conflict | 200；旧 If-Match→409；系统规则 404 | fx_base | P0 |
| API-025 | summary_rules_delete | 204；回退内置规则；系统规则 404 | fx_base | P1 |
| API-026 | reconciliation_ok_and_broken | ok 时 break_count=filled_count=0；断链 fixture 首次 filled_count=1、breaks[0].filled=true/filled_trade_id 非空、status=degraded；再次调用 break_count=0 且仍 degraded；/trades?side=missing 可见补差行（source=system） | fx_broken | P0 |
| API-027 | bridge_identity_balance | balanced=true、abs(residual)≤0.01、重复调用 residual/inputs_hash 相同；断链 fixture balanced=false | fx_round30 | P0 |
| API-028 | rebuild_rounds_single_flight | 202+Location；同参并发同一 job_id（X-Job-Reused）；异参 409 JOB_ALREADY_RUNNING；/rounds 可见 | fx_round30 | P0 |
| API-029 | rounds_list_visible_after_job | 200；job 成功后立即可见；跨用户 0 条；游标无重无漏 | fx_round30 | P0 |
| API-030 | rounds_detail_pnl | 200 pnl 与 golden 差≤0.01；跨用户 404 | fx_round30 | P0 |
| API-031 | rounds_fills_fifo | FIFO buy/sell 配对集合 100% 一致 | fx_round30 | P0 |
| API-032 | nav_series_oracle | points 升序；日收益 vs oracle≤1bp；日收益百分比两位小数；首日补齐昨日资产/日收益额（后续点与上一日自洽）；持仓数值最多三位小数且去尾零；blocked 无资产值 | fx_blocked | P0 |
| API-033 | metrics_batch_contract | n==12、sample_status=ok、value 小数、版本匹配 | fx_round30 | P0 |
| API-034 | metrics_explain_trace | 无裸术语；status!=ok 时 conclusion=null+what_to_do | fx_n5 | P0 |
| API-035 | metrics_drilldown_money | items 非空且金额定点；source_endpoints 可调 | fx_round30 | P0 |
| API-036 | attribution_identity | Σfactor+residual==total_pnl（≤0.01）；rank 1..5 连续；blocked 金额缺省；insufficient 结论降级；降级只看未归因标的损益、`ipo_pnl` 独立桶、gap/bar fallback/lookahead 为 info（2026-11-04） | fx_attr_mixed / fx_attr_p0_blocked（内联向量：`tests/unit/core/test_attribution.py`、`tests/unit/review/test_attribution_assembly.py`；API 协议层用 `account_factory`） | P0 |
| API-037 | trends_version_breaks | breaks 非空且跨断点 segment 不同、不连线 | fx_version_break | P1 |
| API-038 | selection_as_of | 202→succeeded；含 BHAR n/CI；as_of 无未来财报 | fx_round30 | P0 |
| API-039 | reports_create_async | 202；返回 report_id/job_id+Location；同幂等键重放同 report_id；type/period 不匹配 422 | fx_base | P0 |
| API-040 | reports_list_latest_two_per_period | 200；type 必填；每 period ≤2 最新；include_all 全量；仅本人 | fx_base | P1 |
| API-041 | reports_detail_content | 元数据 + content 非空 + turn_id；跨租户 404；admin 403；pending 无正文 409 | fx_base | P0 |
| API-125 | prompt_template_get_default | report/monthly、report/annual、persona/comment 未编辑返回默认 is_default=true + content_hash；非法组合 422；admin 403 | fx_base | P1 |
| API-126 | prompt_template_put_conflict | 200 保存且 hash 更新；旧 If-Match → 412 PROMPT_TEMPLATE_CONFLICT；超长/空/未知或未闭合占位符/缺上下文占位符 422 | fx_base | P1 |
| API-127 | prompt_template_revert | 200 恢复默认 is_default=true；重复 200；旧 /report-templates/* 404 | fx_base | P1 |
| API-128 | reports_auto_status | 200 上次 tick/下次预计/最近 missed；未开启 enabled=false | fx_base | P2 |
| API-129 | reports_events_sse | 生成中收到 meta+step(report.started/tool/plan/model)→done；失败→error 含 code/detail；跨租户/无任务 404 不建流；Last-Event-ID 头优先，重连只补发更大 seq；非法值 400 INVALID_CURSOR 不挂起 | fx_base | P1 |
| API-043 | shares_create_and_anonymous | 201 url；重复创建 200 同 share_id；匿名 GET 200 仅快照；撤销后 410 | fx_share | P1 |
| API-044 | shares_anonymous_scope | 200 且无 user/email/account/turn_id；no-store/noindex；未知 404；超限 429 | fx_share | P1 |
| API-045 | shares_revoke | 204；重复 204；撤销后匿名访问 410 SHARE_EXPIRED；可再生成 | fx_share | P1 |
| API-130 | report_share_echo | 未分享 share=null；创建后 200 含完整 url；撤销后 null | fx_share | P1 |
| API-168 | persona_share_create | 有精确快照 201 且 url 为 `/s?token=...&type=persona`；重复 200 同 share_id/url；无快照 409 PERSONA_NOT_READY；跨租户 404；admin 403 | fx_strategy | P1 |
| API-169 | persona_share_echo | 未开启 share=null；创建后 200 含完整 url；撤销后 null；区间倒置 422 | fx_strategy | P1 |
| API-170 | persona_share_revoke | 204；重复 204；撤销后匿名 410 SHARE_EXPIRED；可再生成新 token | fx_strategy | P1 |
| API-171 | persona_share_anonymous | 200 仅 snapshot/comment 且显示同区间最新结果；无 user/email/账号字段；no-store/noindex；未知 404；超限 429；跨 token 不可读其他区间 | fx_strategy | P1 |
| API-172 | share_screenshot | 登录用户对报告/画像分享页返回 image/png 且 no-store；`device=desktop` 1200 宽、`device=mobile` 440 宽（2x）；非法 device 422；非本站/非分享路径 422 且不调用浏览器；截图失败 502 SCREENSHOT_FAILED；同用户超限 429 RATE_LIMITED + Retry-After 且不调用浏览器；未登录 401、admin 403 | fx_share | P1 |
| API-131 | holding_daily_list | 200 days[] 每日一行（blocked 金额 null + missing、无持仓日仍返回）；items 仅真实持仓且限定当前页日期；未构建 200+state=missing；stale 旧行+HOLDINGS_STALE；周末不生成 day 行；游标损坏 400；admin 403 | fx_holdings | P0 |
| API-132 | portfolio_exposure_list | 200 1 行/日；默认近 1 年；超 5 年 422；blocked 金额 null；跨账号空列表；游标损坏 400 | fx_holdings | P0 |
| API-134 | holdings_rebuild_sector | 非 sector body 422；未构建 409 HOLDINGS_BASE_NOT_READY；202+Location；同参复用/异参 409；admin 403 | fx_holdings | P0 |
| API-135 | trade_context_detail | 200 含场景/feature_status/missing；未构建 200+status=missing；跨账号 404；admin 403 | fx_holdings | P0 |
| API-136 | trade_context_list | 200 期间/证券/方向过滤；默认排除 orphan；游标损坏 400；跨账号空列表；admin 403 | fx_holdings | P0 |
| API-164 | build_trade_contexts | 202 job_id+links；同参复用 `X-Job-Reused`；幂等重放 `Idempotency-Replayed`；无流水 422；缺幂等键 422；admin 403 | fx_holdings | P1 |
| API-137 | features_catalog | 200 特征目录 + 12 类 rule_types；include_lookahead 默认过滤；未知 scope/source 422；admin 403 | fx_strategy | P1 |
| API-138 | strategy_list | 200 本人文档按 updated_at 倒序；status 过滤；游标损坏 400；跨账号空列表；admin 403 | fx_strategy | P1 |
| API-139 | strategy_create_template | 201 + v1 正文；模板复制不改模板；缺幂等键 422；同键同体重放 201；未知模板 422；超 64 KiB 413 | fx_strategy | P1 |
| API-140 | strategy_detail | 200 含当前版本正文/规则计数/rule_params；跨账号 404；admin 403 | fx_strategy | P1 |
| API-141 | strategy_update_version | v1→v2；旧 If-Match 409；缺头 422；内容不变不建新版本；归档 409 STRATEGY_DOC_ARCHIVED；内容变化时 `rule_action=keep`（默认）复制旧当前版本有效规则到新版本，`clear` 新版本不带规则，非法值 422 | fx_strategy | P1 |
| API-142 | strategy_activate | 无 confirmed 422；缺头 422；旧版本 409；已 active 重放 200；归档 409；已有其他 active 409 STRATEGY_ACTIVE_CONFLICT | fx_strategy | P1 |
| API-143 | strategy_archive | 归档后只读；PUT/activate 409；旧版本 409；跨账号 404 | fx_strategy | P1 |
| API-144 | strategy_versions_list | 200 版本倒序不含正文；游标损坏 400；跨账号 404 | fx_strategy | P1 |
| API-145 | strategy_version_detail | 200 历史正文只读；不存在/跨账号 404 | fx_strategy | P1 |
| API-146 | strategy_extract | 202 + Location；缺幂等键 422；归档 409 STRATEGY_DOC_ARCHIVED；版本不属于文档/跨账号 404；在途 409 JOB_ALREADY_RUNNING；失败 job failed + 版本 extraction_status=failed | fx_strategy | P1 |
| API-147 | strategy_rules_list | 200 `status/version_id` 过滤；含 `rule_params` 与 `source_version_id/source_span{start,end}/source_quote/confidence_ppm(ppm)`；游标损坏 400；跨账号 404；admin 403 | fx_strategy | P1 |
| API-148 | strategy_rule_update | 阈值/样本/解释/`rule_params` 编辑出 draft 版本；缺头 422；旧版本 409；已取代规则 409 STRATEGY_RULE_CONFLICT；非 R08 带 rule_params 422；跨账号 404 | fx_strategy | P1 |
| API-149 | strategy_rule_confirm | 校验通过置 confirmed；已 confirmed 重放 200；缺头 422；旧版本 409；已取代/已拒绝 409 STRATEGY_RULE_CONFLICT；非法 rule_params 422 | fx_strategy | P1 |
| API-150 | strategy_rule_reject | 置 rejected 保留 span；已 rejected 重放 200；旧版本 409；已取代规则 409 STRATEGY_RULE_CONFLICT | fx_strategy | P1 |
| API-151 | strategy_templates_list | 200 三个模板元数据 + `content_md`；只读常量；admin 403 | fx_strategy | P1 |
| API-152 | strategy_eval_create | 202 + Location；同策略同 inputs_hash 已成功且 force=false → 200 reused=true；force=true → 202；在途 409 STRATEGY_EVAL_IN_PROGRESS；未激活/未构建/无 confirmed 409 STRATEGY_EVAL_NOT_READY；归档 409；跨账号 404 | fx_strategy | P1 |
| API-153 | strategy_eval_list | 200 按 strategy_id/status 过滤；游标损坏 400；admin 403 | fx_strategy | P1 |
| API-154 | strategy_eval_detail | 200 run+summary + `cancel_requested`（读 job 标记，不改状态枚举）；不存在/跨账号 404 | fx_strategy | P1 |
| API-155 | strategy_eval_cancel | queued→202 cancelled；running→202 置 `cancel_requested=true` 由 worker 收口（响应回显）；已终态 200（幂等）；缺幂等键 422 | fx_strategy | P1 |
| API-156 | strategy_eval_results | 200 verdict 过滤 + 游标；跨账号 404；admin 403 | fx_strategy | P1 |
| API-157 | strategy_eval_evidence | 200 result_id 过滤 + 游标；证据 rank 日期倒序；跨账号 404、admin 403 | fx_strategy | P1 |
| API-158 | persona_get | 200 快照/空态 + `comment{status,text,reason_code,generated_at}` 映射快照行（不调用 LLM）；`comment=null` 仅当快照为空；空态按数据源缺口回缺失码（`PERSONA_NO_EXPOSURE_DATA` / `PERSONA_SNAPSHOT_NOT_BUILT` / `PERSONA_NO_EVAL_RUN` / `PERSONA_NO_CONFIRMED_RULES`）；指定期间追加账单缺口码（`PERSONA_NO_LEDGER_DATA` / `PERSONA_LEDGER_COVERAGE_INCOMPLETE`）与下游数据源码（`PERSONA_NO_TRADE_FLAGS` / `PERSONA_NO_TRADE_CONTEXT`，上游缺失时不提示）；覆盖期间取最新 succeeded run；部分维度样本不足 → partial；`sample.period_kind` 归一 `half\|year\|custom`；本人百分位不展示 | fx_strategy | P1 |
| API-159 | persona_history | 200 按 computed_at 倒序 + 游标；`year`(1970..2100 可选，按 period_end 年份)、`dedupe`(bool 默认 false，同期间取最新)；不返回 `comment`/`llm_comment_*`；`sample.period_kind` 归一；游标损坏 400；参数越界 422；admin 403 | fx_strategy | P1 |
| API-160 | persona_rebuild | 202 + Location；body 含 `use_llm`（可选，不传默认 false；null/非 bool 422）；job params 含 `use_llm`；同期间同输入幂等（hash 含规范化 use_llm）；缺幂等键 422；期间倒置 422；同 scope 参数不同 409；不依赖评估（无评估只让规则维度降级） | fx_strategy | P1 |
| API-161 | strategy_comparison | 三种 mode；样本不足只返回 insufficient；结论只用 hhi_equity，hhi_total 仅展示；跨账号 404；参数缺失 422 | fx_strategy | P1 |
| API-162 | strategy_rule_create | 201 draft（`manual-*`、`manual_edited=true`）；同版本同 rule_type 重复 409 STRATEGY_RULE_CONFLICT（DB 部分唯一索引兜并发）；其他规则带 rule_params 422 | fx_strategy | P1 |
| API-046 | journal_create_link | 201、round_id 关联；跨用户 404 | fx_base | P0 |
| API-047 | journal_list_filter | 200 按 round_id 过滤，仅本人 | fx_base | P0 |
| API-048 | journal_update_version | version+1；旧 If-Match 409 | fx_base | P1 |
| API-049 | journal_delete | 204；列表不再返回 | fx_base | P1 |
| API-050 | journal_prompts_after_close | 平仓后 200 含对照项；无买卖建议 | fx_round30 | P1 |
| API-051 | journal_summary_quarter | 200 含兑现率与理由类型统计 | fx_base | P1 |
| API-052 | alerts_trigger_payload | 200 含 rule_code/payload；无建议词 | fx_alert | P1 |
| API-053 | alerts_ack | 200 acked_at 非空 | fx_alert | P1 |
| API-054 | notifications_list | 200 仅本人通知 | fx_alert | P2 |
| API-055 | settings_get（已实现） | 200 含五组偏好生效值 + `benchmark` 引用 + version/ETag（`llm` 组含目录与 available）；无行返回默认视图且 `updated_at=null`、`benchmark.source=default`；`If-None-Match` → 304；`benchmark_window` 越界 422；只读 | fx_settings | P0 |
| API-096 | settings_patch（已实现） | 200 + ETag；If-Match 必填/非法 422；CAS 冲突 409；未知键/只读键/空 body 422；`llm` 组 provider/model 必须同时提交且命中目录否则 422；无变更不 bump；幂等重放；审计仅在有变更时写入；跨用户互不影响 | fx_settings | P0 |
| API-097 | settings_trade_flags_rebuild（已实现） | 202 + Location；Idempotency-Key 必填；months 格式/上限/scope 冲突 422；同参复用 X-Job-Reused；异参 409；重放幂等；重建后行指纹为当前 flags_hash；跨用户互不影响 | fx_settings | P1 |
| API-110 | settings_reset_bill_data（已实现） | 200 含 deleted/total；Idempotency-Key 必填/非法 422；重放幂等；仅清本人 ledger/review 数据且跨用户互不影响；admin 403 | fx_settings | P1 |
| API-111 | settings_trade_flags_status（已实现） | 200 含 needs_rebuild/reasons/flags 计数；有账单无当前口径 → NO_CURRENT_FLAGS；旗标未完全覆盖账单 → INCOMPLETE_COVERAGE；pending 行情未覆盖不触发、覆盖后触发 PENDING_MARKET_COVERED；只读不改行；跨用户隔离；admin 403 | fx_settings | P1 |
| API-056 | settings_benchmark_switch（已实现） | 200 + `benchmark.source=user`；`benchmark_id=null` → 恢复默认 + `source=default`（AC-18，API-085 跟随默认）；If-Match 必填，CAS 冲突 409；未知 id → 422 UNKNOWN_BENCHMARK；无行情 → 422 BENCHMARK_DATA_UNAVAILABLE；覆盖<90% → 422 BENCHMARK_L3_INSUFFICIENT_HISTORY；幂等重放；审计；入队 refresh_round_insights；GET /nav 的 benchmark_id 随之变化 | fx_base | P1 |
| API-163 | benchmarks_search（已实现） | 200；`q=510300` 命中代码/名称；历史别名不参与；目录缺失 → `status=catalog_missing` + `degraded=true`；`kinds`/`limit`/`window` 越界 422；只读 | fx_base | P1 |
| API-057 | settings_privacy_llm_off | 200；LLM 关闭后 chat fallback=true | fx_llm_off | P1 |
| API-058 | settings_behavior_rules_effect | 200；触发后 alerts 增加对应 rule_code | fx_alert | P1 |
| API-059 | exports_create_meta | 202；下载含 meta.definition_version/schema_version | fx_base | P0 |
| API-060 | exports_download_expiry | 200 Content-Disposition；过期 410 EXPORT_EXPIRED | fx_expired_export | P0 |
| API-061 | jobs_list_backlog | 200 支持 status 过滤并含积压统计 | fx_base | P1 |
| API-062 | jobs_detail_progress | progress∈[0,100]；终态含 result_ref | fx_base | P0 |
| API-063 | jobs_sse_stream | 200 text/event-stream；progress 单调；done 后 result_ref 可 GET | fx_base | P0 |
| API-064 | jobs_cancel | 202；终态 cancelled；已终态 409 | fx_base | P1 |
| API-065 | audit_logs_own_events | 200 含 login/token.revoke；跨用户不可见；UTC；source null | account_factory/owner_engine | P0 |
| API-066 | admin_audit_no_trades | admin 200；user 404；响应无交易字段；上海日桶 | account_factory/owner_engine | P1 |
| API-067 | admin_status_backlog | admin 200 含队列积压；user 403 | fx_base | P1 |
| API-068 | admin_backup_trigger | 202；GET backups 含 checksum/verified | fx_base | P1 |
| API-069 | admin_backups_list | 200；user 403 | fx_base | P1 |
| API-070 | admin_restore_drill | 202 并产生演练记录 | fx_base | P1 |
| API-071 | ops_healthz | 200 且 status=ok（不查 DB） | — | P0 |
| API-072 | ops_readyz | 200 db=ok/schema_version>0；迁移滞后 503 | — | P0 |
| API-073 | ops_version | 200 含 version/api_version/git_sha/schema_version | — | P0 |
| API-074 | ops_prometheus | 200 text/plain 含 http_requests_total | — | P1 |
| API-075 | contract_openapi_snapshot | info.version 与 /version 一致；path 集合==§1 | — | P0 |
| API-076 | errors_catalog | 200 code 列表 ⊇ §3，每码含 user_message/what_to_do | — | P1 |
| API-077 | chat_session_ensure | 首次 201；再次 200 且 conversation_id 相同；admin 403 | fx_base | P1 |
| API-078 | chat_answer_citations | 200 answer+citations/claims/context_usage；LLM 关闭仍答；同幂等键同一 turn_id；LLM 故障 degrade_reason；跨用户 404 | fx_llm_off | P1 |
| API-112 | chat_conversation_get | 200 单会话+分页消息；跨用户 404；admin 403 | fx_base | P1 |
| API-113 | chat_trace_get | 200 turn/tool_calls/llm_calls/events/answer；tool/llm 调用与事件稳定关联（event_seq/ref_id，报告 turn 同口径）；跨用户 404 | fx_base | P1 |
| API-114 | chat_replay | deterministic 匹配；llm/full 可跑；跨用户 404 | fx_base | P1 |
| API-115 | chat_conversation_delete | 204；重复 204；聊天/时间线硬删，trace/events 404 | fx_base | P1 |
| API-116 | chat_turn_events | 200 items/next_seq/complete；seq 单调；after_seq 增量；跨用户/删除后 404 | fx_base | P1 |
| API-120 | chat_capabilities_get | 200 domains/intents/tools/limits/suggestions；suggestions 与空态 chips 同源；advice 不可用；admin 403、无 token 401 | fx_base | P1 |
| API-122 | chat_turn_stop | 200；运行中 stop→paused 且 turn 落库 paused（无终结消息）、槽位释放再发不 429；不在途/不存在/他人→already_terminal（不泄露）；并发 send→429 CHAT_TURN_IN_PROGRESS+Retry-After；异常也释放槽位 | fx_base | P1 |
| API-123 | chat_turn_resume | 暂停轮 resume→SSE done ok/degraded 并落 assistant 消息、pending_turn 消失；他人/不存在 404；已结束 409 CHAT_TURN_NOT_RESUMABLE；并发 429；旧 graph_version 409 | fx_base | P1 |
| API-124 | chat_turn_clarify | awaiting_input 轮 clarify→续跑终态并落消息；非 awaiting_input 409；超 2 轮 abort；他人 404；并发 429 | fx_base | P1 |
| API-079 | metrics_detail_single | 200 且 definition_version/inputs_hash/data_as_of 齐全；blocked 无 value | fx_round30 | P0 |
| API-080 | trades_detail_owner | 200 且字段与列表一致；跨用户 404 | fx_base | P0 |
| API-081 | assets_daily_series | 200 日期倒序且 06-30 行金额==oracle（含 daily_return_pct）；未构建 items=[]+build.state=missing；blocked 行数值全 null；from/to 闭区间/status/sort/limit 校验；跨用户 0 条、admin 403 | fx_round30 | P0 |
| API-082 | assets_build_incremental | 202+Location/Retry-After 且 type=build_assets；同 key 重放同一 job_id+Idempotency-Replayed；同参 X-Job-Reused、异参 409；drain 后 build.last_mode=incremental 且 last_rows_written==窗口天数<rows_count；无锚点 build.last_status=blocked | fx_round30 | P0 |
| API-083 | rebuild_period_orchestration | 202+Location 且 type=rebuild_period；同 key 重放 Idempotency-Replayed、同参 X-Job-Reused、异参 409；drain 后 job.result 四阶段键齐全、metric_result 该 period 恰核心 10 行（include_exploratory=true 则 18 行含 M1）；阶段 rounds→assets→nav→metrics 顺序与 progress 单调；运行中异参 409、可 cancel；缺 key/坏 period 422、read PAT/admin 403；年度 token 落该年 10/18 行、自定义区间 persisted=0 且不落库 | fx_round30 | P0 |
| API-084 | dashboard_two_sections | 200 且两板块字段齐全；最新资产日=headline、全历史=计数/最赚最亏/回撤；`metrics_period` 为 as_of 所在自然年、`metrics_period_start`=1/1、`metrics_period_end`=as_of（as_of=次年初 → 年度翻到该年）；`links.metrics` 指向年度 token；未构建 asset_overview 全 null+build_state=missing；blocked 快照不输出 0；`build` 为只读构建摘要（与 API-081 的 `build` 同源 additive：state/last_built_at/last_built_through/rows_count/definition_version 等），供前端判定 stale 并与资产页共用去重指纹；当前持仓 `holdings[]` 含 `holding_trading_days`（真实基准日历，从当前持仓首买计到快照日，与回合洞察 holding_trading_days 同口径；日历/首买缺失 → null，不伪造 0）；跨用户 404、admin 403；无写副作用（不建 job/不写表） | fx_round30 | P0 |
| API-085 | assets_chart_view（已实现） | 200 + `status=ok/degraded/empty`；points 升序且保留 blocked/节假日/基期前行；三线基期=100（`total_index`/`cum_return_index`/`benchmark_index`）；`cum_return_index` 由 `daily_return_units` 复利，`cum_return_amount_label` 为全历史累积收益额（当日总资产−全历史首个正资产日总资产−期间净转入/出，不随图窗基期重置）；blocked 行数值 null 且 `blocked=true`、不计入 `n_points`；`limit` 为可绘制点数；未构建 `status=empty`；无正资产且无 blocked → `empty` 优先；基准缺失/陈旧 → `degraded` + `degraded_reasons/missing`；跨用户空序列、admin 403、无 token 401；limit 0/501→422；只读无副作用 | fx_round30 | P0 |
| API-087 | sectors_overview | 200 且行业 `Σ market_value + unclassified == equity_market_value`、`Σ weight ≈ 1`；hhi/effective_n/top1/top3 与 golden 一致；概念 `Σ exposure>1` 时 caveat 非空 + weight_mode=overlapping；未同步 200+missing 全 null；coverage<0.90→insufficient+hhi=null；未来 as_of/level/taxonomy→422；benchmark=nope→422 UNKNOWN_BENCHMARK；limit=501→422；admin 403、无 token 401、B 账号隔离；If-None-Match→304 空 body；只读无副作用；概念过滤 hide/exclude 的行裁剪、`filtered_*`、悬空 code、ETag/Cache-Control 与 `off` 零变化 | fx_sector | P0 |
| API-088 | sectors_catalog | 200 且 items 按 (level,sector_code) 升序、L3 path 恰 3 层、L1/L2 member_count 为后代去重求和；未同步 200+items=[]+catalog_version=null+SECTOR_DATA_MISSING；is_active=false 默认不返回；损坏 cursor→400 INVALID_CURSOR；taxonomy/level 非法→422；admin 403、无 token 401 | fx_sector | P1 |
| API-090 | trade_reason_upsert（已实现） | 201/200；If-Match 旧值 409；跨用户 404；理由写入后 ETag 变化；审计无明文 | fx_round_insights | P0 |
| API-091 | trade_reason_delete（已实现） | 204；重复删除 204；跨用户 404 | fx_round_insights | P0 |
| API-092 | round_insights_list（已实现） | 200；路由不被 `/{round_id}` 吞；筛选/排序白名单；`_pct/_display/label`；缺失 null 不 0；n<30 不排名；`bucket_basis` 透出且 fill/回合不相加；`security_type` 过滤后 items 与 summary 同源收敛、四类完备（四类之和 == 全量）、非法值 422；卖飞新增 abs+label 且原带符号字段不变；`flag_glossary` 覆盖 16 个枚举值且中英文说明非空；同日先卖后买不误判加仓（按 `line_no` 稳定序） | fx_round_insights | P0 |
| API-093 | round_insights_detail（已实现） | 200；逐笔理由/5/10/20 四口径；fill 级 `holding_trading_days/bucket`；跨用户 404；不混旧/新持有天；`flag_glossary` 与列表同源同序 | fx_round_insights | P1 |
| API-094 | round_insights_refresh（已实现） | 200/202+Location；Idempotency-Key 重放；单飞；data_as_of=DB max；GET 不写 | fx_round_insights | P1 |
| API-095 | dashboard_trade_flags（已实现） | 200；months=6/12/24 月边界跨年正确；只本人数据；未构建月份显式 0；单月收益=资产日表日收益按月复利（value_bp/pct/display/sign 后端给），无资产行月份 available=false+value_bp=0+amount=null，blocked/旧版本行不参与，覆盖不足 partial；金额=daily_pnl 当月累加（已剔出入金，含分红/打新）；只读 | fx_round_insights | P1 |


> **实现说明（API-090~094，2026-11-05）**：上述 5 行已实现并通过 `test_api_090_091_trade_reasons.py`、`test_api_092_094_round_insights.py`、`test_api_028_031_rounds.py`、契约与隔离矩阵；OpenAPI 示例与 SDK 已同步。既有端点的验收矩阵不变（当前 §1 共 110 个登记端点）。

### 6.1 端到端脚本（5 条，覆盖「注册登录 → PAT → preview → commit → 取指标 → 生成并读取月报」）
```bash
BASE=https://api.example.com/api/v1
curl -sS -X POST $BASE/auth/register -H 'Content-Type: application/json' \
  -d '{"email":"a@ex.com","password":"CorrectHorse9","accept_tos":true}'
JWT=$(curl -sS -X POST $BASE/auth/login -H 'Content-Type: application/json' \
  -d '{"email":"a@ex.com","password":"CorrectHorse9"}' | jq -r .access_token)
curl -sS -X POST $BASE/tokens -H "Authorization: Bearer $JWT" -H 'Content-Type: application/json' \
  -d '{"name":"ci","scopes":["read","write"]}' | jq -r .token > pat.txt
```
```bash
PAT=$(cat pat.txt)
curl -sS -X POST $BASE/imports/preview -H "Authorization: Bearer $PAT" \
  -F file=@huatai_2026-09.xlsx -F mode=full | tee preview.json | jq '.estimated,.warnings'
curl -sS -X POST $BASE/imports -H "Authorization: Bearer $PAT" -H 'Content-Type: application/json' \
  -H "Idempotency-Key: $(uuidgen)" -d '{"preview_id":"'$(jq -r .preview_id preview.json)'","mode":"full"}' \
  | tee commit.json | jq '.job_id,.batch_id'
```
```bash
JOB=$(jq -r .job_id commit.json); BATCH=$(jq -r .batch_id commit.json)
for i in $(seq 1 30); do S=$(curl -sS $BASE/jobs/$JOB -H "Authorization: Bearer $PAT" | jq -r .status)
  [ "$S" = succeeded ] && break; sleep 1; done
curl -sS $BASE/imports/$BATCH -H "Authorization: Bearer $PAT" | jq '.counts'
```
```bash
curl -sS "$BASE/metrics?ids=win_rate,pnl_ratio,de&period=2026-09" -H "Authorization: Bearer $PAT" \
  | jq '.items[] | {metric_id,value,n,sample_status,definition_version}'
curl -sS "$BASE/metrics/de/explain?period=2026-09" -H "Authorization: Bearer $PAT" | jq '.conclusion,.drilldown'
curl -sS "$BASE/metrics/de/drilldown?period=2026-09" -H "Authorization: Bearer $PAT" | jq '.items[0]'
```
```bash
RID=$(curl -sS -X POST $BASE/reports -H "Authorization: Bearer $PAT" -H 'Content-Type: application/json' \
  -H "Idempotency-Key: $(uuidgen)" -d '{"type":"monthly","period":"2026-09"}' | jq -r .report_id)
for i in $(seq 1 30); do S=$(curl -sS $BASE/reports/$RID -H "Authorization: Bearer $PAT" | jq -r .status)
  [ "$S" = succeeded ] && break; sleep 1; done
# 正文在详情 content（Markdown）；无下载端点，执行过程用 turn_id 调 /chat/turns/{turn_id}/trace
curl -sS "$BASE/reports/$RID" -H "Authorization: Bearer $PAT" | jq -r .content | grep -c '2026-09'
```

## §7 契约治理
1. **生成与快照**：FastAPI `app.openapi()` → `make openapi-export` 输出 `openapi/openapi.json`（`sort_keys=True`、UTF-8、无时间戳），PR 必须同 commit 更新快照；CI `make api-contract-check` 阻断漂移。
2. **破坏性变更（必须升 `/api/v2`）**：删除/改名端点、path、`operationId`；新增必填参数或请求体字段；删除响应字段、可选改必填、类型/格式变更；删除枚举值；收紧认证/scope；成功状态码变更；分页/幂等语义变更。**非破坏**：新增可选参数/响应字段/端点/错误码、放宽校验、新增枚举值（客户端必须忽略未知）。
3. **`operationId` 规范**：`<domain>_<action>[_object]` snake_case，domain 取 §1 域前缀（`auth/account/tokens/imports/trades/summary_rules/reconciliation/rounds/nav/assets/metrics/attribution/trends/diagnostics/reports/shares/journal/alerts/notifications/settings/exports/jobs/audit/admin/ops/chat`；**注**：本仓既有实现的实际 operationId 为 camelCase，如 `listAssets`/`buildAssets`，以 §1/OpenAPI 为准），action ∈ `list/get/create/update/delete/restore/revoke/run/cancel/download/stream/ack`；例 `imports_create`、`metrics_get_batch`、`jobs_stream_events`。发布后入 `openapi/operationId.lock.json`，改名视为破坏性变更。
4. **示例与错误码强制**：每 operation ≥1 个 2xx 示例（金额定点字符串、比率小数）、每个可返回错误在 `responses` 给 `application/problem+json` 示例、`x-error-codes` 列全 §3 code、`x-required-scope`、`x-idempotent`、`x-async`；缺任一项 CI 失败。
5. **契约测试与 SDK**：Schemathesis 对 staging（空库 + fixture）跑 `--checks all`；越权/幂等/游标负向用例由 API 验收套件覆盖；前端 SDK 由 `openapi-typescript` + `orval` 生成（TanStack Query hooks），`pnpm gen:sdk`，生成物 diff 非空即失败；**禁止手写请求类型**。
6. **版本兼容**：`/api/v1` 至少服务一个大版本；弃用端点响应头 `Deprecation` + `Sunset`，提前 ≥90 天在 CHANGELOG 与 `/version` 标注；expand-contract 迁移保证滚动升级期间新旧副本并存。

## §8 FR → API 追溯表（28/28 全覆盖）

| FR | 覆盖端点 API-ID | 验收要点 |
|---|---|---|
| L1 部署与服务化 | API-071~074、API-067 | `/healthz` 200；`/readyz` 200 含 db/schema_version、迁移滞后 503；`/version` 可读；滚动重启 5xx<0.1% |
| L2 认证授权与隔离 | API-001~006、API-017、API-030、API-065、API-066 | 注册 201/重复 409；登录 5 次 429；refresh 轮换+复用 401；跨用户 404；admin 读明细 403 |
| L3 两阶段导入 | API-010~016、API-061~063 | preview 不落库；commit 202→succeeded；重复文件 inserted=0；撤销后行数回退；同幂等键同 job |
| L4 数据维护修复 | API-017~021、API-080 | PATCH version 递增、旧版 409；软删默认不可见；restore 后指标 diff=0；历史可查 |
| L5 摘要分类与隔离区 | API-014、API-016、API-022~025 | 默认规则存在；未知摘要入隔离区且行号精确；规则变更后重跑生效；打新不断链 |
| L6 对账自证 | API-026、API-033 | 断链精确到行、diff≤0.01；首次调用补差 `filled_count=1`、`status=degraded`，再次调用 `break_count=0` 且补差行可查；`nav_return` 的阻断语义见 API-033 |
| L7 数据主权 | API-006、API-059、API-060、API-068~070 | 导出 202→下载 200、过期 410；备份含 checksum/verified；注销物理删除+审计 |
| L8 完整 REST 查询 | API-017、API-080 | 游标无重无漏；非法 sort 400；fields 裁剪；If-None-Match 304 |
| A1 PAT | API-007~009、API-033 | 明文仅一次；列表无明文；撤销后 401；只读 PAT 写 403；过期 401 |
| A2 契约与可验收 | API-073、API-075、API-076 | openapi info.version 与 `/version` 一致；每 operation 有示例/错误码/operationId；契约检查退出码 0 |
| A3 限流与配额 | API-028、API-038、API-039、API-059、API-061、API-067 | 第 N+1 次 429 + Retry-After；同参重算同 job；并发上限 429 |
| A4 审计日志 | API-065、API-066 | 含 login/token.revoke 且字段齐全；跨用户不可见；admin 视图无明细 |
| R1 数据服务化 | API-029、API-030 | 导入 job 成功后 /rounds 立即可见；跨用户不可见 |
| R2 期初资产与回合 | API-027~031、API-062~064、API-107~109 | 202→succeeded；pnl≤0.01、收益≤1bp；FIFO trade_id 集合一致；bridge balanced；超卖修订注入行可撤回且重算后回合闭合 |
| R3 净值与收益 | API-032 | points/summary 字段齐全；blocked 无资产值；日收益 vs oracle≤1bp |
| R4 选股诊断 | API-038、API-033 | 202→succeeded；domain=selection 含 BHAR/t/n/CI；as_of 无未来数据 |
| R5 择时与绩效 | API-033、API-056、API-079 | timing 全字段含 n/CI/sample_status/data_as_of；默认基准显式标注 |
| R6 行为偏差 | API-033 | de 含 value/CI；处置效应 fixture de>0 且 CI 不含 0；无效应 fixture CI 含 0 |
| R7 归因 | API-036 | Σfactor+residual==total_pnl（≤0.01）；rank 1..5 连续；blocked 不输出金额；degraded/insufficient 以 `missing[]`/`sample_status` 披露（2026-11-02 08g 更新；2026-11-04 口径：降级只看未归因标的损益，`ipo_pnl` 独立桶，gap/bar fallback/lookahead 为 info） |
| R8 统计可信度 | API-033、API-034、API-052、API-079 | n<10 → insufficient 且无结论；n≥30 有 CI；exploratory 不进行动建议 |
| D1 Web SPA | API-005、API-029、API-032、API-033、API-036、API-040、API-047、API-055、API-110/111 等全部读端点 | 页面数据端点 100% 登记并过验收；`GET /` 200 |
| D2 月报/年报 | API-039~041、API-125~128、API-062 | 202→succeeded；详情含 Markdown 正文 + turn_id；每 period 最新 2 份；模板乐观锁冲突 412；自动报告状态可查；数字与 metrics 一致（2026-12-13 修订：移除 API-042 下载） |
| D3 人话与下钻 | API-033~035 | explain 含 conclusion/method/drilldown；无裸术语；drilldown 端点可调非空 |
| D4 交易日志 | API-046~051 | 201；按 round_id 过滤；平仓后 prompts；季度 summary；跨用户不可见 |
| D5 趋势 | API-037 | points 含 definition_version；断点 breaks 且 segment 区分 |
| D6 行为规则与提醒 | API-052、API-053、API-057、API-058 | PUT 200；alerts 含 rule_code/payload；ack 200；无买卖建议 |
| D7 对话 | API-077、API-078、API-112~116、API-120、API-122/124/125 | 201/200；citations 可追溯；LLM 关闭仍答金额；单会话/回放/降级可验证；能力目录与空态建议同源；停止=暂停可 resume 续跑；澄清挂起 awaiting_input 并可 clarify 续跑；新 turn 开启即作废旧 pending turn（CHAT_MAX_INFLIGHT 在途闸门，429 CHAT_TURN_IN_PROGRESS） |
| D8 通知与分享 | API-043~045、API-130、API-054 | 分享 201 含 url；重复创建 200 同链接；匿名 200 仅快照（no-store/noindex）；撤销 410；通知仅本人 |
