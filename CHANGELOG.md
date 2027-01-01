# 变更日志（CHANGELOG）

本项目变更按时间倒序记录（最新在顶部）。原分散在 [README.md](README.md) 与 [AGENTS.md](AGENTS.md) 中的阶段交付说明统一迁移到本文件；新增变更请追加到顶部对应日期下。

## 2027-01-01

### 忘记密码未注册邮箱显式提示 + 登录页邮箱回填

- API-117 `POST /auth/email-codes`（`purpose=reset_password`）对未注册邮箱改为 404 `EMAIL_NOT_REGISTERED`（不再静默 200、不消耗 IP 冷却）；禁用/邮箱配额/DM 失败仍保持通用 200；新增错误码同步 contracts/CATALOG（75→76）、API-Catalog §3/§6 与 OpenAPI 元数据。
- 登录页“忘记密码？”跳转携带已输入邮箱 `/forgot-password?email=...`，找回页读取查询参数回填；发送成功文案改为“验证码已发送到该邮箱…”。
- 同步设计文档 `docs/architecture/2026-11-22-email-verification.md` v1.2、API 测试与前端测试。

## 2026-12-30

### 报告链统一改为 `sync_asset_quotes → rebuild_period → report_generate`（统一单飞语义）

- API-039 与自动报告调度入口改为 `sync_asset_quotes`（单飞 `{user}:assets`，`params={mode:"auto", follow_up:"rebuild_period", period, include_exploratory:false, rf_annual:"0.015", report_id, report_type, trigger}`）；补拉后链式 `rebuild_period` 透传 `quotes_pull_attempted` 与 `follow_up:"report_generate"` + `report_id/report_type/trigger`，成功再链式 `report_generate`；202 响应 `type` 保持 `"report_generate"`，`job_id` 指向入口 sync job，逐段 `result_ref=/api/v1/jobs/{id}` 暴露。
- 统一单飞语义：API-082/083/039 与自动调度共享入口 `{user}:assets`（sync 同参复用/异参 409）、同 period `{user}:period:{period}`（rebuild 异参 409）、`report_generate` 按 `{user}:report:{type}:{period}:{trigger}` 单飞；API-039/调度器入队前预检活跃 `report_generate`/`rebuild_period`，命中直接 409。
- API-129 报告 SSE 支持多段前置链同流逐段切换（sync 进度 → `build_done` → rebuild 进度 → `build_done` → `report_generate` step/done）；`get_latest_for_report` 按 `report_id` 不限 kind 取最新 job。
- 测试：更新/新增 API-039 入口断言与 API-083 跨入口单飞 409、调度器入口 job、sync 透传报告字段、API-129 三段链 SSE；同步 API-Catalog API-039/083/129、设计文档 §2.3/决策 7/风险 5 与 CHANGELOG。

### `sync_asset_quotes` 按持仓区间按需拉取行情（清仓后不再计入）

- 缺口检测 `detect_asset_quote_gaps` 改为按买卖数量经 `PositionReplay` 推演每只证券的持仓区间（与估值持仓重放同源；跳过债券/伪代码/货基、可转债归并 canonical），多段持仓分别求需求区间；清仓后需求区间止于清仓前最后一个工作日，不再拉到 `end`，部分卖出仍持有则延续到 `end`。
- 按持仓区间与 `market.daily_bar` 缓存覆盖求缺口（回溯窗 45d 仅在有需求时生效）；`auto` 增量窗口起点持仓直接从买卖推演裁剪到 `window_from`，不再读取 `review.asset_daily_holding` 及「持仓表缺失回退全区间」保守分支；移除 `HoldingDailyRepository.latest_date_on_or_before`。
- 新增集成测试覆盖清仓不拉到 end、清仓后已覆盖不产生缺口、部分卖出仍拉至 end；同步设计文档 §3.2/§3.3/风险 2 与决策 6。

### 报告生成改为前置链式 job（复用 `rebuild_period`）

- API-039 / 自动报告调度入口改为前置 `rebuild_period`（`scope={user}:period:{period}`，`params={period, include_exploratory:false, rf_annual:"0.015", follow_up:"report_generate", report_id, report_type, trigger}`）；重建成功同事务链式入队 `report_generate` 并 `finish result_ref=/api/v1/jobs/{report_job_id}`；前置重建取消/失败不投递后续 job；202 响应 `type` 保持 `"report_generate"`，`job_id` 指向前置 job。
- `report_generate` 移除内嵌 `build_period`（只读工具取数 + LLM 生成，不拉行情），终态 `result_ref=report_id`；修复内嵌重计算导致的职责混合与 300s 超时风险。
- `JobQueue.get_latest_for_report` 按 `params.report_id` 不限 kind 取最新 job（前置 rebuild 也带 `report_id`）；API-129 报告 SSE 在前置重建成功后同一条流自动切换到 `report_generate`（`build_done` progress 提示、切换重置事件游标），列表/详情按最新 job 终态映射失败/取消。
- 同步 API-Catalog API-039/083/129 与 §5.2、设计文档 §2.3/风险 5、旧报告设计数据流说明；新增/更新 API-039/129 与 worker 链式集成测试。

### 资产构建链路重构：行情补拉独立 job + Worker 车道隔离 + 统一 300s 超时

- 新增前置 job `sync_asset_quotes`（无状态 handler，短读事务检测 → 无事务整批补拉 → 短事务入队后续 + finish 并暴露 `result_ref=/api/v1/jobs/{next_job_id}`）：`full`/`auto` 目标区间 → 账单涉及证券/需求日期（增量含窗口起点持仓，缺失保守回退）→ `market.daily_bar` 覆盖求缺口（含 `end` stale 缺口）→ 调 `sync_daily_bars` 一次；**不调用 `compute_daily_valuations`/`load_prices`** 做纯内存推演。
- `build_assets` 移除所有行情检测/补拉分支（新增内部参数 `quotes_pull_attempted` 仅影响缺行情最终提示）；`rebuild_period` 透传 `quotes_pull_attempted`；`report_generate` 不再拉取行情（默认 false）。
- API-082 202 响应 `type` 保持 `"build_assets"`、API-083 保持 `"rebuild_period"`；`job_id` 均指向入口 `sync_asset_quotes`，后续 job 由 `result_ref` 承接；链路入队排除自身并发配额（`enqueue(..., exclude_job_id=...)`）；同参复用/异参 409 与补拉取消（终态 cancelled 不投递）语义落地；API-134 增加活跃补拉前置检查。
- Worker 按 kind 分车道：`WORKER_LANE=assets` 只消费 `build_assets` + `rebuild_period`，车道内两类任务各自独立并发配额（默认每进程 2+2 协程，`WORKER_BUILD_ASSETS_CONCURRENCY` / `WORKER_REBUILD_PERIOD_CONCURRENCY`，互不占槽；多进程仍由 compose 编排管理，跨进程总并发 = 副本数 × 每进程配额）；`general` 消费其余 kind（单进程 2 协程，含 `sync_asset_quotes`）；`all` 为单机开发/测试兼容。`JobQueue.claim` 支持 `exclude_kinds`；`_reaper`/自动报告调度仅在 general 车道。
- 所有 job kind 统一最大执行时长 300s（`WORKER_JOB_TIMEOUT_SECONDS`，`WorkerRunner` 可覆盖）；超时回滚事务、终态 `failed` + 新增错误码 `JOB_TIMEOUT`、不重试。
- 前端 `useStaleAssetBuild` 接管匹配 `sync_asset_quotes` + `build_assets`，收到入口 job 终态后按 `result_ref` 续订后续 build job。
- 设计见 [资产行情补拉与 Worker 车道设计](docs/architecture/2026-12-30-assets-quote-prefetch-and-worker-lanes.md)；同步 API-Catalog §2/§3/§4/§5 与 `make api-snapshot`。

## 2026-12-29

### 认知策略正文保存支持保留/清空规则

- API-141 `PUT /strategies/{id}` 新增 `rule_action`（`keep`/`clear`，默认 `keep`）：内容变化生成新版本时，`keep` 将旧当前版本有效规则复制到新版本（清空旧 span/quote，保留状态与 `source_missing` 标记），`clear` 新版本不携带规则；旧版本规则行保留不可变历史。
- 前端策略编辑页在当前版本已有规则时，保存前弹出「清空规则 / 保留规则」选择；没有规则时直接保存不弹窗。

### 认知策略单激活约束 + 画像取数修正

- 迁移 `0042_strategy_single_active`：历史多 `active` 保留 `updated_at` 最新一条、其余降 `draft`；新增部分唯一索引 `uq_strategy_document_one_active (user_id) WHERE status='active'`。
- API-142 激活已有其他 `active` 返回 409 `STRATEGY_ACTIVE_CONFLICT`（并发由部分唯一索引兜底），并把新错误码同步进错误码表与 OpenAPI 元数据；已 `active` 策略编辑正文保持 `active` 不回 `draft`。
- 人物画像构建与空态诊断的评估 run 取数增加 `active_only` 过滤，只消费当前 `active` 策略的 succeeded run，归档/草稿策略旧 run 不再导致 `rule_consistency` 漂移；API-152 的 `inputs_hash` 复用增加同策略约束，禁止新激活策略复用归档策略的旧 run。

### API-172 截图资源约束

- API-172 增加按用户窗口限流（`SHARE_SCREENSHOT_USER_RATE_LIMIT`，默认 10/60s，0 关闭），超限 429 `RATE_LIMITED` + `Retry-After`。
- `ShareScreenshotService` 用 `asyncio.Semaphore` 限制并发（`SHARE_SCREENSHOT_MAX_CONCURRENCY`，默认 1），排队超过 `SHARE_SCREENSHOT_WAIT_TIMEOUT_SECONDS`（默认 10s）快速失败 429；客户端断开/取消在排队前后与截图前检查，取消时释放信号量并关闭上下文（返回 499）。

## 2026-12-28

### 人物画像重设计 + 通用提示词模板（T-PR-00~11 已交付）

- 画像期间收敛为半年度/年度/自定义（`stock_contracts.periods` 唯一解析，引擎 `persona_engine@1.2.0`，门槛 half 40/15/15/8、year 60/20/20/10、custom 5/3/3/2）。
- `review.report_template` → `review.prompt_template`（复合 PK `(user_id,purpose,template_key)`，API `/prompt-templates/{purpose}/{template_key}`，错误码 `PROMPT_TEMPLATE_CONFLICT` 412，旧 `/report-templates` 与 `ReportTemplate*` 已下线）。
- 迁移 `0040_prompt_template_persona_comment` 给 `review.persona_snapshot` 增 `llm_comment_*` 列（1 快照 1 短评，不建独立表、不改 `user_setting`）；API-160 重建支持 `use_llm`（缺省 false），API-158 只读映射 `comment` 四态、API-159 支持 `year`/`dedupe` 且不返回短评；kill switch `PERSONA_COMMENT_ENABLED`、超时 `PERSONA_COMMENT_TIMEOUT_SECONDS`。
- 前端画像功能迁到 `frontend/apps/web/src/pages/persona/`（`strategy` 下旧画像文件删除），`PeriodInput` 支持 `YYYY-H1/H2`。
- 设计见 [人物画像后端设计](docs/architecture/2026-12-28-persona-backend-design.md)，任务与验收记录见 [tasks](docs/tasks/2026-12-28-persona-redesign-tasks.md)。

### 人物画像分享（API-168~171）

- 迁移 `0041_persona_share`（能力表、无 RLS），API-168~171——按 `(period_start, period_end)` 开启/回显/撤销分享（一区间一活跃链接，重复开启返回原链接，无精确快照 409 `PERSONA_NOT_READY`）。
- 匿名 `GET /persona-shares/{token}` 读取该区间**最新**画像快照（重建自动更新）、无账号字段、410 `SHARE_EXPIRED`、双桶限流、`no-store`/`noindex`。
- 前端 `/persona` 页头统一「生成链接」入口（与报告分享共用 `SharePopover`）、复用概览/证据组件的公开页 `/s?token=xxx&type=persona`（仅两模块），未开启/已撤销跳 `/404`。
- 设计见 [2026-12-28-persona-share-design.md](docs/architecture/2026-12-28-persona-share-design.md)。

### 分享页增强与保存图片（API-172）

- 公开报告/画像分享页底部展示应用地址与宣传语「记录每一笔交易，沉淀可复用的投资认知。」。
- 登录侧分享 Popover 内提供「图片分享」按钮（下载图标），触发 **API-172 `POST /shares/screenshot`**（登录 + write scope）由后端 Playwright Chromium 以 2x 分辨率整页截图返回 `image/png`，前端按 `html title_时间戳.png` 下载；请求 `device` 区分设备（桌面 `desktop` 1200 宽 / 移动端 `mobile` 440 宽，2x 输出分别为 2400px / 880px）。
- 接口仅允许 `PUBLIC_WEB_BASE_URL` 同源的分享页并规范化 URL（防 SSRF），超时 `SHARE_SCREENSHOT_TIMEOUT_SECONDS`（默认 20s）；截图时隐藏 `[data-screenshot-hide]` 入口。API 镜像已安装 Chromium，本地实跑需 `uv run playwright install chromium`。

## 2026-12-22

### 帮助中心文档检索（RAG over pgvector）

- 新增内置只读工具 `builtin.docs_search`（仅内置、`mcp_exposed=false`、单轮最多 2 次、`timeout_ms=12000`）；`stock_core.kb`（规范化/checksum/切片，零 I/O）、`stock_platform.kb`（SiliconFlow embed/rerank 客户端、离线索引、pgvector 召回）、`stock_review...chat/kb.py`（转 `ToolResult` + `[[n]]` 出处）。
- 迁移 `0039_kb_helpdocs` 建 `platform.kb_document/kb_chunk/kb_ingest_run`（**公共数据、无 `user_id`、无 RLS**）并 `CREATE EXTENSION vector`（缺扩展立即失败）；dev 镜像换 `pgvector/pgvector:pg16`，`infra/postgres/init/00-bootstrap.sql` 预装扩展。
- 离线索引入口 `make index-docs`（`--dry-run/--force/--path/--max-files`；退出码 0/2/3/4/5/6；`--dry-run` 不联网不写库）。未配 `SILICONFLOW_API_KEY` 或索引为空时工具**降级**为 `EMBEDDING_NOT_CONFIGURED` / `INDEX_EMPTY`，不阻断对话。
- 设计见 [帮助中心文档检索](docs/architecture/2026-12-22-help-center-doc-rag-design.md)，任务与证据见 [tasks](docs/tasks/2026-12-22-help-center-doc-rag-tasks.md)。**H-3：生产库装 pgvector 属 DBA 批准项，未批准不得部署 prod**。

## 2026-12-20

### 基准目录与三线看板（设计 v1.3，r4 四项见 [v1.4 修订](docs/architecture/2026-12-20-benchmark-instrument-base100-chart-v1.4-addendum.md)）

- 迁移 `0038_benchmark_instrument` 新建 `market.instrument`（类型化 id `idx:/etf:/stock:` + 历史别名 `source=legacy`，无 RLS）与 `instrument_sync_state`，`user_setting` 增 `benchmark_source/benchmark_set_at`。
- `sync-instruments` 做 upsert/缺席计数/连续 2 次墓碑/80% 实体与 20% 墓碑尖峰守卫（失败保留旧目录）；`sync-benchmark` 同步默认+用户在用+别名基准（指数 `index_v1` 独立覆盖）；`MarketDataSource.get_benchmark_bars` 三适配器（`idx:` 不走 `validate_symbols`）。
- API-055 返回 `benchmark` 对象、API-056 `PUT /settings/benchmark`（CAS/幂等/审计/覆盖校验；`benchmark_id=null` 恢复默认 `source=default`）、API-163 `GET /benchmarks/search`、API-085 扩为总资产/累积收益/基准三线基期 100 + 原始值表 + `status=ok/degraded/empty`、`limit` 为可绘制点数；`/nav` 的 `benchmark` 缺省跟随用户设置且不静默回退 `hs300_tr`；日历语义固定 `CALENDAR_BENCHMARK_ID`。
- 设计见 [2026-12-20-benchmark-instrument-and-base100-chart-v1.3.md](docs/architecture/2026-12-20-benchmark-instrument-and-base100-chart-v1.3.md)。

## 2026-12-18

### 报告分享（API-043/044/045/130）

- 迁移 `0032_report_share`，API-043/044/045/130——成功报告可生成匿名只读链接（快照固定分享时点、永久到撤销、一报告一活跃链接），匿名 `GET /shares/{token}` 只按 token 哈希命中、410 `SHARE_EXPIRED`、双桶限流、`noindex`/`no-store`；前端匿名页 `/s/<token>`。
- 设计见 [2026-12-18-report-share.md](docs/architecture/2026-12-18-report-share.md)。

### 认知策略 P0

- 迁移 `0033_holding_daily`/`0034_trade_context`，API-131/132/134/135/136/164——每日持仓与组合暴露（`exposure` 镜像资产日、blocked 显式降级）、逐笔入场/退出上下文（streak、MFE/MAE、前瞻、`feature_status/missing`）与后台重建（job `build_trade_context`）；`build_assets` 是持仓/金额唯一写入者。
- 设计见 [P0 数据设计](docs/architecture/2026-12-18-cognitive-strategy-data-design.md)。

### 认知策略 P1 + 人物画像

- 迁移 `0035_strategy_docs`/`0036_strategy_eval`/`0037_persona`，API-137~162——策略文档版本化（`If-Match` 乐观锁、激活/归档）、LLM 抽取 12 类规则并逐条确认/拒绝、按期间评估（`inputs_hash` 复用/force、取消、证据）、声明/期间/版本三模式对比，人物画像与认知策略/评估解耦并支持历史；前端 `/strategies`（中心页、模板、画像 `/persona`、对比 `/strategies/compare`、详情/规则/版本/评估）。
- 设计见 [P1 设计 v1.5](docs/architecture/2026-12-18-cognitive-strategy-p1-design.md)、[任务](docs/tasks/2026-12-18-cognitive-strategy-tasks.md)、[用户指南](docs/user-guide/cognitive-strategy.md)。

## 2026-12-17

### 本人审计日志（API-065）

- 迁移 `0031_audit_append_only`（只追加），API-065 + `/audit` 页——本人登录/Token/导入撤销/流水修改删除等事件，action/target_type/时间筛选 + 服务端游标分页；admin 聚合 API-066 仍为 API-only。
- 设计见 [2026-12-17-audit-log-read-design.md](docs/architecture/2026-12-17-audit-log-read-design.md)，任务见 [实施任务](docs/tasks/2026-12-17-audit-log-read-tasks.md)。

## 2026-12-13

### LLM 可定制报告（Period2-09/13 重做；2026-12-15/16 收口）

- `review.report`/`report_template`/`report_schedule_event`（迁移 `0029_report`、`0030_report_auto_prefs`）；LLM 按用户可编辑 skill.md 模板 + 只读工具自由生成 Markdown，正文写入报告专用 chat 会话（不进问答历史、清空对话后仍可读）。
- worker `report_generate`（plan-execute→至多一轮 replan→compose→validate）+ 自动调度（最后交易日 16:30 触发、宽限 3 天、超窗记 missed、部分唯一索引硬去重）。
- API-039~041（生成/列表/详情）、**API-129 生成进度 SSE**（`meta/step/progress/done/error`，`Last-Event-ID` 续传）、API-125~128（模板 GET/PUT/revert + 自动状态），**API-042 HTML/PDF 下载已移除**；前端 `/reports` 真实页（月/年报 Tab、期间选择、SSE 状态、Markdown 详情 + trace 时间线 + 模板编辑器）与设置「自动报告」开关。
- **默认模板首屏固定四段**（一句话结论 / 4 KPI / 2 好 2 改 / 3 个下月动作），字段路径、截断/缺失、口径细节只进「附录」；**收益桥接** `period_summary.net_transfer` + `nav_summary.summary.pnl`（`pnl = 期末−期初−银证净转入−其他外部资金流`，`pnl_twr_consistent` 做方向校验）。
- 生成前强制 `data_quality` 覆盖闸门（无本期账单按「本期内没有任何操作」生成并在正文顶部加引用提示、部分覆盖降级），正文未知数字触发 `unknown_number` 重试 1 次。
- **工具现状**：`trades_query` 默认 `mode=summary`（`full` 才返回逐笔）、`rounds_query` 仅 7 个展示字段 + 顶层旗标聚合、`attribution_summary`/`sector_exposure` 下线、`load_report` 上期报告优先（`chat.plan.v4`）；月报未接入五因子归因（设计 §8.2 L715-720 的 09b 同源接入仍未做）。
- 设计见 [LLM 可定制报告](docs/architecture/2026-12-13-llm-skill-md-reports.md)，任务与证据见 [tasks](docs/prd/llm-skill-md-reports/tasks.md)；旧月度报告设计（superseded）见 [2026-10-28-monthly-report.md](docs/architecture/2026-10-28-monthly-report.md)。

## 2026-12-07

### 星星助手暂停/恢复 + 澄清等待（2026-12-06/07 已交付）

- `CHAT_CHECKPOINTER_ENABLED=true` 时 LangGraph `AsyncPostgresSaver`（`stock_platform.chat_checkpointer`，懒启动建表）持久化每轮 checkpoint（`thread_id=turn_id`，TTL 7 天）。
- **停止=暂停**（API-122 `stop` → `paused`，可恢复；`abort` 仅内部终结态；独立 `/pause` 别名已合并删除）；API-123 `resume` 从断点续跑、API-124 `clarify` 用 `Command(resume)` 恢复 `interrupt()` 挂起的澄清节点（最多 2 轮，超限结束并提示重新提问）。
- **新 turn 开启即作废旧 pending turn**：发送新消息时若本会话存在 `paused`/`awaiting_input` 旧轮次，置为 `abort` 并清空 `pending_prompt`，不可再恢复（running 旧轮次仍由在途闸门 429 拦截）。
- `GET /chat/conversation` 增加 `pending_turn`（paused/awaiting_input + `pending_prompt`），前端重开对话自动弹澄清输入框；恢复流按 `from_seq` 去重。数据迁移 `0027_chat_pause_resume`（`chat_turn.pending_prompt`）。另有 API-121 昵称更新与在途闸门 `CHAT_MAX_INFLIGHT`。
- 设计见 [暂停/恢复与澄清等待](docs/architecture/2026-12-07-chat-pause-resume-checkpointer-design.md)；相关设计见 [对话停止与在途闸门（2026-12-06）](docs/architecture/2026-12-06-chat-stop-and-inflight.md)。

## 2026-11-29

### LLM Planner P1 + 能力发现 P2

- `stock_contracts.chat.catalog` 四份语义契约（Intent/Capability/Constraints + 工具 Data Contract）、`chat.understand.v2`、`LlmPlanner`（`chat.plan.v1`，`CHAT_PLANNER_MODE=auto/rules/llm`，`llm` 失败不回落规则）、迁移 `0025_llm_planner`（`chat_turn.plan/planner`）。
- 能力发现 `GET /chat/capabilities`（API-120，响应含 `domains/intents/tools/limits/suggestions`）与前端「星星助手」标题旁「能力介绍」Radix 弹窗（工具表格 + 示例问法填入/覆盖输入框），空态建议 chips 与弹窗同源（后端 `SUGGESTION_CASES`）。
- 设计见 [LLM Planner 开发设计](docs/architecture/2026-11-25-llm-planner-design.md)；**未做**：能力点击埋点、输入联想/追问/tooltip、「问得最多的问题」聚类。

## 2026-11-22

### 模型供应商切换

- `config/llm_providers.json` 目录（智谱 `glm-4.7-flash`/`glm-4-flash`、小米 `mimo-v2.6-flash`/`mimo-v2.6-pro`，key 环境变量 `GLM_API_KEY`/`MIMO_API_KEY`）+ 用户偏好组 `llm`（迁移 `0024_user_llm_prefs`，设置页选择、聊天按请求路由、无需重启）。
- 设计见 [模型供应商切换](docs/architecture/2026-11-22-llm-provider-switching.md)。

### 邮箱验证码 + 忘记密码（API-117/118/119）

- 迁移 `0023_email_verification`，新增 API-117/118/119：注册邮箱验证码、认证验证策略、找回密码（全量 refresh/PAT 撤销）。
- 阿里云 DM 默认凭据、精确 60s IP/邮箱冷却、10 分钟 TTL、10 次失败锁定；前端注册页验证码、登录页找回入口与 `/forgot-password`。
- 设计见 [2026-11-22-email-verification](docs/architecture/2026-11-22-email-verification.md)。

## 2026-11-20

### 智能分析助手

- 迁移 `0020_chat_assistant` + `0021_chat_message_status_width`（单会话/消息/轮次/工具/LLM 调用 5 表 + RLS）、GLM-4.7-Flash / GLM-4-Flash provider（2026-11-22 扩展为多供应商）；`ChatQueryFacade` **15 个内置只读工具、13 个启用**（资产、流水、回合、回合详情、资产快照、期间资产摘要、净值、基准摘要、指标、质量、解释、上期报告、帮助文档检索；`attribution_summary` 与 `sector_exposure` 于 2026-12-15 下线，实现与契约保留）。
- 10 轮/800K 压缩；语义理解/指代；LangGraph 单轮编排；API-077/078/112~116；回放 deterministic/llm/full；前端悬浮窗「星星助手」+ 数据菜单「问答历史」已接入 assistant-ui；回答通过 SSE 增量显示。
- 设计见 [完整开发设计](docs/architecture/2026-11-20-intelligent-assistant-design.md)（调研稿 [已被取代](docs/architecture/2026-11-19-intelligent-assistant-research.md)）。

## 2026-11-15~19

### Period2-21 增量（初始任务表外）

- 超卖卖出人工修订 API-107~109（注入资金腿+买入腿、可撤回、重算回合/资产，`revision_of` 标记）；账单数据治理 API-110（重置本人账单数据）与 API-111（旗标重建状态/未覆盖原因）；行情 `sync-market` 改增量同步并输出未到当日证券；货基口径收口至 2.4、送股/转增并入 `rights`。
- 前端 Tailwind + Radix 组件层**全局化**（取代导入页 H-1 限定域，`tw-` 前缀、`preflight:false`、全局 `styles/tailwind.css`、Radix 统一在 `components/ui` 二次封装，页面按子模块导入），决议见 [UI 全局化决议](docs/architecture/2026-11-19-frontend-ui-globalization.md)。

## 2026-11-13

### 导入映射重构 v2（Period2-20）

- 迁移 `0015_import_mapping_v2`；v2 两阶段导入（`X-Import-Flow: v2` 显式开启，缺省保持 legacy 严格 422）：API-098 列映射（`If-Match: <mapping_version>` 乐观锁）→ API-099 类型确认 → API-011 提交；API-106 预览刷新、API-100/101 列映射模板、API-102~105 管理员列规则。
- 追加平安证券预设 `sys:pingan`、券商模板锁定与预设类型复制；2026-12-08 起 legacy 单步链路已下线（迁移 `0028`），所有客户端统一走「映射 → 类型 → 就绪 → 提交」。
- `/import` 向导最初按设计 H-1 使用**限定范围 Tailwind + shadcn**，2026-11-19 起已全局化；原设计与评审见 [设计](docs/architecture/2026-11-13-import-mapping-refactor.md) / [DevDesign-Review](docs/reviews/2026-11-13-DevDesign-Review-import-mapping-refactor.md)（H-1 范围限制已被取代，历史记录保留）。

### 用户偏好配置（Period2-19）

- 迁移 `0014_user_setting_preferences`、`GET /settings`（API-055）与 `PATCH /settings`（API-096）、`POST /settings/trade-flags/rebuild`（API-097）；账单旗标阈值/窗口参数化并带 `flags_hash` 过期识别与「立即重算」、看板/回合 stale 横幅；概念过滤 `off/hide/exclude` 接入 API-087（additive `concept.filters`/`filtered_*`/条件 ETag 与 `Cache-Control`）。
- 设计见 [2026-11-11-user-preferences.md](docs/architecture/2026-11-11-user-preferences.md)。

## 2026-11-05

### FIFO 回合洞察增强（Period2-18）

- 迁移 `0012_review_round_insights`、真实交易日历 B0~B3 前瞻收益、持有期分桶/旗标、`/rounds-insights` 页、回合详情洞察区块、逐笔理由编辑；含 `PUT/DELETE /trades/{trade_id}/reason`（API-090/091）、`GET /rounds/insights`（API-092）、`GET /rounds/{round_id}/insights`（API-093）、`POST /rounds/insights/refresh`（API-094）。设计见 [2026-11-04-fifo-round-insights.md](docs/architecture/2026-11-04-fifo-round-insights.md)。未覆盖：>5000 笔转后台 202 分支（构造方式见验收记录）。

## 2026-11-02

### 五因子归因（Period2-08；2026-11-04 完成口径收口）

- 08a~08g 已交付并验收——设计 v1.0 [2026-11-02-five-factor-attribution.md](docs/architecture/2026-11-02-five-factor-attribution.md) / [交叉评审](docs/reviews/2026-11-02-DevDesign-Review-five-factor-attribution.md)；含 `GET /attribution`（API-036）与 `/attribution` 页面。
- 当前口径：`new_stock` 按本期窗口判定、打新损益进账户级桶 `ipo_pnl`；降级只由「未归因标的损益」超容差（期末总资产 0.2%）触发；`VALUATION_GAP_ABOVE_TOLERANCE`/`SECTOR_BAR_FALLBACK`/`SECTOR_CLASSIFICATION_LOOKAHEAD` 为 `info`，lookahead 需 `SECTOR_LOOKAHEAD_ENABLED=true` + 请求 `classification_lookahead=allow`。
- 月报已改由 LLM 可定制报告生成（2026-12-13），未接入五因子归因；`attribution_summary` 工具 2026-12-15 下线。
