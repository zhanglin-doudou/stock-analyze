# 开发设计：LLM 驱动的可定制报告（月报/年报）

- 日期：2026-12-13
- 状态：设计 v1.0（依据已批准 spec/tasks r2，评审见 `docs/prd/llm-skill-md-reports/review.md`）
- **交付状态（2026-12-16）**：已交付。API-039~041 / 125~128 / **129（SSE）** 上线；`/reports` 为真实页（月/年报 Tab、期间选择、SSE 生成状态、详情 trace、模板编辑器）；默认模板首屏四段 + 附录、收益桥接与工具收口见 §13。**2026-12-16 覆盖闸门调整**：本期没有任何账单数据时不再失败，按「本期内没有任何操作」生成、正文顶部加 Markdown 引用提示，compose 提示词升 `report.compose.v4`。
- 需求来源：[spec.md](../prd/llm-skill-md-reports/spec.md)、[tasks.md](../prd/llm-skill-md-reports/tasks.md)
- 取代：[2026-10-28-monthly-report.md](./2026-10-28-monthly-report.md)（确定性模板，已 superseded）

---

## 1. 需求来源与验收标准

| 项 | 内容 |
|---|---|
| 目标 | 月报/年报各一份可编辑 `skill.md`，LLM 按指令 + 只读工具取数自由生成 Markdown；每用户每 period 多份、界面只展示最新 2 份；`load_report` 工具（报告生成 + 聊天均可用）；自动月报/年报（默认关，最后交易日 16:30 后、先 rebuild 再生成） |
| 验收 | 以 spec AC-1~AC-19 为准：13 条 API/行为 rule、2 条 rubric（AC-14 前端、AC-16 模板质量）、AC-15 门禁、AC-17/18/19 执行过程与隔离 |
| 硬约束 | 禁用 float（数字来自工具定点串）；仓储显式 `user_id`；只能 `ApiError(ErrorCode.X)`；分层 L1–L5；新表 RLS + 迁移可 downgrade |
| 明确不做 | 原生 PDF/导出、报告分享/匿名、删除/保留策略、跨用户模板市场、正文逐字复现 |

验收责任：AC-14/AC-16 由人签署（rubric）；其余 rule 由自动化测试取证。

---

## 2. 当前实现事实与文档冲突

> 本节为设计的前置事实校正。凡与 tasks 表述不一致处，以实现事实为准，tasks 相应表述按此处修正。

| 事实 | 证据 | 与文档的冲突 / 处理 |
|---|---|---|
| `JobType.REPORT_GENERATE = "report_generate"` **已存在** | `backend/packages/contracts/src/stock_contracts/enums.py:36` | tasks Task9“注册 JobType”应改为“复用已存在枚举” |
| `ErrorCode.REPORT_NOT_READY`（409）**已存在** | `stock_contracts/errors.py:65,260` | tasks Task1“新增 REPORT_NOT_READY”应改为“复用”；仅 `REPORT_TEMPLATE_CONFLICT` 需新增 |
| chat 是**单会话**模型，无会话列表 | `models.py:421` `UniqueConstraint("user_id")`；`chat.py:441 GET /chat/conversation`；前端 `ChatHistory.tsx:35` 用单会话+messages | tasks 原“GET /chat/conversations 过滤”不可执行，已按 review P0-3 改为单数接口 |
| 会话“清空”会硬删该用户**全部**会话 | `repositories/chat.py:518` `where user_id==user_id` + FK cascade；入口 `chat.py:657 DELETE /chat/conversation` | 必须按 `kind='chat'` 限定，否则报告被删（review P0-2） |
| `ChatRepository` 创建/读取只按 `user_id` | `chat.py:96`/`116` | 需增加 `kind` 维度，否则报告会话串到聊天（review P0-1） |
| `ToolExecutor` 默认单轮上限 6 | `chat/tools/executor.py:33` | 报告用独立 executor（8），不复用聊天实例 |
| `rebuild_period_job` 是 **job handler**（入参 `job`） | `worker/handlers.py:135`；`review/application/rebuild_period.py:43` | 不可直接“先调”；需抽取 `build_period(...)` 供两者共用 |
| `chat_turn_event` 有 180 天 TTL | `models.py:516` 注释 + `delete_events_before` | 报告 trace 需按 kind 排除 TTL，否则 AC-17 老报告失效 |
| delivery **已可**依赖 `stock_platform`（含 `ChatRepository`） | `delivery/chat/runtime.py:35`、`context.py:14`；import-linter 无 delivery→platform 禁令 | 设计沿用；delivery **不得**依赖 review/ledger/api/worker |
| `review` schema 已存在，模型集中在 `stock_review/models.py`（`SCHEMA="review"`） | `review/src/stock_review/models.py:40` | `review.report*` 模型放此处 |
| 无 cron/调度器，worker 仅 `_loop` + `_reaper` | `worker/runner.py:80-97` | 需新增独立 `_scheduler` 协程 |
| 迁移头 `0028_retire_import_legacy`，`SCHEMA_VERSION="0028..."` | 版本目录 + `stock_api/version.py:4` | 新迁移 = `0029_report`，同步 bump `SCHEMA_VERSION` |
| `/reports` 前端为占位 | `frontend/apps/web/src/router.tsx:96` | 已替换为真实页（2026-12-13；SSE/期间选择/详情 trace 后续补齐） |

---

## 3. 业务口径、公式、状态与边界

### 3.1 不改写数字（零口径）

报告正文中的所有数值必须来自工具返回的**定点字符串**（`Money/Price/Qty` 序列化结果）。LLM 只做叙述与对比，**不得**自行计算/换算/近似。前端只渲染 `content`，不做 `Number()/parseFloat`。

> 判定：正文出现工具结果中不存在的数值 → `unknown_number:<token>`，compose 重试 1 次，仍失败则报告 `failed`（§11.3）；CI 不再做语义比对（LLM 非确定），trace 保留工具输入输出供人工复核。

### 3.2 period 与 data_as_of

| 概念 | 规则 |
|---|---|
| period | monthly=`YYYY-MM`，annual=`YYYY`（同一 `text` 列，应用层校验） |
| 期末最后交易日 `T` | 交易日历（`hs300_tr` 日线日期集合）中 ≤ 期末的最大交易日 |
| `data_as_of` | `min(期末最后交易日, 最近已收盘且盘后就绪交易日, 工具结果最新日)`；**期中生成不得指向未来日**（如 12 月月报在 12-13 生成 → 截止 12-11） |
| 生成时点合法区间 | 手动：任意 period；自动：`[T 16:30, T + 宽限 3 天]`，窗口可跨月 |

### 3.3 状态机

```
pending ──claim──▶ running ──成功──▶ succeeded
   │                  │
   │                  ├─LLM/校验失败─▶ failed（写 error）
   │                  └─取消────────▶ failed（error=CANCELLED）
   └─入队后未执行且超时清理──────────▶ failed（reaper）
```

- 报告状态**唯一来源**：`review.report.status`。
- `chat_turn.status` 仅映射 `running/failed/ok`，不承载报告自定义枚举。
- `succeeded` 的充要条件：assistant `chat_message` 已写入且非空；否则不得置 succeeded（避免半截）。

### 3.4 自动触发判定（无 wall-clock 直判）

```
for type in {monthly, annual}:
    P = 上一个已结束 period（相对 now）
    T = last_trading_day(P)
    if now < T@16:30 or now > T+grace: continue
    if not bars_synced(P): continue            # 日历含 T
    for user in enabled_users(type):
        try insert review.report(trigger='auto', status='pending', ...)
             on conflict (user_id,type,period) where trigger='auto' and status<>'failed' do nothing
        if inserted: queue.enqueue(report_generate, scope=f"{user}:report:{type}:{period}:auto")
    if now > T+grace and not handled: record missed
```

纯函数 `last_trading_day_of_month/year(calendar, y, m)` 置于 `stock_core`（零 I/O、无时间）。

### 3.5 正文与口径说明的命名规范（2026-12-15）

报告正文面向用户，不得把取数实现细节暴露给用户。默认模板与撰写提示词共同约束：

| 禁止进入正文/口径说明 | 应改为 |
|---|---|
| 工具名、字段路径、snake_case / 点号标识、反引号包裹的取值字段 | 用户能理解的中文业务名 |
| `修复 399 天（portfolio_snapshot.history.max_drawdown.mdd_pct）` | `全历史最大回撤修复 399 天` 或 `最大回撤修复 399 天` |
| `时间加权收益率 TWR（...）：7.69%（nav_summary.summary.twr_pct）` | `时间加权收益率 7.69%`（区间口径在括号中说明） |
| 口径说明逐项罗列 `data_as_of` / `definition_version` / `legacy_period` / `metrics_period` | 中文归纳数据来源与口径 |

- **允许的中文括号备注**：「最大回撤（滚动窗口 60 交易日）」「全历史最大回撤（历史口径）」「本期最大回撤（区间口径）」。
- **口径说明写法**：用中文归纳，例如「资产与持仓来自期间资产汇总，收益与回撤来自净值区间统计，回合与流水来自交易统计」；同时说明区间 / 滚动 / 全历史口径差异、交易日与休市日处理、数据截止日期，以及降级或缺失项（missing/truncated 也用中文业务语言说明）。
- **落点**：`config/report_templates/{monthly,annual}.md` 用 `<!-- report-skill:call-instructions:* -->`（取数指令区，允许工具名/参数）与 `<!-- report-skill:writing-rules:* -->`（写作规范区，禁止内部标识）分区；写作区不出现工具名、字段路径、下划线/点号标识与反引号。`reports/prompts.py` 的 `COMPOSE_SYSTEM` 增加第 6 条硬约束，`prompt_version` 升为 `report.compose.v2`（同日后续再升 `report.compose.v3`，首屏四段与附录见 §13.3）。
- **测试**：`backend/tests/unit/platform/test_report_templates.py` 按分区扫描（仅对写作区断言禁用标识、中文来源与正确示例）；`backend/tests/unit/delivery/reports/test_generator.py` 断言 `COMPOSE_SYSTEM` 含硬约束。

---

## 4. 架构边界与数据流

### 4.1 分层

```
stock_api        routers/reports.py, report_templates.py  ── 装配：ReportStore 实现、LLM、ChatRepository、时钟
stock_worker     handlers(report_generate) + runner(_scheduler) ── 装配同上
stock_delivery   reports/generator.py（plan-execute 图，checkpointer=None）
                 reports/ports.py?（复用 contracts 端口）  ── 只依赖 contracts + platform
stock_review     models.py(Report/ReportTemplate/ScheduleEvent) + repositories/report.py + application/report_build.py
                 application/chat/provider.py（load_report handler）
stock_platform   ChatRepository（写 chat 表 trace）、JobQueue、Settings
stock_contracts  Report DTO、ReportStore 端口、load_report 工具契约、错误码
stock_core       last_trading_day_of_month/year
```

- delivery **禁止** import `stock_review`/`stock_ledger`/`stock_api`/`stock_worker`；ReportStore 实现由 api/worker 注入。
- review **禁止** import delivery/api/worker；只实现端口与仓储。

### 4.2 手动生成数据流

```
POST /reports {type,period}  (Idempotency-Key)
  → 校验 type/period；写 review.report(status=pending)（幂等键冲突则回同一 report_id）
  → JobQueue.enqueue(kind=rebuild_period, scope={user}:period:{period},
                     params={follow_up:"report_generate", report_id, report_type, ...})
  → 202 {report_id, job_id, Location:/jobs/{job_id}}

worker rebuild_period（前置数据构建）:
  → build_period(user_id, period)            # 与 API-083 同一编排
  → 同事务 enqueue report_generate（scope={user}:report:{type}:{period}:{trigger}）
  → finish 本 job，result_ref=/api/v1/jobs/{report_job_id}

worker report_generate（只读工具取数 + LLM 生成，不再调用 build_period）:
  claim → status=running, started_at
  → resolve LLM provider（用户 llm_prefs）
  → get_or_create_conversation(user_id, kind='report')
  → create_turn(conversation, question="生成 YYYY-MM 月报")
  → bind_turn(turn_id)
  → ReportGenerator.generate:
        plan → execute(load_report/指标/资产/回合...) → [replan] → compose → validate
        → append_message(role=assistant, content=markdown)
  → status=succeeded, data_as_of, skill_hash, skill_content, finished_at
  → job.result_ref=report_id
```

> 2026-12-30 更新：手动/自动报告均改为前置链式 `rebuild_period`，`report_generate` 不再内嵌 `build_period`；见 [资产行情补拉与 Worker 车道设计 §2.3](2026-12-30-assets-quote-prefetch-and-worker-lanes.md)。

### 4.3 plan-execute 图（delivery，无 checkpoint）

```
StateGraph(ReportState)
  plan     : LLM 读 skill.md 渲染提示 → {steps:[{tool,params,rationale}], done?}
  execute  : 逐个 ToolExecutor.execute（独立实例 max_calls=8）；写 trace（record_tool_call/event）
  replan   : 取数不足（not_found/LLM 自报）且未超一轮 → 回 plan
  compose  : LLM 基于 skill.md + 工具结果产出 Markdown
  validate : chat 同源校验器（禁投资建议/脚本）；失败重试 1 次→失败返回 failed
  persist  : ChatRepository.append_message + ReportStore.mark_succeeded
  compile(checkpointer=None)   # 不接 chat_checkpointer，无暂停/恢复
```

有界：工具步数 ≤8、总超时 ≤120s（settings）；任一超限 → failed，不写正文。

### 4.4 load_report 数据流

```
LLM/规则 → ToolExecutor.invoke(load_report)
  handler(user_id, type, period|latest|last_month|prev_year)
  → 解析 period（注入 Clock）
  → ReportRepository.get_latest_succeeded(user_id, type, period)
  → 读该 turn 的 assistant chat_message.content
  → 超 max_content_chars(8000) → 返回摘要（关键指标 + 段落标题）
  → {found:true, period, generated_at, skill_hash, content} | {found:false, reason:"not_found"}
```

聊天可见：`BUILTIN_SPECS` + `TOOL_CONTRACTS['load_report']` + `INTENT_ROUTES[Intent.REPORT]` 三处同时登记，保证 `TOOL_PLATFORM_ENABLED` true/false 与 LLM 不可用兜底都能选中。

---

## 5. API / DB / 前端契约差异

### 5.1 端点

| ID | 方法/路径 | 状态 | 变化 |
|---|---|---|---|
| API-039 | `POST /reports` | 修订 | 入参 `{type,period}`；202 + `{report_id,job_id}`；`Idempotency-Key` 重放同 `report_id` |
| API-040 | `GET /reports` | 修订 | `type` 必填；`period?`；默认每 period 最新 2 份 + 最近 N period；`include_all=true` 需带 `period` |
| API-041 | `GET /reports/{id}` | 修订 | 元数据 + `content` + `turn_id` + `data_as_of` |
| ~~API-042~~ | `GET /reports/{id}/download` | **移除** | Catalog §1/§4 详情/§6/§13 同步删除；sdk 同步 |
| API-125 | `GET /report-templates/{type}` | 新增 | 返回 `{content, skill_hash, is_default}` |
| API-126 | `PUT /report-templates/{type}` | 新增 | `If-Match: skill_hash`；冲突 412 `REPORT_TEMPLATE_CONFLICT`；超长 422 |
| API-127 | `POST /report-templates/{type}/revert` | 新增 | 恢复默认 |
| API-128 | `GET /reports/auto/status` | 新增 | 上次 tick / 下次预计 / 最近 missed（用户维度） |
| API-129 | `GET /reports/{report_id}/events` | 新增（2026-12-15） | 报告生成进度 SSE；`meta/step/progress/done/error`，`Last-Event-ID` 续传 |

错误码：跨租户复用 `NOT_FOUND`（404）；未完成 `REPORT_NOT_READY`（409，已存在）；模板冲突 `REPORT_TEMPLATE_CONFLICT`（412，新增）；admin 读业务 `ADMIN_CANNOT_READ_TRADES`（403，已存在）。

### 5.2 DB（迁移 `0029_report` + `0030_report_auto_prefs`，SCHEMA_VERSION `0028`→`0030_report_auto_prefs`）

```sql
-- platform.chat_conversation
ALTER TABLE platform.chat_conversation ADD COLUMN kind text NOT NULL DEFAULT 'chat';
ALTER TABLE platform.chat_conversation DROP CONSTRAINT uq_chat_conversation_user;
ALTER TABLE platform.chat_conversation ADD CONSTRAINT uq_chat_conversation_user_kind UNIQUE (user_id, kind);
ALTER TABLE platform.chat_conversation ADD CONSTRAINT ck_chat_conversation_kind CHECK (kind IN ('chat','report'));

-- review.report（薄元数据）
CREATE TABLE review.report (
  report_id      text PRIMARY KEY,
  user_id        uuid NOT NULL REFERENCES platform."user"(id) ON DELETE CASCADE,
  conversation_id text NOT NULL REFERENCES platform.chat_conversation(id) ON DELETE RESTRICT,
  turn_id        text REFERENCES platform.chat_turn(id) ON DELETE RESTRICT,
  type           text NOT NULL CHECK (type IN ('monthly','annual')),
  period         text NOT NULL,
  trigger        text NOT NULL CHECK (trigger IN ('manual','auto')),
  status         text NOT NULL CHECK (status IN ('pending','running','succeeded','failed')),
  skill_hash     text,
  skill_content  text,
  data_as_of     date,
  error          text,
  created_at     timestamptz NOT NULL DEFAULT now(),
  started_at     timestamptz,
  finished_at    timestamptz
);
CREATE INDEX ix_report_user_type_period_at ON review.report(user_id, type, period, created_at DESC);
CREATE UNIQUE INDEX uq_report_turn ON review.report(user_id, turn_id) WHERE turn_id IS NOT NULL;
CREATE UNIQUE INDEX uq_report_auto ON review.report(user_id, type, period)
  WHERE trigger='auto' AND status <> 'failed';

-- review.report_template
CREATE TABLE review.report_template (
  user_id    uuid NOT NULL REFERENCES platform."user"(id) ON DELETE CASCADE,
  type       text NOT NULL CHECK (type IN ('monthly','annual')),
  skill_hash text NOT NULL,
  content    text NOT NULL,
  is_default boolean NOT NULL DEFAULT false,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, type)
);

-- review.report_schedule_event（FR-4.6 missed 可见性）
CREATE TABLE review.report_schedule_event (
  id         bigserial PRIMARY KEY,
  user_id    uuid NOT NULL REFERENCES platform."user"(id) ON DELETE CASCADE,
  type       text NOT NULL, period text NOT NULL,
  event      text NOT NULL CHECK (event IN ('enqueued','missed')),
  reason     text,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- 0030_report_auto_prefs：自动报告开关（偏好组 report_auto，缺键=关闭）
ALTER TABLE platform.user_setting
  ADD COLUMN report_auto_prefs jsonb NOT NULL DEFAULT '{}'::jsonb;
```

`review.report`、`review.report_template`、`review.report_schedule_event` 均启用 `tenant_isolation` RLS，加入 `scripts/ci/gate_rls_coverage.py` 清单。FK 用 `ON DELETE RESTRICT` 防止会话误删级联（fail-closed）。

### 5.3 前端

| 视图 | 契约 |
|---|---|
| `/reports` | 月报/年报 Tab；按 period 倒序卡片，每 period 最新 2 份；默认最近 N period；卡片含 period/生成时间/trigger 徽章/状态/预览 |
| 报告详情 | 渲染 `content`（净化 HTML/脚本）；`turn_id` 调 `GET /chat/turns/{id}/trace`，**只复用 `TimelineList`** + trace hook，不整页复用 `ChatHistory` |
| 模板编辑器 | 月报/年报切换、文本编辑、默认对照、恢复默认；保存带 `If-Match`，412 提示冲突 |
| 设置 | 「自动月报/自动年报」开关（默认关），说明 16:30 触发 |
| 数值 | 一律渲染后端字符串；禁止 `Number()/parseFloat` |

状态获取：生成中优先订阅 `GET /reports/{report_id}/events`（API-129，见 §5.4），SSE 不可用时轮询 `GET /reports/{id}`（或 `GET /jobs/{job_id}`）兜底，终态停止。

### 5.4 报告生成进度 SSE（API-129，2026-12-15）

生成进度通过 `GET /reports/{report_id}/events` 实时推送，与 jobs SSE 同源（都读
`platform.job_event`），worker 用独立短事务 `JobQueue.emit_committed` 写入，因此主事务
未提交时前端也能看到进度。既有轮询（`GET /reports/{id}`、`GET /jobs/{job_id}`）不变。

| 事件 | id | payload 关键字段 |
|---|---|---|
| `meta` | 0 | `report_id` / `type` / `period` / `status` / `turn_id` / `job_id` / `timeline_version=1` |
| `step` | job_event.seq | `report_id` / `period` / `seq` / `kind` / `phase` / `payload` / `message` / `latest_message` / `status` / `at` |
| `progress` | job_event.seq | `report_id` / `period` / `seq` / `progress` / `stage` / `message` / `latest_message` / `status` / `at` |
| `done` | job_event.seq | `report_id` / `period` / `status` / `turn_id` / `data_as_of` / `message` / `latest_message` |
| `error` | job_event.seq | `report_id` / `period` / `status` / `code` / `user_message` / `what_to_do` / `retryable` / `detail` / `latest_message` |

`step.kind` 覆盖：`report.started`、`report.plan.created`、`report.plan.tool_skipped`、
`tool.call.started/succeeded/failed`、`model.thinking.started/completed`、
`report.compose.started`、`report.validation.failed`、`report.completed`、`report.failed`。
连接方式：浏览器 `fetch` 流（`Authorization: Bearer`，EventSource 不能带自定义头）；
断线用 `Last-Event-ID`（**HTTP 头优先**，兼容同名 query；非法/负值在建立流之前 400
`INVALID_CURSOR`，不挂起），只补发更大 `seq`，心跳 `:keep-alive` 15s。`GET /jobs/{job_id}/events`
（API-063）采用同一解析规则，两个 SSE 端点行为一致。

### 5.5 `report.plan.tool_skipped` 修复（2026-12-15）

两个根因叠加导致“查不到上期报告”：

1. **工具名未解析**：默认模板写 `load_report`（短名），目录里的 id 是
   `builtin.load_report`；执行前 `catalog.get(tool_id)` 精确匹配失败 → 直接跳过并报
   `not_in_catalog`。修复：`ToolCatalog.resolve` 先精确 id、再按 `spec.name`/id 末段兜底，
   真正不存在的工具才 skip；调用统一用目录 `spec.id`。
2. **相对期间按“今天”解析**：`load_report` 的 `last_month` 由 handler 按 `Clock.today()`
   解析；生成 2026-11 月报时解析结果正是 2026-11（待生成本身），自然 `found=false`。
   修复：生成器在执行前把 `load_report` 的相对期间（`latest/last_month/prev_year`）
   锚定到 `ReportRequest.period` 的上一期（月报跨年、年报 Y-1）；聊天侧解析语义不变。
   无上期报告时工具仍正常返回 `found=false`，**不**产生 `tool_skipped`。

---

## 6. 权限、隔离、幂等、并发与审计

### 6.1 隔离

- RLS：chat 5 表已有；新增 3 张 review 表启用 `tenant_isolation`。
- 应用层：所有仓储方法显式 `user_id`；跨租户 → 404 `NOT_FOUND`；admin 读业务 → 403 `ADMIN_CANNOT_READ_TRADES`。
- 会话隔离：报告会话 `kind='report'`；聊天侧 `get_or_create_conversation/get_conversation/delete_conversation/reset_conversation/increment_turn_count` 全部 `kind='chat'` 过滤。`DELETE /chat/conversation` 不得触及报告。

### 6.2 幂等与并发

| 场景 | 机制 |
|---|---|
| 手动生成重放 | `Idempotency-Key`（既有 `idempotency_key` 表）→ 同 `report_id` |
| 自动生成重复 | 部分唯一索引 `uq_report_auto` + `insert on conflict do nothing` 先占位 |
| 同 scope 并发 | `JobQueue.enqueue(scope_key={user}:report:{type}:{period}:{trigger})` 单飞（`jobs.py:66`） |
| 调度多副本 | 部分唯一索引做硬去重；`_scheduler` 每副本可跑，重复 insert 被吞 |
| 生成超限 | 步数 8 / 超时 120s → failed |

### 6.3 审计与可追溯

- `chat_llm_call`：每次 LLM 调用留痕（provider/model/输入 messages/输出 content/实际 tokens/耗时/错误码）；trace 读取时按 request/response 估算输入输出 token，`retry_count` 由 `chat_turn_event` 的 `model.thinking.started.retry` 聚合，`error_message` 取 `response.error`。
- `chat_tool_call`：每次工具调用留痕（tool/入参/结果/状态/错误码/耗时）；trace 读取时取 `result.error_message` 作为错误信息、按 result JSON 估算结果 token；工具层无重试来源，`retry_count` 固定 0。
- token 估算为整数近似口径（CJK 1 token/字、其余 3.5 字/token + 10% 安全系数 + 8 固定开销），**读取时计算、不落库**，仅用于可观测性，不参与计费或校验。
- trace 通过 `GET /chat/turns/{turn_id}/trace`（API-113）返回，报告详情只暴露 `turn_id` 供前端拉取明细。
- `chat_turn_event`：plan/execute/compose/validate 阶段事件。
- `review.report`：`skill_hash` + `skill_content`（生成瞬间指令全文）+ `data_as_of`。
- `audit_log`：创建/清空模板、生成触发（不含敏感明文）。
- TTL：report turn 的 `chat_turn_event` **不参与** 180 天清理（按 `kind` 排除），随报告长期保留。

---

## 7. 测试用例设计

| 层 | 用例（对应 AC） |
|---|---|
| 契约 | `make api-check`/`api-snapshot`/`sdk`：API-125~128 存在、API-042 不存在；错误码在 §3（AC-15） |
| 单测·模板 | 默认回退/`is_default`/`skill_hash`（AC-1）；模板分区（取数指令区 vs 写作规范区）、写作区禁用工具名/字段路径/反引号、示例无内部标识、口径说明中文来源（AC-16）；PUT 乐观锁冲突 412、revert（AC-2/3）；超长 422 |
| 单测·纯函数 | `last_trading_day_of_month/year`：月末非交易日、闰年 2 月、空日历→None（AC-10/11 基础） |
| 单测·工具 | `load_report`：取本人最新/越权取不到/relative 解析/无报告 not_found/超字符预算摘要（AC-7、TR-6.4/6.5） |
| 集成·生成 | FakeProvider e2e：succeeded、`content` 非空、`skill_hash`/`turn_id`/`data_as_of` 落库、rebuild 被调（AC-4） |
| 集成·对比 | 默认模板驱动 `load_report` 且正文含对比片段（AC-9） |
| 集成·降级 | LLM 失败→failed 无半截；违规正文被拦截（AC-12/13） |
| API·列表 | 每 period 最新 2 份；`include_all` 全量；`limit` 生效（AC-5） |
| 隔离 | 跨租户 404、admin 403、RLS 0 行（AC-6） |
| 隔离·会话 | 报告 turn 不入 `GET /chat/conversation`（AC-18）；清空对话后报告仍可读（AC-19） |
| 调度 | 最后交易日 16:30 后入队且不重复；未开启/非窗口不触发（AC-10） |
| 调度·跨月 | bars 未同步跨入次月仍评估上期；超窗记 missed 不补跑（AC-11） |
| 前端 | `/reports` 非占位、卡片≤2、Markdown 净化、`TimelineList` 渲染执行过程、模板编辑冲突提示、自动开关（AC-14/17） |
| 门禁 | `lint/typecheck/test-p2/api-check/sdk/golden-structure` 全绿（AC-15） |

CI 一律 `FakeProvider`，不调真实 GLM；真实模型仅手工 smoke。

---

## 8. 金标 / 手算向量

| 对象 | 期望值来源 | 独立复算 |
|---|---|---|
| 报告内数字 | **工具返回的定点值**（唯一来源，LLM 不算） | 与 `test-metrics` 指标金标、资产/净值对账一致；抽查 trace 中工具输出 == 正文数字串 |
| `last_trading_day_of_month/year` | 业务定义（日历集合 ≤ 期末最大值） | 用独立朴素实现 `max(d for d in cal if d<=end)` 对拍 fixture；含 2026-11（月末 11-30 周日→11-28）、闰年 2026-02 |
| `data_as_of` | `min(T, 最新可用交易日)` | 构造“期中生成”fixture（now=11-15）断言 ≤ 11-14，不得为 11-28 |
| 列表“最新 2 份” | `ORDER BY created_at DESC LIMIT 2 per period` | 造 5 份不同时间戳，断言返回 top2 且顺序正确 |

金标不得由生产输出回填；rubric（AC-14/16）由人按 anchors 打分。

---

## 9. 灰度、迁移、兼容、回滚与旧版本退出

### 9.1 迁移

- 迁移两条：`0029_report`（加 `kind` + 改唯一约束 + 3 张表 + RLS，完整 `downgrade`）；`0030_report_auto_prefs`（`platform.user_setting.report_auto_prefs jsonb`，`downgrade` 删列）。
- `SCHEMA_VERSION` 0028→`0030_report_auto_prefs`；`docs/DATABASE.md` 表清单同步。

### 9.2 兼容

- `chat_conversation.kind` 有默认 `'chat'`，存量行为不变；聊天查询加 `kind='chat'` 对存量等价。
- `load_report` 双路径：`TOOL_PLATFORM_ENABLED` true（工具平台）/false（legacy `ToolName`）同步登记，避免开关导致功能缺失。
- API-042 从未实现，无外部消费者，直接移除不构成破坏（按 review 判定“公共契约可保持且测试充分→直接演进”）。

### 9.3 回滚

1. 停止 `_scheduler`（配置开关关闭）。
2. `alembic downgrade` 依次回滚 `0030_report_auto_prefs`（删 `report_auto_prefs` 列）→ `0029_report`：drop 3 表 → 恢复 `uq_chat_conversation_user`(user_id) → drop `kind`（前提：无 report 会话，迁移脚本内校验并 fail-fast）。
3. 前端 `/reports` 回退占位、`/report-templates` 隐藏。
4. 旧 `2026-10-28` 设计文档保持 superseded，不复活。

### 9.4 旧路径退出

| 旧路径 | 退出动作 |
|---|---|
| `2026-10-28` 确定性月报设计 | 文档顶部标 superseded（保留历史，不实现） |
| `review.report` 旧字段（content/tool_trace 等） | 不采用；以本设计薄表为准 |
| API-042 下载 | 从 Catalog/sdk/前端彻底删除 |

---

## 10. 文档同步清单、HITL 决策、明确 SKIP

### 10.1 文档同步

- [x] `docs/architecture/v2/API-Catalog.md` §1/§3/§4 详情/§6/§13（API-039~042 修订/移除，API-125~128 新增）
- [x] `contracts/openapi.json`（`make api-snapshot`）+ 前端 TS（`make sdk`）
- [x] `docs/DATABASE.md`（3 表 + chat.kind + 迁移 0029/0030）
- [x] `docs/DEV-PLAN-v2.md` §0.6 进度、Period2-09/13 状态
- [x] 根 `AGENTS.md` 阶段快照 + `backend/packages/delivery/AGENTS.md`（新增 `reports/` 模块边界）
- [x] `frontend/AGENTS.md` / `apps/web/AGENTS.md`（/reports 非占位、只复用 TimelineList）
- [x] 旧 `2026-10-28-monthly-report.md` 顶部 superseded

### 10.2 HITL 决策（人工签署）

| 决策 | 状态 |
|---|---|
| 复用 chat 表 + `kind` 隔离（含改唯一约束、清空排除 report） | 2026-12-13 已签署 |
| `data_as_of` = 该期已同步最新交易日 | 已签署 |
| 自动触发跨月宽限 + 部分唯一索引硬去重 + scope 含 trigger | 已签署 |
| trace 不参与 180 天 TTL | 已签署 |
| 默认模板文本质量（AC-16 rubric ≥4） | **待人工验收时签署** |
| 前端可用性（AC-14 rubric ≥4） | **待人工验收时签署** |

### 10.3 明确 SKIP

- SKIP：原生 PDF/Excel 导出（仅 Markdown + 浏览器打印）。
- SKIP：报告分享/匿名链接/跨设备同步（Period3）。
- SKIP：报告删除与保留策略（历史全保留，清理另立任务）。
- SKIP：跨用户模板市场。
- SKIP：正文逐字可复现（仅保证取数可追溯）。
- SKIP：自动报告历史月份补跑（仅记 missed）。

---

## 11. P0 修正（2026-12-15）：期间口径、覆盖闸门与真数字校验

本节是 v1.0 的增量修正，不改变第 3/4 节的分层与状态机，只收口四个已确认缺陷。

### 11.1 期间口径：`period_summary` 是唯一权威

| 工具 | 语义 | 参数 |
|---|---|---|
| `period_summary`（新增） | 某期**期初/期末**总资产、现金、市值、仓位与期末持仓，以及期间银证净转入与金额口径净收益（§13） | `period`（YYYY / YYYY-MM，缺省=当月） |
| `portfolio_snapshot`（收窄） | 只表示**当前最新**资产快照 | **删除 `period`**（schema / Tool Data Contract 均不再接受） |

- 期初 = `period_start` 之前最后一个可用 `asset_daily` 行；期末 = `min(period_end, today)`
  之前最后一个可用行（期中生成不指向未来）。
- blocked 行数值一律 `null`，缺失写 `missing[]`（`PERIOD_SUMMARY_BEGIN_MISSING` /
  `PERIOD_SUMMARY_END_MISSING` / `..._BLOCKED`），绝不用 0 冒充。
- 月报/年报默认模板改用 `period_summary` 取期末口径；`portfolio_snapshot` 仅用于「当前」
  状态说明。模板/契约/实现三方一致性由单测门禁（见 11.4）。

### 11.2 覆盖闸门：本期没账单就不生成空壳

`data_quality` 响应新增 `coverage`：

```json
{
  "period": "2026-10",
  "period_start": "2026-10-01",
  "period_end": "2026-10-31",
  "effective_end": "2026-10-31",
  "bill_start": "2026-01-01",
  "bill_end": "2026-09-23",
  "first_trade_date": "2026-01-05",
  "last_trade_date": "2026-09-23",
  "period_covered": false,
  "status": "insufficient",
  "reason": "账单止于 2026-09-23，未覆盖本期开始 2026-10-01。",
  "what_to_do": "先导入 2026-10 账单（需覆盖 2026-10-01 至 2026-10-31），再重新生成报告。"
}
```

- `bill_start/bill_end` 取成功导入批次的 `ranges.from/to` 并集；旧批次无 ranges 时回落
  流水首末日。`first_trade_date/last_trade_date` 始终取流水。
- `period_covered = bill_start <= period_start AND bill_end >= effective_end`，其中
  `effective_end = min(period_end, 最近已收盘交易日)` 再对齐到 `≤` 该日的最后一个交易日
  （周末/节假日不会把「账单止于最后交易日」误判为未覆盖）；未覆盖时同时写入
  `missing[]=PERIOD_NOT_COVERED`。
- `ReportGenerator` 在 **plan 之前**强制调用 `builtin.data_quality` 做覆盖检查；`period_covered=false`
  直接 `failed`（error 以「本期数据不足：」开头并带 what_to_do），不再产出 `status=ok` 的空壳报告。
- 报告状态枚举不变（failed/succeeded）；「insufficient」体现在 `coverage.status` 与 error 文案，
  不新增数据库状态。

### 11.3 真数字校验与截断重试

- `validate` 的数字白名单**只来自**：工具结果（递归提取所有定点字符串/整数/日期）+
  工具 `citations[].value_display` + 报告期间 token。正文自身不再自证。
- 正文出现未知数字 → `unknown_number:<token>`；校验失败重试 compose **1 次**，仍失败 → `failed`。
- `finish_reason ∈ {length, max_tokens}` 视为可重试失败：`truncated_output`，同样重试 1 次，
  仍截断 → `failed`。
- 保留既有禁建议词/脚本/空正文校验与 `[[n]]` 引用校验。

### 11.4 一致性门禁（`backend/tests/unit/review/test_report_p0_consistency.py`）

1. 扫描 `config/report_templates/*.md` 的反引号工具名，断言都在 `BUILTIN_SPECS` 且
   `is_tool_enabled`（已下线的 `attribution_summary` / `sector_exposure` 不得再出现）。
2. 断言 `portfolio_snapshot` 的 JSON Schema 与 Tool Data Contract 均无 `period` 参数。
3. 断言 `period_summary` 的 `period` 参数在 schema 与 contract 中一致。
4. 覆盖闸门纯函数用例：账单止于本期前 / 账单未到期末 / 账单晚于期初 / 完整覆盖 / 无期间。

## 12. P1 修正（2026-12-15）：证据包去噪、指标口径与超时预算

本节继续在 v1.0 上做增量收口，不改变状态机与 API/DB 契约（`contracts/openapi.json` 无漂移）。

### 12.1 compose 证据包去噪（`reports/generator._compact_results`）

| 项 | 改前 | 改后 |
|---|---|---|
| `data` | 先 `json.dumps` 成字符串再整包序列化（二次转义） | 保持 JSON 对象，只序列化一次 |
| 降级信息 | 只有 tool/status/data_as_of | 追加 `row_count` / `truncated` / `error_code` / `missing[]`（code+message） |
| 零结果（`row_count=0`） | 仍带整份 items/词表/阈值 | 剔除 `items/points/series/holdings/flag_glossary/flag_config/...`，只留 summary/status |
| 列表上限 | 单结果 6000 字符硬截断 | 按字段保留条数（items 10、points 8、词表 12、回合榜单 3），超出标 `*_truncated`；单结果 6000 字符兜底 |
| 报告视图 | 工具返回全量 | `view=report`：`nav_summary` 关闭 `points`、`portfolio_snapshot` 关闭跨期回合榜单与重复持仓表、`rounds_query`/`trades_query` 词表只留命中 code；`trades_query` 额外强制 `mode=full`（正文「行为特征/主要操作」依赖逐笔流水，不能吃 summary 默认值） |

- `_rewrite_report_args` 会为 `nav_summary` / `portfolio_snapshot` / `rounds_query` / `trades_query`
  自动注入 `view=report`（schema 与 Tool Data Contract 均新增该枚举参数，默认行为不变）；
  `trades_query` 默认 `mode=summary`，报告路径显式改写为 `mode=full` 以保留逐笔 evidence。
- 实测（`test_compact_results_reduces_compose_input` 的典型月报证据包：净值 30 日 + 持仓 6 +
  回合 20 + 流水 50 + 18 指标）：compose 输入 **27832 → 12417 字符（-55.4%）**，
  token 估算 **9156 → 4301（-53.0%）**，超过 35% 目标；
  真实报告路径因 `view=report` 更小。降级信息不因去噪丢失。

### 12.2 指标口径展示

- `performance_metrics.items[]` 新增 `display_zh`、`metric_hint_zh`、`window`
  （`kind`/`label_zh`/`days`/`period`）与 `window_days`；顶层新增 `period_kind`。
  - `timing.drawdown` → `kind=trailing_60td`、`days=60`、`label_zh=滚动窗口（截至期末 60 个交易日）`；
  - 月度/年度指标 → `kind=month|year`、`label_zh=本期（YYYY-MM）|全年（YYYY）`。
- `nav_summary.summary` 新增 `trading_days` / `non_trading_days`：按真实 A 股日历
  （基准日线日期集合，同 Dashboard 口径）拆分；日历不可用返回 `null`，不伪造 0。
- 报告模板与 `COMPOSE_SYSTEM` 要求按口径标签引用指标，明确区分
  「本期最大回撤（`nav_summary.summary.max_drawdown_pct`）/ 全历史最大回撤
  （`portfolio_snapshot.history.max_drawdown.mdd_pct`）/ 滚动窗口回撤（`timing.drawdown`）」，
  并要求交易日与休市日分开陈述（休市日 `0.00%` 不是交易日涨跌）。
- 本期最大回撤按**区间日收益复利净值**的峰谷计算（`daily_return_units` 已剔除银证转入/
  转出与其他外部资金流、超卖净卖款），首日收益计入区间；峰谷日即净值高点/低点日，
  回撤为 0 或观测不足时为 `null`，并透出 `NAV_MDD_INSUFFICIENT` / `NAV_MDD_GAPS` /
  `NAV_MDD_UNRELIABLE` 到 `missing[]`。

### 12.3 超时与重试预算

- `LLM_TIMEOUT_SECONDS` 默认 **90s**（原 60s）、`REPORT_GENERATE_TIMEOUT_SECONDS` 默认 **240s**（原 120s）。
- 校验失败仍然只重试 1 次（首次 compose + 1 次重试 = 最多 2 次生成）；重试前检查剩余预算
  （`_retry_budget_available`：剩余 ≥ 一次 LLM 超时），不足直接 `failed`，避免重试必撞总超时。
- 重试只回传「校验错误项 + 上一版正文」，不再整包重发证据（`compose_user_prompt(previous_draft=...)`）；
  `finish_reason=length` 仍落 `truncated_output` 走可重试失败。
- 版本：`report.compose.v2`（提示词新增口径要求）。

### 12.4 测试

| 用例 | 文件 |
|---|---|
| 证据包结构化/降级保留/零结果摘要/降噪比例/重试 2 次上限/重试载荷/预算不足跳过/默认超时 | `backend/tests/unit/delivery/reports/test_generator.py` |
| 指标窗口字段、净值交易日拆分与报告视图、portfolio 跨期裁剪、回合词表命中裁剪 | `backend/tests/unit/review/test_chat_tool_evidence.py` |
| 模板只引用启用工具（字段路径放行）、portfolio 无 period | `backend/tests/unit/review/test_report_p0_consistency.py` |

## 13. 期间资金桥接与首屏结构（2026-12-15）

本节为增量收口：不加迁移、不改 OpenAPI（`contracts/openapi.json` 无漂移），只扩展内置工具输出、
默认模板与 compose 提示词。

### 13.1 转账数据来源（真实流水，不靠资产差反推）

| 项 | 口径 |
|---|---|
| 数据源 | `ledger.trade` 账单流水；`category=transfer` 且摘要命中银行/银证/存管/跨行关键词的行 |
| 银证净转入 `net_transfer` | 窗口 `(期初快照日, 期末快照日]` 上签名的金额之和；正=净转入，负=净转出 |
| 其他外部资金流 `net_other_cashflow` | 同窗口 `transfer`/`broker_action` 中未被识别为银证转账的资金腿（打新冻结/解冻/退款、券商行为回款等） |
| 数据源缺失 | 全历史无任何账单流水 → `null` + `missing`（`PERIOD_SUMMARY_TRANSFER_SOURCE_MISSING` / `NAV_PNL_TRANSFER_SOURCE_MISSING`），不伪造 0 |
| 实现单一来源 | `stock_review/application/chat/_flows.py`（`summarize_period_flows` / `compute_pnl_units` / `load_period_flows`） |

- 转账关键词：`stock_ledger.parsers.columns.TRANSFER_SUMMARY_KEYWORDS` + 跨行转入/跨行转出；与解析器同源。
- 窗口从**期初快照日次日**开始：期初快照已包含当日收盘后的资金变动，这样桥接恒等式才闭合。

### 13.2 净收益 pnl 与桥接

```
pnl = 期末总资产 − 期初总资产 − 银证净转入 − 其他外部资金流
期初总资产 + 银证净转入 + 其他外部资金流 + pnl = 期末总资产
```

| 工具 | 新字段 |
|---|---|
| `period_summary` | `net_transfer` / `net_other_cashflow` / `pnl`（金额字符串，缺失为 `null`） |
| `nav_summary` | `summary.pnl` / `summary.net_transfer` / `summary.net_other_cashflow` / `summary.pnl_begin_source` / `summary.pnl_twr_consistent`；顶层 `missing[]` |

- `nav_summary` 的期初与 `period_summary` 同源：期间开始前最后一个可用资产日；该快照缺失时退回首行
  `prev_total_assets`（`pnl_begin_source=prev_row`），保证 pnl 与 TWR 使用同一复合起点。
- 方向一致性：`pnl_twr_consistent` 为 `null`（数据不足）/`true`/`false`；`false` 时追加
  `NAV_PNL_TWR_DIVERGENCE`（金额口径 vs 时间加权口径，资金进出放大金额变化），由附录说明。
- 停用/缺失时 `pnl` 一律 `null`：`NAV_PNL_BEGIN_MISSING` / `NAV_PNL_END_MISSING`。

### 13.3 默认模板首屏与附录

`config/report_templates/{monthly,annual}.md` 写作区改为固定结构：

1. 首屏四段（顺序不可变）：`一句话结论`（≤60 字：赚/亏多少、主要来自哪里、最大隐患）→
   `核心指标`（净收益、区间 TWR、本期最大回撤、期末仓位 4 个 KPI，缺数据「—」并说明）→
   `做得好与要改进`（2 条做得好 + 2 条要改，每条带数字或回合名）→ `下月动作`（3 条，带阈值/条件）；
2. 正文：收益表现、交易回合、行为特征、与上期/上年对比、总结；
3. `附录：数据来源与口径`：数据来源、字段路径、截断/缺失、口径细节（含桥接公式与 TWR 口径差异）
   全部收进附录，正文与用户口径说明保持中文、无内部标识。

`reports/prompts.py` 的 `COMPOSE_SYSTEM` 同步首屏四段、附录唯一落点与桥接原值约束，
`prompt_version` 升为 **`report.compose.v3`**。

### 13.4 测试

| 用例 | 文件 |
|---|---|
| 转账分类（银证 vs 打新资金腿/券商回款）、正/负/零净转入、无账单 missing | `backend/tests/unit/review/test_chat_tool_evidence.py` |
| pnl 公式与桥接恒等式、期初缺失/退回首行、pnl 与 TWR 方向一致/不一致 | 同上 |
| 首屏四段顺序、附录字段路径/截断、正文无内部标识 | `backend/tests/unit/platform/test_report_templates.py` |
| `COMPOSE_SYSTEM` 首屏/附录/桥接约束 | `backend/tests/unit/delivery/reports/test_generator.py` |
