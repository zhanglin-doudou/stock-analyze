# 人物画像分享（按时间区间）开发设计 v1.0

> 状态：已实施（2026-12-28）；实现记录见 §8。
> 范围：按指定时间区间开启/撤销人物画像分享；未登录用户通过 `/s?token=xxx&type=persona` 只读查看该区间**最新**画像，仅展示「总体概览」「数据源与证据」两个模块；未开启或已撤销分享跳转 404。
> 非目标：不做多链接、分享历史、有效期 UI（永久有效，撤销即失效）；不分享「与上期对比」「历史年度卡片」、生成过程与账号信息；不改 `report_share` 既有行为。

## 1. 结论与关键决策

| 编号 | 决策 | 说明 |
|---|---|---|
| D1 | 一区间一活跃链接 | 同一用户 + `(period_start, period_end)` 至多一条活跃分享；首次开启 201，重复开启返回原链接（200） |
| D2 | 分享读取「当前最新」 | 读路径按同一区间取 `computed_at` 最新快照（同时间取 `id` 最大），不复制快照；重建画像后链接内容自动更新。只匹配精确区间，不走 API-158 的 `latest_covering` 兼容回退 |
| D3 | 能力 token 匿名读 | 复用 `generate_share_token()`（`shr_` + 43 位 base62）与 `sha256` 查找；新表 `review.persona_share` 独立于 `review.report_share`；表无 RLS（与 `report_share` 同先例），owner 侧仓储显式收 `user_id` |
| D4 | 路由复用 `/s` | 前端公开路由 `/s?token=xxx&type=persona`；既有报告分享 `/s/:token` 不变。接口 404 / 410 前端统一 `replace` 跳 `/404`，不暴露 token、不跳登录 |
| D5 | 模块复用 | 从 `PersonaPage.tsx` 抽出「总体概览」「数据源与证据」为只读/编辑双模式组件；登录页与公开页共用，公开页隐藏生成短评、调整策略等操作入口 |
| D6 | 短评只展示结果 | 公开页仅在 `comment.status == "ok"` 时展示短评正文；其余状态不展示生成/重试按钮，也不展示账号维度缺口诊断 |
| D7 | API 编号 | 使用 **API-168~171**（旧设计中的 API-165~167 为未落地的短评提示词接口，不复用该编号） |

## 2. 总体流程

```text
登录用户 /persona（已选区间且有精确区间快照）
  └─ 点统一「生成链接」→ POST /persona/shares（period_start/period_end）
       ├─ 无活跃链接：生成 token，落 review.persona_share，返回 url = PUBLIC_WEB_BASE_URL + /s?token=...&type=persona（201）
       └─ 已有活跃链接：直接返回同一 url（200）
  └─ 刷新页面/切换区间：GET /persona/share?period_start=&period_end= 回显活跃链接
  └─ 撤销：DELETE /persona/shares/{share_id}（204，幂等）

未登录用户打开 /s?token=...&type=persona
  └─ GET /persona-shares/{token}（匿名，限流 + no-store/noindex）
       ├─ 200：返回 { snapshot, comment } → 复用组件渲染两个模块
       ├─ 404/410：前端 <Navigate to="/404" replace />
       └─ 429/5xx/网络错误：展示可重试错误态，不跳登录、不跳 404
```

## 3. 后端设计

### 3.1 数据模型（迁移 `0041_persona_share`）

新表 `review.persona_share`：

| 列 | 类型 / 约束 | 说明 |
|---|---|---|
| `share_id` | `VARCHAR(40)` PK | 新前缀 `psh` + ULID（`PREFIX_PERSONA_SHARE`） |
| `user_id` | UUID FK `platform.user(id) ON DELETE CASCADE` | 归属；owner 侧查询显式过滤 |
| `period_start` / `period_end` | `DATE NOT NULL` | 分享区间；CHECK `period_start <= period_end` |
| `token_hash` | `VARCHAR(64) UNIQUE NOT NULL` | `sha256(token_plain)`，匿名读唯一查询键 |
| `token_plain` | `VARCHAR(64) NOT NULL` | 刷新回显完整 URL；与 `report_share` 同级保护要求 |
| `token_prefix` | `VARCHAR(16) NOT NULL` | 展示/审计用前缀 |
| `created_at` | `TIMESTAMPTZ NOT NULL` | 创建时间（Clock 注入） |
| `revoked_at` | `TIMESTAMPTZ NULL` | 撤销时间；非空即失效 |
| `expires_at` | `TIMESTAMPTZ NULL` | 恒 `NULL`（永久到撤销，保留列） |
| `access_count` / `last_accessed_at` | `BIGINT` / `TIMESTAMPTZ NULL` | 匿名访问计数，`last_accessed_at` 1 小时节流 |

约束与配套：
- 部分唯一索引 `uq_persona_share_active ON (user_id, period_start, period_end) WHERE revoked_at IS NULL`：一区间一活跃链接，撤销后可重新生成。
- **无 RLS**（能力表）：匿名没有 `app.user_id`，唯一匿名入口是按 `token_hash` 精确查询；owner 创建/回显/撤销一律在 `state.db.session(user_id=...)` 下显式按 `user_id` 过滤。需同步登记 `backend/tests/integration/test_platform_rls.py` 的 `EXEMPT_TABLES`、`scripts/ci/gate_rls_coverage.py` 的 `ALLOWLIST`、`backend/tests/conftest.py` 的逐用例 TRUNCATE 清单。
- API-110 重置账单数据时在 `persona_snapshot` 之前清理 `persona_share`（`routers/settings.py::_RESET_TABLES`）；账号删除由 FK 级联清理。

### 3.2 接口契约

统一沿用现有分享安全口径：写操作 `ctx.forbid_admin_trades()` + `require_write()`，读回显 `require_user()`；错误走 `ApiError(ErrorCode.*)`；token 不写审计。

| API-ID | 方法与路径 | 说明 | 成功 |
|---|---|---|---|
| API-168 | `POST /persona/shares` | body `{period_start, period_end}`；该区间有活跃链接直接返回原链接，否则创建。要求存在**精确区间**的最新快照，否则 409 `PERSONA_NOT_READY` | 201（新建）/ 200（已有）`{share}` |
| API-169 | `GET /persona/share?period_start=&period_end=` | 回显当前活跃链接；未开启/已撤销返回 `{share: null}` | 200 |
| API-170 | `DELETE /persona/shares/{share_id}` | 撤销；重复撤销 204，立即生效 | 204 |
| API-171 | `GET /persona-shares/{token}` | 匿名只读；按 token 查活跃分享，再取该区间最新快照 | 200 |

响应模型（`StrictModel`）：
- `PersonaShareOut { share_id, url, token_prefix, period_start, period_end, created_at, expires_at }`
- `PersonaShareMetaOut { share: PersonaShareOut | None }`
- `PersonaShareCreatedOut { share: PersonaShareOut }`
- `SharedPersonaOut { snapshot: PersonaSummaryOut, comment: PersonaCommentOut | None }`

`url` 由后端统一拼接：`f"{public_web_base_url.rstrip('/')}/s?token={token}&type=persona"`；基址沿用 `PUBLIC_WEB_BASE_URL → STOCK_PUBLIC_URL → http://localhost:5173` 的既有解析。

错误与边界：

| 场景 | 返回 |
|---|---|
| 区间倒置 / 非法日期 | 422 `VALIDATION_ERROR` |
| 区间无精确快照 | 409 `PERSONA_NOT_READY`（新增错误码，需同步 `ErrorCode`/`CATALOG`/API-Catalog §3） |
| 跨账号创建回显/撤销，或 admin 调业务接口 | 404 `NOT_FOUND` / 403 `ADMIN_CANNOT_READ_TRADES` |
| token 不存在、畸形或区间已无快照 | 404 `NOT_FOUND` |
| 已撤销或过期 | 410 `SHARE_EXPIRED` |
| 匿名访问超限 | 429 `RATE_LIMITED` + `Retry-After` |

字段约束：
- 创建/回显/撤销响应不返回明文 token（除 `url` 外无明文）；`persona_id`、`user_id`、邮箱等不进入匿名响应。
- 允许分享任何已有状态（`ok/partial/insufficient`）的精确区间快照；无快照不允许开启。
- 幂等：不强制 `Idempotency-Key`，由部分唯一索引 + 冲突回读保证重复创建返回同一链接（与 API-043 一致）。

### 3.3 匿名读取与安全

1. 先开无租户 session 做双桶限流（复用 `REPORT_SHARE_RATE_LIMIT` / `REPORT_SHARE_IP_RATE_LIMIT` / `REPORT_SHARE_RATE_WINDOW_SECONDS` 与 `share:` / `share_ip:` 桶）并按 `sha256(token)` 查 `persona_share`，得到归属 `user_id` 与区间并初判未撤销、未过期。
2. 再开 `state.db.session(user_id=row["user_id"], begin=True)` 会话：按 `token_hash`（或 `share_id`）复核仍为活跃分享，执行 `touch_access` 节流计数，再用 `PersonaRepository.latest_for_period(user_id, period_start, period_end)` 取该区间最新快照。**禁止使用请求参数伪造 user_id**；该归属只来自 token 命中的分享行。
3. 快照缺失 → 404；分享已撤销/过期 → 410。匿名访问不写审计，仅计数。
4. 响应头固定 `Cache-Control: private, no-store`、`X-Robots-Tag: noindex, nofollow, noarchive`（404/410/429 同样带）；日志/指标脱敏扩展 `/persona-shares/<token>`（`middlewares.py` 现有 `/shares/<token>` 规则旁增补，补单测）。
5. 创建/撤销写审计动作 `persona.share.create` / `persona.share.revoke`（加入 `AUDIT_ACTIONS` 并更新测试计数），meta 只含 `share_id`、`period_start/end`、`prefix`，不含明文 token 与 URL。

### 3.4 后端落点

| 文件 | 改动 |
|---|---|
| `backend/migrations/versions/0041_persona_share.py` | 建表、CHECK、部分唯一索引、down 可逆回 `0040` |
| `backend/packages/review/src/stock_review/models.py` | 新增 `PersonaShare` |
| `backend/packages/review/src/stock_review/repositories/persona_share.py` | owner 侧 `create/get_active/revoke`（显式 `user_id`）、匿名 `get_by_token_hash/touch_access` |
| `backend/packages/review/src/stock_review/application/persona_share.py` | 创建/回显/撤销/匿名读取用例；精确区间最新快照判定 |
| `backend/services/api/src/stock_api/routers/shares.py` | 新增 API-168~171（复用 `_NO_STORE_HEADERS` 与限流写法）；把 `_persona_summary_out`/`_persona_tag_out` 抽到共享模块供画像路由与分享路由共用 |
| `backend/services/api/src/stock_api/schemas.py` | 新增上述 4 个响应模型 + 创建入参 |
| `backend/packages/contracts/src/stock_contracts/errors.py` | 新增 `PERSONA_NOT_READY`(409) |
| `backend/packages/contracts/src/stock_contracts/audit_actions.py` | 新增 2 个 `persona.share.*` 动作 |
| `backend/packages/platform/src/stock_platform/ids.py` | 新增 `PREFIX_PERSONA_SHARE = "psh"` |
| `docs/architecture/v2/API-Catalog.md`、`openapi_meta.py`、`gate_endpoint_coverage.py` | 登记 API-168~171、§3 错误码、§6 验收矩阵、operation 元数据与端点计数 |
| `backend/services/api/src/stock_api/routers/settings.py` | `_RESET_TABLES` 增 `persona_share`（先于 `persona_snapshot`） |

## 4. 前端设计

### 4.1 路由

| 路由 | 位置 | 行为 |
|---|---|---|
| `/s/:token` | 既有，保持不变 | 报告分享页（`SharedReport`） |
| `/s?token=xxx&type=persona` | 新增公开路由 `/s`（`RequireAuth`/`AppShell` 外） | 解析 query：`type=persona` 且 `token` 非空 → 渲染 `SharedPersona`；否则 `<Navigate to="/404" replace />` |
| `/404` | 新增公开路由（`RequireAuth` 外） | 简单 404 页（文案沿用 `public/404.html`，提供回引导页/登录入口），设置 `noindex`；不读取 token |

- `router.tsx` 中 `/s` 必须注册在通配 `*` 之前，且不包在 `RequireAuth` 内；`/s/:token` 既有路由保留。
- `infra/nginx/default.conf` 的 `$spa_route_valid` 白名单补充 `"/s" 1;` 与 `"/404" 1;`（`$uri` 不含 query，`/s?token=...` 命中 `/s`）；部署后需验证直接打开链接可加载 SPA 而非 nginx 404。
- 公开页不读取会话、不调 `RequireAuth`、不展示 AppShell/导航/星星助手；设置 `document.title = "人物画像分享 · 交易复盘"` 与 `meta robots=noindex, nofollow, noarchive`（同 `SharedReport` 清理方式）。

### 4.2 组件复用

从 [`PersonaPage.tsx`](../../frontend/apps/web/src/pages/persona/PersonaPage.tsx) 抽出两个模块到 `frontend/apps/web/src/pages/persona/PersonaSections.tsx`（连同 `PersonaTagChip`/`GroupIcon`/样本摘要等纯展示工具）：

```tsx
<PersonaOverviewSection
  snapshot={snapshot}
  comment={comment}
  readOnly={false}
  commentActions={<CommentActions />}
/>

<PersonaDataEvidenceSection
  snapshot={snapshot}
  readOnly={false}
  missingAction={<MissingAction />}
/>
```

- **登录页（owner）**：改为消费上述组件并传入现有操作插槽，视觉/交互/测试不变。
- **公开页（public）**：`readOnly` 下隐藏「生成短评/重试生成短评」「调整认知策略」等操作；总体概览仅在有 `comment.status === "ok"` 时显示短评块；不渲染「先补齐数据源」「与上期对比」「历史年度卡片」及任何 `/strategies`、`/assets` 等站内跳转按钮；`CardHelp`/`QuestionText` 静态说明可保留。
- 样式复用 `persona.css` 与公开页壳层样式（`shared-page` / `shared-container` 等），不新增业务口径计算；标签、样本、证据全部直接渲染后端字段。

### 4.3 登录后分享入口

- 在 `/persona` 页头操作区（「编辑提示词」旁）新增统一分享入口 `components/SharePopover.tsx`（报告分享与画像分享共用，按钮文案统一为「生成链接」；弹层只保留分享内容安全提示 + 链接/操作；复用 `Button`、`Popover`、`AlertDialog`、`useCopy`、Toast，不重复实现剪贴板状态机）。
- 报告页 `/reports` 复用同一 `SharePopover`（API-130/043/045），不再保留独立 `ShareCard` 实现；统一弹层文案为「分享内容安全，不包含账号信息；请妥善保管链接，避免转发给不可信的人。」，按钮统一为「生成链接」。
- 卡片绑定当前选中的 `period_start/period_end`：
  - 打开/切换区间时调用 API-169 回显活跃链接；
  - 当前区间无**精确匹配**快照（`snapshot.period_start/end` 与选择区间一致）时禁用开启并提示「所选区间还没有人物画像」；
  - 「生成链接」调用 API-168，展示后端返回的完整 `share.url`，复制走 `useCopy`，提供「打开」外链；
  - 已有链接时展示 `url` 与撤销按钮；撤销走 `AlertDialog` 二次确认 + API-170，成功后清空并提示可重新开启；
  - 切换区间时重置状态并重新查询，避免把上一个区间的链接展示到新区间。
- `packages/api-client/src/http.ts` 新增 `api.personaShares`（`create/getForPeriod/revoke/getAnonymous`）与 `packages/api-client/src/contract.ts` 类型别名；接口变更后必须 `make sdk` 同步生成类型。

### 4.4 公开页行为

- `SharedPersona` 挂载时调用 `api.personaShares.getAnonymous(token)`（API-171）：
  - 成功：头部展示区间与计算时间（`snapshot.computed_at`），下面依次仅渲染 `PersonaOverviewSection` 与 `PersonaDataEvidenceSection`，页尾一句只读说明；
  - 404 / 410 / `NOT_FOUND` / `SHARE_EXPIRED`：`<Navigate to="/404" replace />`（替换历史记录，不保留 token）；
  - 429 / 5xx / 网络错误：展示错误与「重试」按钮，停留公开页，不跳登录、不跳 404；
  - 加载中：使用现有 `LoadingState`。
- 公开页 200 响应不包含 `PersonaOut.missing` 的实时诊断码，只使用 `snapshot.missing`（快照自身缺失项）渲染「数据源与证据」。

## 5. 验收标准（可失败）

| 编号 | 验收标准 | 取证 |
|---|---|---|
| AC-1 | 有精确区间快照时开启分享返回 201 与 `/s?token=...&type=persona`；重复开启/刷新回显 200 同一 `share_id` 与 `url`；无快照 409 `PERSONA_NOT_READY` | API 测试 + 前端组件测试 |
| AC-2 | 未登录打开有效链接 200，页面仅出现「总体概览」「数据源与证据」两个模块，无登录跳转、无生成/重试/调整策略按钮、无导航/账号信息；`no-store`/`noindex` 生效 | 前端公开页测试 + 真实浏览器匿名验收 |
| AC-3 | 同区间重建画像后重新打开链接显示最新快照/短评；其他区间内容不受影响；链接只匹配精确区间，不回退到覆盖区间快照 | API 集成测试 |
| AC-4 | 未开启的 token 或已撤销链接：API 分别 404 / 410，前端统一跳转 `/404`（`replace`），不展示旧内容、不跳登录 | API 测试 + 前端路由测试 |
| AC-5 | 一区间一活跃链接；撤销后 204 且立即失效，可重新开启生成新 token，旧 token 仍 410；跨账号操作 404，admin 403 | API + 隔离矩阵测试 |
| AC-6 | 创建/撤销写审计且不含明文 token；访问限流返回 429 + `Retry-After`；重置账单数据清理 `persona_share`；迁移 up/down/up 与 RLS 豁免门禁通过 | 后端测试 + 门禁 |
| AC-7 | 契约与前端门禁通过：`make api-snapshot && make api-check && make sdk`、契约/端点/租户门禁、`make lint`、`make typecheck`、前端测试与构建；nginx 白名单可直开 `/s?token=...&type=persona` 与 `/404` | 门禁输出 + 部署后直链检查 |

## 6. 任务拆分

| 任务 | 内容 | 主要落点 | 完成标准 |
|---|---|---|---|
| T1 契约冻结 | 登记 API-168~171、`PERSONA_NOT_READY`、DTO、operation 元数据、端点计数与验收矩阵 | `API-Catalog.md`、`errors.py`、`schemas.py`、`openapi_meta.py`、`gate_endpoint_coverage.py`、契约测试 | `make api-snapshot && make api-check` 绿；契约测试通过 |
| T2 数据层 | 迁移 `0041_persona_share`、`PersonaShare` 模型、仓储、ID 前缀、RLS/TRUNCATE 豁免、重置清理 | `0041_persona_share.py`、`models.py`、`repositories/persona_share.py`、`ids.py`、`settings.py`、RLS 门禁清单 | 迁移 up/down/up、`migrate-check`、`gate-rls` 通过 |
| T3 后端接口 | 应用用例 + API-168~171 + 限流/no-store/日志脱敏 + 审计动作 + 提取画像输出映射 | `application/persona_share.py`、`routers/shares.py`、`audit_actions.py`、`middlewares.py`、`tests/api/test_api_168_171_persona_share.py` 等 | 单测/API/隔离/契约用例通过；匿名最新快照、撤销 410、无快照 409 覆盖 |
| T4 前端组件抽取 | 抽取 `PersonaOverviewSection` / `PersonaDataEvidenceSection` 双模式，登录页改造 | `pages/persona/PersonaSections.tsx`、`PersonaPage.tsx`、`PersonaPage.test.tsx` | 登录页行为与现有测试不回归；readOnly 隐藏全部操作入口 |
| T5 登录后分享入口 | `SharePopover` 与区间绑定、回显/创建/复制/撤销、API client 方法 | `components/SharePopover.tsx`、`PersonaPage.tsx`、`api-client` | 组件测试覆盖回显、重复开启、撤销确认、切换区间重置、无精确快照禁用 |
| T6 公开页与 404 | `/s` query 入口、`SharedPersona`、`NotFoundPage`、路由注册、nginx 白名单 | `pages/SharedPersona.tsx`、`pages/NotFound.tsx`、`router.tsx`、`infra/nginx/default.conf` | 公开页测试覆盖仅两模块/404/410 跳转/429 可重试；路由测试覆盖 `/s` 与既有 `/s/:token` 不冲突 |
| T7 验证与留存 | 跑分层门禁、补验收证据、同步 README/AGENTS 路由与接口说明 | 各测试与文档 | `lint/typecheck`、后端/前端测试、构建与真实匿名验收通过，SKIP 如实记录 |

## 7. 风险与注意事项

1. **RLS 读路径**：`persona_snapshot` 有 RLS，匿名读取必须先通过能力表 token 命中归属 `user_id`，再以该 `user_id` 开租户会话读快照；禁止直接无租户查询快照，也不接受客户端传入 `user_id`。
2. **明文 token**：`token_plain` 为刷新回显所必需，与 `report_share` 同等级保护；日志与审计不得输出明文 token 或含 token 的 URL。
3. **最新 vs 快照**：与报告分享的“冻结快照”不同，画像分享是“区间最新结果”；若产品后续要求冻结分享时点，需要改为在分享表存快照引用/正文，属于口径变更。
4. **旧 165~167**：历史设计已声明不建设短评提示词 API-165~167，本次直接从 168 起编号，避免与旧文档混淆。
5. **nginx 白名单**：`/s` 与 `/404` 未加入 `$spa_route_valid` 时，生产直开会被 nginx 返回静态 404，需与前端路由同版本上线。

## 8. 实施记录（2026-12-28）

T1~T7 已落地：

- **契约/数据层**：API-168~171 登记（API-Catalog §1/§3/§6、OpenAPI 快照、SDK 类型与断言）；`PERSONA_NOT_READY`(409) 与 `persona.share.create/revoke` 审计动作；迁移 `0041_persona_share`（`review.persona_share`、部分唯一索引、无 RLS 登记、重置清单）；`make api-check` 146/165、RLS/租户/端点门禁通过；迁移 `0041 → 0040 → 0041` 与 `make migrate-check` 通过。
- **后端**：`stock_review/application/persona_share.py`、`repositories/persona_share.py`、`stock_api/routers/shares.py`（API-168~171）、`stock_api/persona_out.py`（画像映射抽取供 158/171 共用）、`middlewares.py` 脱敏 `/persona-shares/<token>`；匿名流程按设计两段会话（能力表取归属 → 租户会话复核 + 读最新快照）。
- **前端**：`pages/persona/PersonaSections.tsx`（双模式概览/证据，`/persona` 与公开页共用）、`components/SharePopover.tsx`（报告与画像共用：回显/生成/复制/撤销/无精确快照禁用，按钮统一「生成链接」，弹层仅提示分享内容安全）、`pages/SharedPersona.tsx`（`/s?token&type=persona` 仅两模块 + 404/410 跳转 + 429/5xx 重试）、`pages/NotFound.tsx`（`/404`）、路由与 nginx 白名单；API client `api.personaShares` 与契约类型断言。
- **验证结果**：新增 API 测试与画像隔离用例 `19 passed`；人物画像既有 API 回归 `12 passed`；RLS/重置/脱敏/契约单测 `62 passed`；前端全量 `69 files / 553 tests passed`；`pnpm --filter web build` 通过；`make typecheck`（mypy strict + import-linter + tsc）通过；改动文件 `ruff check` 与 `ruff format --check` 通过。
- **门禁说明**：`make lint` 末尾 `ruff format --check` 仍因仓内既有 21 个未改动文件（历史迁移/测试等）报红，按仓库约定未对无关文件做全仓格式化；本次改动文件均已格式化。
- **未覆盖/后续**：真实生产 nginx 直链与匿名浏览器验收需部署后执行；本轮未改分享有效期（保持永久到撤销）。

## 9. 2026-12-28 分享页增强与保存图片（API-172）

- **分享页页脚**：`SharedReport` / `SharedPersona` 共用 `components/SharedFooter.tsx`，底部展示当前应用地址（`window.location.origin`，可点击新窗口打开）与宣传语「记录每一笔交易，沉淀可复用的投资认知。」；两页布局改为纵向 flex，`shared-main` 撑满使页脚贴底。
- **后端截图 API-172**：`POST /shares/screenshot`（登录 + write scope、admin 403），body `{url}`；`canonical_share_screenshot_url` 强制与 `PUBLIC_WEB_BASE_URL` 同源且仅允许 `/s/<token>` 与 `/s?token=...&type=persona`，拒绝其他路径/跨源/userinfo/多余参数（422 `VALIDATION_ERROR`，防 SSRF）。`ShareScreenshotService` 懒启动进程内 Chromium、并发信号量（`SHARE_SCREENSHOT_MAX_CONCURRENCY`，默认 1）、排队等待超时（`SHARE_SCREENSHOT_WAIT_TIMEOUT_SECONDS`，默认 10s，超时 429 `RATE_LIMITED`）、单次截图超时 `SHARE_SCREENSHOT_TIMEOUT_SECONDS`（默认 20s），返回整页 PNG（`device_scale_factor=2`，输出 2400px 宽），失败统一 502 `SCREENSHOT_FAILED`；截图前注入样式隐藏 `[data-screenshot-hide]`。路由按用户窗口限流（`SHARE_SCREENSHOT_USER_RATE_LIMIT`，默认 10/60s，超限 429 + `Retry-After`），并在排队前后/截图前检查客户端取消，取消时释放信号量并关闭上下文（499）。
- **前端图片分享**：公开分享页顶栏不再放置下载按钮；登录侧 `SharePopover` 的「图片分享」按钮（下载图标，替换原「打开」链接）触发 `api.shares.screenshot`，按 `html title_时间戳.png` 下载（工具在 `lib/shareImage.ts`），401 跳登录后回跳。请求按设备携带 `device`：`detectShareScreenshotDevice()` 对移动 UA / 粗指针设备返回 `mobile`（后端用 440 设备宽度、2x 输出 880px 宽），否则 `desktop`（1200 宽、2x 输出 2400px 宽）。
- **部署依赖**：`backend/services/api/pyproject.toml` 增加 `playwright>=1.49`，`infra/docker/Dockerfile.api` runtime 执行 `playwright install --with-deps chromium`（`PLAYWRIGHT_BROWSERS_PATH=/ms-playwright`）；本地实跑执行 `uv run playwright install chromium`。容器化/真实浏览器截图验收需在部署环境执行。
