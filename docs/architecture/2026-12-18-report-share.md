# 报告分享（月报/年报匿名链接）开发设计

- **状态**：已实现（后端，2026-12-18）；前端匿名页 `/s/<token>` 由前端任务承接
- **范围**：API-043 / API-044 / API-045 / API-130；迁移 `0032_report_share`
- **前置**：报告生成 API-039~041/129（[LLM 可定制报告](2026-12-13-llm-skill-md-reports.md)）

## 1. 目标与非目标

目标：按 `report_id` 生成分享链接，匿名只读、可撤销、撤销后可再生成；刷新页面仍能回显完整链接。

非目标：
- 不做有效期 UI（**永久到撤销**，`expires_at` 恒 `NULL`，列保留以后扩展）；
- 不分享 trace / 工具调用 / LLM 原文 / 用户或账户信息；
- 不做 PDF/HTML 导出（API-042 已移除）；
- 不做多链接（一报告一活跃链接）。

## 2. 用户可感知行为

| 场景 | 行为 |
|---|---|
| 对成功报告点分享 | 201，返回 `url`（`PUBLIC_WEB_BASE_URL` + `/s/<token>`） |
| 重复点分享/刷新 | 200，返回同一 `share_id` 与同一 `url`（不新建） |
| 打开链接（未登录） | 200，渲染创建时 Markdown 快照（含附录） |
| 撤销 | 204；匿名访问立即 410 `SHARE_EXPIRED`；可再生成新链接 |
| 报告重新生成 | 旧链接仍显示分享时点的快照 |

## 3. 数据模型（`review.report_share`）

| 列 | 说明 |
|---|---|
| `share_id` | `shr_` + ULID，主键 |
| `report_id` | FK → `review.report`，`ON DELETE CASCADE` |
| `user_id` | FK → `platform.user`，`ON DELETE CASCADE`（显式归属过滤） |
| `token_hash` | sha256(明文)，**唯一**，查询键 |
| `token_plain` | 明文 token（用于刷新回显完整 URL，见 §5 风险） |
| `token_prefix` | 前 8 位（列表/审计展示） |
| `content_snapshot` | 创建时完整 Markdown（含附录） |
| `type` / `period` / `data_as_of` / `generated_at` | 快照元数据 |
| `created_at` / `revoked_at` / `expires_at(NULL)` | 生命周期 |
| `access_count` / `last_accessed_at` | 匿名访问计数（时间戳 1 小时节流） |

约束：`uq_report_share_active (report_id) WHERE revoked_at IS NULL` —— 一报告一活跃链接，撤销后索引释放可再生成。

## 4. Token 与匿名读路径

- `generate_share_token()`（`stock_platform/security.py`）：`shr_` + 43 位 base62（≈256 bit），返回 `(明文, prefix, sha256)`，与 PAT 同规格。
- 匿名 `GET /shares/{token}`：仅按 `token_hash` 精确匹配单行，不做任何模糊查询；返回快照，不触碰 `review.report` / `chat_message`（少一次租户上下文与 RLS 依赖）。
- 400/404 区分：畸形 token（长度/前缀）→ 422 `VALIDATION_ERROR`（path 校验）或 404；未知 → 404；已撤销/已过期 → 410 `SHARE_EXPIRED`；超限 → 429（`Retry-After`）。
- 限流：`share:<sha256前16>` 与 `share_ip:<ip_hash>` 双桶（`REPORT_SHARE_RATE_LIMIT` / `REPORT_SHARE_IP_RATE_LIMIT`，窗口 `REPORT_SHARE_RATE_WINDOW_SECONDS`）。
- 响应头：`Cache-Control: private, no-store`、`X-Robots-Tag: noindex, nofollow, noarchive`（复用全局 `Referrer-Policy: no-referrer` / `X-Frame-Options: DENY`）。
- 日志/指标：`RequestContextMiddleware` 优先用路由模板；未匹配时对 `/shares/<token>` 做 `<redacted>` 归一化，token 不落日志与 Prometheus 标签。

## 5. 安全边界与已知风险

1. **能力表（无 RLS）**：匿名读没有 `app.user_id`，本表按 `platform.api_token` 先例**不启用 RLS**；owner 侧操作（创建/查询/撤销）由仓储显式 `user_id` 过滤。同步登记：
   - `backend/tests/integration/test_platform_rls.py` 的 `EXEMPT_TABLES`；
   - `scripts/ci/gate_rls_coverage.py` 的 `ALLOWLIST`（附原因）；
   - `backend/tests/conftest.py` 的逐用例 TRUNCATE 清单。
2. **`token_plain` 明文入库（已知风险）**：为满足“刷新回显完整 URL”，token 以明文列保存。等价于“DB 泄露 == 链接泄露”，需与 `platform.api_token` 同等级保护（最小权限、备份加密、禁止导出该列）。若后续引入 KMS/`cryptography`，可平滑替换为密文列并在读取时解密。
3. **跨租户**：创建/查询/撤销一律先 `ReportRepository.get_for_user`，越权 → 404；admin → 403 `ADMIN_CANNOT_READ_TRADES`。
4. **撤销立即生效**：读路径每次查库校验 `revoked_at`，无缓存、`no-store`。
5. **审计**：创建/撤销写 `report.share.create` / `report.share.revoke`（meta 只含 `report_id`/prefix，不含明文 token）；匿名访问**不写审计**，只做计数与 `last_accessed_at`（best-effort，单条 UPDATE）。
6. **快照语义**：链接内容固定为分享时点；报告重生成、模板修改都不影响旧链接。

## 6. 与既有能力的兼容

- 报告生命周期：仅 `status=succeeded` 且有 assistant 正文可创建（否则 409 `REPORT_NOT_READY`）；重新生成产生新 `report_id`，不影响旧 share。
- SSE（API-129）/trace（API-113）：匿名链接不暴露；分享页面只渲染 `content`。
- 自动报告：不自动创建分享；`trigger=auto` 报告与 manual 同样可手动分享。
- 契约：`API-Catalog` §1/§2.3/§6 已补齐 043~045 与 130；§3 复用既有 `SHARE_EXPIRED(410)`，未新增错误码；`contracts/openapi.json` 快照与 `openapi_meta` 元数据同步（SDK 由前端任务生成）。

## 7. 配置

| 变量 | 默认 | 说明 |
|---|---|---|
| `PUBLIC_WEB_BASE_URL` | `""`（回退 `STOCK_PUBLIC_URL`，再缺省 `http://localhost:5173`） | 分享链接前端基址（不含结尾斜杠） |
| `REPORT_SHARE_RATE_LIMIT` | 60 | 每 token 每窗口上限（0 关闭） |
| `REPORT_SHARE_IP_RATE_LIMIT` | 120 | 每 IP 每窗口上限（0 关闭） |
| `REPORT_SHARE_RATE_WINDOW_SECONDS` | 60 | 限流窗口 |

## 8. 测试与验收

- `backend/tests/api/test_api_043_045_report_share.py`：创建/重复创建、回显、撤销幂等、再生成、跨租户 404、admin 403、未就绪 409、未知 404、no-store/noindex、429、快照不随报告更新、审计留痕。
- `backend/tests/unit/api/test_middleware_redaction.py`：日志路径 token 脱敏。
- `backend/tests/contract/test_openapi_contract.py`：108 operation / 97 JSON 2xx 示例。
- 门禁：`ruff`、`mypy`、`import-linter`、`api-snapshot`、`api-check`、`gate_endpoint_coverage`、`gate_rls_coverage`。
- 说明：当前沙箱无 PostgreSQL（5433 不可达），依赖 DB 的集成/API 用例未在此环境执行，需在 Docker 开发库复跑。
