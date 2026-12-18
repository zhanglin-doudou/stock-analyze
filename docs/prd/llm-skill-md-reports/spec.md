# LLM 驱动的可定制报告（月报/年报）- Product Requirements Document

> **交付状态（2026-12-16）**：已交付并验收。API-039~041 / 125~128 / 129（生成进度 SSE）；前端 `/reports` 为真实页（期间选择、SSE 状态、详情 trace、模板编辑器、自动开关）。默认模板首屏四段 + 附录、收益桥接与工具收口见[设计 §13](../../architecture/2026-12-13-llm-skill-md-reports.md)。下文“现状/未实现/占位”均为 **2026-12-13 设计基线**，仅作历史记录。

## Overview
- **Summary**：把报告功能从「确定性模板」转向「LLM 按可编辑 skill.md 指令 + 工具取数自由生成」。月报、年报各一份可保存/修改的 skill.md 模板（系统提供默认值，用户未编辑前用默认）；每用户每月/每年可生成多份报告，界面默认只展示每个 period 最新 2 份；新增只读工具 `load_report`，报告生成与星星助手聊天均可用，支持按 skill.md 指令加载上月/某年报告做对比总结；用户可开启自动月报/年报（默认关闭），在每个自然月/年最后一个交易日收盘后（16:30 起）触发，生成前先 `rebuild-period` 保证数据新鲜。
- **Purpose**：让用户用自然语言指令自由定义报告内容与对比视角，复用已有指标/资产/回合/归因等只读工具与 LLM 编排能力，替代未落地的旧模板化月报设计。
- **Target Users**：已登录的普通用户（`1234@dev.com` 等）；管理员不读业务报告（越权 403，与既有铁律一致）。

## Goals
- 月报/年报各有一份**用户可编辑**的 skill.md，系统提供默认模板，未编辑时回退默认。
- 手动/自动生成都产出一份 Markdown 报告，数字来自工具（可追溯），文案/对比由 LLM 生成。
- 每用户每 period 允许多份报告；列表默认展示该 period 最新 2 份，历史可查。
- `load_report` 工具：报告生成时按 skill.md 取历史报告对比；同时在星星助手聊天可用。
- 自动月报/年报：用户偏好开关，默认关；最后交易日 16:30 后触发，先 rebuild 再生成，幂等去重。
- 前端 `/reports` 从占位升级为真实页面（列表 + 详情渲染 + 生成），新增模板编辑器与自动开关设置。

## Non-Goals
- 不做原生 PDF 导出（前端 Markdown 渲染 + 浏览器打印即可，沿用旧设计 A-02 结论）。
- 不做报告分享/匿名访问/跨设备同步（Period3 范畴）。
- 不做报告删除/保留策略（历史全保留；清理另立任务）。
- 不废弃星星助手现有 10 个工具的行为（2026-12-13 设计基线；现为 13 个内置 / 11 个启用，`load_report` 当时为新增）；`load_report` 不改旧工具。
- 不把 `skill.md` 做成跨用户共享的模板市场（本期仅每用户各自一份）。
- 不保证报告正文逐字可复现（LLM 文案天然非确定）；只保证**取数来源**可追溯（skill_hash + 工具 trace）。
- 自动报告错过窗口（宕机/行情未同步）不补跑历史月份，仅记录 missed 事件，用户可手动补。

## Background & Context
- **旧设计被取代**：[2026-10-28-monthly-report.md](file:///Users/bean/Documents/AI/stock-analyze/docs/architecture/2026-10-28-monthly-report.md) 是 v0.1 未实现稿，采用**确定性区块模板 + 明确拒绝 LLM 生成**（其 §1.4「LLM 生成结论（违反零口径/可复现/offline）」）。本需求方向相反（LLM 自由生成 + skill.md 定制），故该文档标记为 **superseded**，其 `review.report` 表结构、API-039~042 的旧语义（同 spec 复用 report_id / 单份 per period / HTML 下载）全部作废，以本 spec 为准。
- **已就绪可复用**：
  - LLM 编排与供应商目录：`stock_delivery.chat`（固定图 + `LlmProviderFactory` + `config/llm_providers.json` + 用户 `llm` 偏好），见 [chat/AGENTS.md](file:///Users/bean/Documents/AI/stock-analyze/backend/packages/delivery/src/stock_delivery/chat/AGENTS.md)。
  - 只读工具平台：`ToolRegistry` / `RulePlanner` / `ToolExecutor`（2026-12-18 起为唯一工具链，`TOOL_PLATFORM_ENABLED` 已下线），内置工具 `BUILTIN_SPECS` 在 `stock_review/application/chat/provider.py`；`side_effect=="read"` 强制只读（[executor.py](file:///Users/bean/Documents/AI/stock-analyze/backend/packages/delivery/src/stock_delivery/chat/tools/executor.py)）。
  - 能力发现：`GET /chat/capabilities`（API-120）渲染 `BUILTIN_SPECS`；新工具登记后前端「能力介绍」自动可见。
  - 交易日历底层：`stock_review/application/dashboard.py::_load_trading_calendar`（基于 `hs300_tr` 日线日期集合），但**无现成「某月/年最后一个交易日」函数**，需新增纯函数。
  - JobQueue / worker：`stock_platform.jobs.JobQueue`（单飞/心跳/租约）+ `stock_worker.runner` 持续消费；**无 cron 调度器**（[DEPLOYMENT.md](file:///Users/bean/Documents/AI/stock-analyze/docs/DEPLOYMENT.md) §P1 定时任务未开始），需新增调度循环。
  - API-083 `POST /jobs/rebuild-period`（`rebuild_period_job`）已落地，生成报告前复用其构建链。
  - 用户偏好声明式注册表：`stock_contracts/preferences.py`（加组/键顺），已有迁移模式（如 `0024_user_llm_prefs`）。
  - 前端 `/reports` 在 2026-12-13 前为 `FeaturePlaceholder`（[router.tsx](file:///Users/bean/Documents/AI/stock-analyze/frontend/apps/web/src/router.tsx) L95-103）；**现已替换为真实页**；assistant 已有 Markdown 渲染能力可复用。
  - **chat trace 持久化与前端组件可复用**：`ChatRepository.get_trace`、`GET /chat/turns/{id}/trace`（`ChatTraceOut`）、前端 `ChatHistory`/`TimelineList`，报告执行过程直接复用（见下方架构决策）。
- **架构决策（用户反馈 2026-12-13 确认，优先级最高）**：
  - **新编排 = plan-execute 模式**：报告生成使用 `stock_delivery/reports/` 下的**全新编排**（planner 节点产出工具调用计划 → executor 按计划执行取数，可一轮 re-plan → compose 生成 Markdown → validate → persist），**不复用聊天固定图**。
  - **不做 checkpoint**：报告图 `graph.compile(checkpointer=None)`，无暂停/恢复/澄清挂起，与聊天的 checkpointer 能力解耦。
  - **持久化复用 chat 表**：每次报告生成 = 一条 `chat_turn`（归属该用户的 report 会话），用户消息=生成指令、assistant 消息=Markdown 报告正文；`chat_tool_call`/`chat_llm_call`/`chat_turn_event` 记录执行过程。复用 `ChatRepository`（`get_or_create_conversation/create_turn/append_message/record_tool_call`，[repositories/chat.py](file:///Users/bean/Documents/AI/stock-analyze/backend/packages/platform/src/stock_platform/repositories/chat.py)）写 trace。
  - **薄元数据表**：新增 `review.report`（`report_id, user_id, conversation_id, turn_id, type, period, trigger, skill_hash, status, data_as_of, 时间戳`）做列表索引与元数据；正文与 trace 仍在 chat 表。`review.report_template` 独立存 skill.md（非 chat）。
  - **详情展示执行过程**：报告详情返回 `turn_id`，前端复用 `GET /chat/turns/{turn_id}/trace` + `ChatHistory`/`TimelineList`（[ChatHistory.tsx](file:///Users/bean/Documents/AI/stock-analyze/frontend/apps/web/src/pages/ChatHistory.tsx)、[timeline.tsx](file:///Users/bean/Documents/AI/stock-analyze/frontend/apps/web/src/assistant/timeline.tsx)）渲染执行时间线，体验等同问答历史详情。
  - **报告会话与问答历史隔离（2026-12-13 评审修订 r2）**：为 `chat_conversation` 新增 discriminator 列 `kind text not null default 'chat'`，报告生成写入**独立** report 会话（`kind='report'`）。存量唯一约束 `uq_chat_conversation_user` 由 `(user_id)` 改为 `(user_id, kind)`（迁移 drop/recreate）。`ChatRepository` 的 `get_or_create_conversation` / `get_conversation` / `delete_conversation` / `reset_conversation` / `increment_turn_count` **全部按 `kind='chat'` 限定**：报告会话不参与问答历史读取，"清空对话"（API-115）不删除报告正文与 trace。报告只在 `/reports` 展示；`GET /chat/conversation` 返回的 messages 不含 report turn。
- **API 契约现状（2026-12-13 基线）**：API-Catalog 当时已登记 API-039~042 但 OpenAPI 无操作；本设计**修订** API-039~041 语义、**移除** API-042（不再需要 HTML 下载），新增模板端点 API-125~127。**实现后实际登记**：API-039~041、125~128、129（SSE）；API-042 已从 Catalog 删除。

## Functional Requirements

### FR-1：报告模板（skill.md）管理
- **FR-1.1** 系统随版本提供默认月报模板与默认年报模板（Markdown 文本），存放于 `config/report_templates/`，内容含「加载上期报告对比」的指令示例。
- **FR-1.2** 每个用户对 `monthly` / `annual` 各有一份可编辑副本；未编辑时读取系统默认；编辑后存用户副本（带内容哈希 `skill_hash` 与 `updated_at`）。
- **FR-1.3** API：`GET /report-templates/{type}` 取当前生效内容（用户副本 or 默认）；`PUT /report-templates/{type}` 保存（乐观锁 `If-Match: skill_hash`）；`POST /report-templates/{type}/revert` 恢复默认。`type ∈ {monthly, annual}`。
- **FR-1.4** 模板内容有最大长度上限；非法 type → 422；跨用户不可见（RLS）。
- **FR-1.5** 生成报告时对 skill.md 做**快照**：`review.report` 存 `skill_hash` + `skill_content`（生成瞬间指令全文，非仅 hash），保证事后可复核当时口径；报告不可变。

### FR-2：手动生成报告
- **FR-2.1** `POST /reports`（API-039 修订）：入参 `type ∈ {monthly, annual}`、`period`（monthly=`YYYY-MM`，annual=`YYYY`）；异步 202 + `report_id` + `job_id` + `Location`。
- **FR-2.2** 生成流程：先 `rebuild-period`（rounds→assets→nav→metrics，与 API-083 同源）→ 进入**全新 plan-execute 编排**（不接 checkpoint）：planner 按 skill.md 产出工具调用计划 → executor 执行只读工具取数（含 `load_report`），可一轮 re-plan → compose 生成 Markdown → 校验 → 持久化到 chat 表（一条 `chat_turn`：用户消息=指令，assistant 消息=正文，tool/llm/event 留痕）并写 `review.report` 薄元数据；`rebuild-period` 以抽取的 `build_period(user_id, period, …)` 复用（不改 job handler 语义）；编排使用独立 `ToolExecutor`（步数上限自 settings，默认 8）。
- **FR-2.3** 每用户每 `(type, period)` 可生成多份；每次成功生成新建一条 report 记录（`report_id` 随机，不再按 spec 确定性复用）。同请求幂等键重放返回同一 202。
- **FR-2.4** 薄元数据 `review.report` 字段：`report_id, user_id, conversation_id, turn_id, type, period, trigger ∈ {manual, auto}, status ∈ {pending,running,succeeded,failed}, skill_hash, skill_content, data_as_of, error, created_at, started_at, finished_at`；**正文 Markdown 存于该 turn 的 assistant `chat_message`，执行 trace 存于 `chat_tool_call`/`chat_llm_call`/`chat_turn_event`**（复用 chat 表，不重复存）。`data_as_of` 取该期**已同步的最新交易日**（`min(该期最后交易日, 最新可用交易日)`），期中生成不得指向未来日期。报告状态以 `review.report.status` 为准；`chat_turn.status` 显式映射 `running/failed/ok`，不回写报告自定义枚举。
- **FR-2.5** LLM 不可用/校验失败 → `status=failed` + 可读错误原因；不产生半截正文。
- **FR-2.6** 手动生成受配额/并发限制（与 API-039 既有 429 一致）。

### FR-3：报告列表与详情
- **FR-3.1** `GET /reports`（API-040 修订）：query `type`（必填）、`period?`、`limit?`；默认返回**每个 period 最新 2 份**（按 `generated_at DESC`），按 period 倒序分组，并默认只取最近 N 个 period（N 可配，防无界增长）。`include_all=true` 时返回某 period 全部历史（需同时给 `period`）。
- **FR-3.2** `GET /reports/{report_id}`（API-041 修订）：返回元数据 + Markdown `content`（取自对应 turn 的 assistant 消息）+ `turn_id`（供前端拉取执行 trace）；跨租户 404 `NOT_FOUND`；admin 403 `ADMIN_CANNOT_READ_TRADES`。
- **FR-3.2b** 报告详情可查看执行过程：前端用 `turn_id` 调 `GET /chat/turns/{turn_id}/trace`，复用问答历史详情的 `TimelineList` 渲染 planner / 工具调用 / LLM 调用时间线（体验等同问答历史详情）。
- **FR-3.3** `GET /jobs/{job_id}`（API-062 既有）：`type=report_generate`，`result_ref=report_id`，进度可读。
- **FR-3.4** API-042（HTML/PDF 下载）本期**移除**（正文在详情返回，前端渲染 + 浏览器打印）；API-Catalog 标注 deprecated/移除并同步 sdk。

### FR-4：自动报告（默认关闭）
- **FR-4.1** 用户偏好新增组 `report_auto`，键 `monthly_enabled`（bool，默认 false）、`annual_enabled`（bool，默认 false），走既有 `PATCH /preferences` 与迁移模式。
- **FR-4.2** 调度器（worker 内新增循环）评估**上一个已结束 period**：取其最后交易日 `T`；当 `now ∈ [T 16:30, T + 宽限期]`、该期行情已同步、用户已开启对应开关、且该 `(type, period, trigger=auto)` 无成功/进行中报告时，入队 `report_generate`（trigger=auto）。**不依赖"今天是否为最后交易日"**，以支持跨月边界重试。
- **FR-4.3** 「最后一个交易日」判定：基于交易日历（hs300_tr 日线日期集合）取该月/年 ≤ 期末的最大交易日。若该期行情尚未同步，在宽限期（默认 3 个自然日，可跨入次月）内后续 tick 重试；超窗则记 `missed_auto_report` 事件并不再补跑。
- **FR-4.4** 自动生成同样先 rebuild 再生成；幂等：DB 部分唯一索引 `unique(user_id, type, period) where trigger='auto' and status<>'failed'` 做硬去重；调度器以 `insert ... on conflict do nothing` 先占位再入队；JobQueue 单飞 scope 区分 trigger（`{user}:report:{type}:{period}:{trigger}`）避免 auto 与 manual 互相阻塞。
- **FR-4.5** 自动报告生成时使用触发瞬间用户的 skill.md 快照；用户事后编辑模板不影响已生成报告。
- **FR-4.6** 调度器状态可观测：`GET /reports/auto/status`（API-128，新增，可选轻量）返回本机上次 tick 时间、下次预计触发日、最近 missed 事件；至少在日志可查。

### FR-5：`load_report` 只读工具
- **FR-5.1** 新增内置只读工具 `load_report`：参数 `type ∈ {monthly, annual}`、`period`（`YYYY-MM`/`YYYY` 或 `latest` 或相对 `last_month`/`prev_year`）；返回该用户该 period **最新一份成功报告**的 `content`（Markdown）+ `period`/`generated_at`/`skill_hash`；无报告返回结构化 `not_found`（不抛错）。正文有 `max_content_chars`（默认 8000）预算，超限返回关键指标摘要而非全文，避免挤爆上下文。
- **FR-5.2** 工具在报告生成编排中对 LLM 可用（满足 skill.md「加载上月报告对比」）。
- **FR-5.3** 工具同时注册进星星助手工具目录（`BUILTIN_SPECS` + `chat.catalog` 能力契约 + `INTENT_ROUTES` 意图映射），`GET /chat/capabilities`（API-120）可见，用户聊天可问「对比我上月月报」；规则兜底（LLM 不可用）路径也能选到该工具。
- **FR-5.4** 严格用户隔离：handler 显式收 `user_id`，RLS 兜底，越权返回空/not_found。
- **FR-5.5** 工具结果进入 citations / trace，与现有工具留痕一致。

### FR-6：前端
- **FR-6.1** `/reports` 页面（替换占位）：月报/年报 Tab；按 period 倒序展示卡片，每个 period 默认展示最新 2 份（卡片含 period、生成时间、trigger 徽章 manual/auto、预览片段、状态）；「查看全文」渲染 Markdown；「重新生成」入口。
- **FR-6.2** 模板编辑器页面/抽屉：分别编辑月报、年报 skill.md（文本编辑器，显示默认模板对照，可「恢复默认」），保存带乐观锁提示。
- **FR-6.3** 设置页新增「自动月报 / 自动年报」开关（默认关），说明触发时机。
- **FR-6.4** 报告详情 Markdown 渲染复用 assistant 现有渲染器；不做 `Number()/parseFloat` 计算（零口径）。
- **FR-6.5** 生成中/失败状态有明确 UI 反馈（轮询 job 或列表刷新）。

### FR-7：对比总结能力（由 FR-1 默认模板 + FR-5 工具达成）
- 默认月报模板包含指令：「先调用 `load_report` 加载上月报告，对比本期关键指标变化并总结」；默认年报模板同理加载上年报告。用户可在 skill.md 中自由改写对比视角。

## Non-Functional Requirements
- **NFR-1 隔离**：chat 5 表已有 RLS（报告生成写入其中即继承隔离）；新增 `review.report` / `review.report_template` 启用 RLS 并过 `gate_rls_coverage.py`；跨租户 404，admin 读业务报告 403。报告会话 `kind='report'` 与聊天隔离，`DELETE /chat/conversation` 清空聊天不删除报告。
- **NFR-2 数据可追溯**：报告存 `skill_hash` + 工具调用 trace（tool_id/params_summary/result status/data_as_of），可审计「报告里的数字来自哪次取数」；不要求正文逐字复现。
- **NFR-3 铁律合规**：禁止 float（数字皆工具返回的定点字符串）；domain 层时间注入 Clock；仓储方法显式 `user_id`；错误一律 `ApiError(ErrorCode.X)`；新错误码进 `ErrorCode` 枚举 + API-Catalog §3 + `make api-check`。
- **NFR-4 成本与边界**：单次报告生成有最大工具步数上限（默认 8，独立 `ToolExecutor`，不受聊天单轮 6 次限制）与总超时（默认 120s）；LLM 调用走现有 `chat_llm_call` 留痕与重试/降级；工具结果有字符预算（见 FR-5.1）；自动报告每用户每月/年至多 1 份。
- **NFR-5 幂等**：手动 `Idempotency-Key`；自动按 `(user,type,period,trigger=auto)` 部分唯一索引硬去重 + 先占位再入队；JobQueue 单飞（scope 含 trigger）兜底。
- **NFR-6 降级**：LLM 未配置/失败 → 报告 `failed` + 明确 `what_to_do`（去设置模型或稍后重试），不 500、不写半截正文；工具降级结果透传给 LLM。
- **NFR-7 安全渲染**：报告 Markdown 前端渲染时净化 HTML/脚本（与 assistant 现有清洗一致）；skill.md 是用户本人指令，不注入系统提示词之外的权限提升。
- **NFR-8 性能**：rebuild 与现有 API-083 同量级；报告编排额外目标 ≤ 30s（目标值，非硬门禁）；调度器 tick 轻量（不阻塞 worker 主消费）。
- **NFR-9 可测**：CI 用 `FakeProvider`，不调真实 LLM；提供可注入的 Fake LLM / Fake 工具结果用于报告生成与 load_report 的确定性测试。

## Constraints
- **Technical**：
  - 分层铁律 L1–L5：`stock_contracts`（DTO/端口/枚举/错误码）→ `stock_core` → `stock_platform`/`stock_review` → `stock_delivery`（报告 plan-execute 编排，**不得 import review/api/worker**）→ 顶层 `stock_api`/`stock_worker` 装配。薄表 `review.report`/`review.report_template` 的模型与仓储放 `stock_review`；报告编排通过注入端口写 trace（delivery 可依赖 `stock_platform` 的 `ChatRepository` 写 chat 表，或由顶层适配）；`load_report` handler 在 review 层读薄表→turn→message。
  - **不接 checkpoint**：报告图 `compile(checkpointer=None)`，不复用 `chat_checkpointer`，无暂停/恢复。
  - **chat 表复用的隔离边界**：报告会话 `kind='report'`，唯一约束 `(user_id, kind)`；聊天侧读写/清空/重置一律 `kind='chat'`，报告正文与 trace 因此不受"清空对话"影响。
  - **rebuild 复用方式**：抽取 `build_period(user_id, period, …)` 编排函数，`rebuild_period_job` 与报告 handler 共用，**不得**把 report job 当 rebuild job 传入。
  - 契约先行：先改 API-Catalog §1/§3/§6、`make api-snapshot`、`make api-check`、`make sdk`，再写 router/测试。
  - 新表必须 RLS + bump `SCHEMA_VERSION` + 迁移可 downgrade。
  - `load_report` 必须 `side_effect=="read"`，过 `ToolExecutor` 只读闸门；2026-12-18 起 `TOOL_PLATFORM_ENABLED` 双路径已下线（单一工具链），规则兜底看 `INTENT_ROUTES[Intent.REPORT]`。
  - 调度器不得引入 wall-clock 直接判定（交易日计算用注入 Clock + 日历服务）；但调度 tick 的「现在几点」可由 worker 系统时间（这是基础设施层，非 domain）。
- **Business**：自动报告默认关闭；不补跑历史错过月份；不输出投资建议/目标价/收益预测（沿用 chat 校验词表，报告正文过同一校验器）。
- **Dependencies**：依赖 `hs300_tr` 日线已同步到当日（`make sync-market` 工作日执行 + 部署同步任务），否则最后交易日判定与取数降级；依赖 LLM 供应商配置（`GLM_API_KEY` 等），未配置则自动/手动生成均 `failed` 降级。

## Assumptions
- A1：报告正文采用 **Markdown** 存储与展示，不做原生 PDF（用户可浏览器打印）。— 已与用户确认（生成方式 = LLM 自由生成，隐含 Markdown）。
- A2：「最新 2 份」= 每个 period 内最新 2 份，历史全保留可查。— 已确认。
- A3：`load_report` 报告生成 + 聊天均可用。— 已确认。
- A4：自动触发 = 最后交易日 16:30 后 + 先 rebuild；月报与年报自动都做（默认关）。— 已确认。
- A5：前端 Markdown 渲染复用 assistant 现有能力（若不足则补轻量渲染），不引入重型新依赖。
- A6：报告生成采用**全新 plan-execute 编排**（planner→executor→可一轮 re-plan→compose→validate→persist），复用 LLM provider + ToolExecutor + 内置工具，**不接 checkpoint**，不复用聊天固定图。— 已由用户反馈确认。
- A7：旧设计文档 `2026-10-28-monthly-report.md` 标记 superseded；API-042 移除。
- A8：报告生成的持久化与执行 trace **复用 chat 表**（一条 turn），报告详情的执行过程复用 `GET /chat/turns/{id}/trace` + 前端 `ChatHistory`/`TimelineList`。— 已由用户反馈确认。

## Acceptance Criteria

### AC-1：默认模板与读取回退
- **Type**：`rule`
- **Given**：新用户从未编辑过模板
- **When**：`GET /report-templates/monthly` 与 `/annual`
- **Then**：返回系统默认模板内容（非空、Markdown），且 `is_default=true` / `skill_hash` 等于默认内容哈希
- **Pass Condition**：两类型均返回默认内容；响应不含用户私有数据
- **Evidence**：API 测试 `test_report_templates_default`

### AC-2：模板编辑与乐观锁
- **Type**：`rule`
- **Given**：用户已获取模板当前 `skill_hash`
- **When**：`PUT /report-templates/monthly` 带 `If-Match: <hash>` 提交新内容
- **Then**：保存成功，返回新 `skill_hash`；再次 GET 返回用户内容（`is_default=false`）；若 `If-Match` 过期 → 412/422 冲突，不覆盖
- **Pass Condition**：保存生效且并发冲突被拒；跨用户 GET 看不到他人编辑
- **Evidence**：API 测试 `test_report_template_put_conflict` + 隔离测试

### AC-3：恢复默认
- **Type**：`rule`
- **Given**：用户已自定义模板
- **When**：`POST /report-templates/monthly/revert`
- **Then**：该用户模板重置为系统默认，GET 返回默认内容与默认 `skill_hash`
- **Pass Condition**：恢复后等于默认；不影响其它用户
- **Evidence**：API 测试 `test_report_template_revert`

### AC-4：手动生成报告（异步 + 先 rebuild）
- **Type**：`rule`
- **Given**：用户有当月交易数据，LLM 用 FakeProvider 返回固定 Markdown
- **When**：`POST /reports` `{type:monthly, period:YYYY-MM}` 带幂等键
- **Then**：202 + `report_id`/`job_id`；worker 先 rebuild-period 再走 plan-execute 生成；最终 `GET /reports/{id}` 返回 `status=succeeded`、非空 Markdown `content`、`trigger=manual`、`skill_hash` 非空、`turn_id` 非空、`data_as_of` 为该期**已同步的最新交易日**（≤ 该期最后交易日）；DB 中存在对应 `chat_turn`（assistant 消息=正文）与 `review.report` 薄记录
- **Pass Condition**：端到端生成成功；rebuild 被调用（可从 job 进度/trace 见证）；同幂等键重放返回同一 report_id
- **Evidence**：集成测试 `test_report_manual_generate_e2e`（FakeProvider）

### AC-5：每 period 多份 + 列表最新 2 份
- **Type**：`rule`
- **Given**：用户在 2026-11 手动生成了 5 份月报（不同时间）
- **When**：`GET /reports?type=monthly`
- **Then**：2026-11 分组下只返回最新 2 份（按 generated_at DESC）；`GET /reports?type=monthly&period=2026-11&include_all=true` 返回全部 5 份
- **Pass Condition**：默认列表每组 ≤2 且为最新；include_all 返回全量且仅本人
- **Evidence**：API 测试 `test_reports_list_latest_two_per_period`

### AC-6：报告详情隔离
- **Type**：`rule`
- **Given**：用户 A 的 report_id
- **When**：用户 B 请求 `GET /reports/{id}`；admin 请求同端点
- **Then**：B → 404 `NOT_FOUND`；admin → 403 `ADMIN_CANNOT_READ_TRADES`；均不泄露存在性
- **Pass Condition**：越权状态码正确；chat 表（报告 turn）与 `review.report` 薄表均 RLS 覆盖
- **Evidence**：隔离测试 `test_report_cross_tenant_404_admin_403` + `gate_rls_coverage` 通过

### AC-7：load_report 工具取历史报告
- **Type**：`rule`
- **Given**：用户已有 2026-10 月报成功报告，当前生成 2026-11 月报
- **When**：报告生成编排中 LLM 调用 `load_report(type=monthly, period=2026-10)`（或 `last_month`）
- **Then**：返回 2026-10 最新一份报告的 Markdown 内容与元数据；无报告的 period 返回结构化 not_found 而非异常
- **Pass Condition**：工具读到本人历史报告；越权用户调用读不到他人报告；relative 解析正确
- **Evidence**：工具单测 `test_load_report_tool` + 报告生成集成断言默认模板触发了 load_report

### AC-8：load_report 在聊天可见
- **Type**：`rule`
- **Given**：`TOOL_PLATFORM_ENABLED=true`
- **When**：`GET /chat/capabilities`
- **Then**：响应工具列表含 `load_report`，其 schema/description 正确；用户发「对比我上月月报」时工具被调用且回答引用了报告内容
- **Pass Condition**：capabilities 含该工具；端到端聊天能取到报告
- **Evidence**：API 测试 `test_load_report_in_capabilities` + 聊天集成测试（FakeProvider）

### AC-9：默认模板含对比指令并生效
- **Type**：`rule`
- **Given**：用户未编辑模板，存在上月报告，FakeProvider 按工具结果拼接
- **When**：生成本月月报
- **Then**：生成的报告正文中出现上月报告的对比内容（工具 trace 显示 `load_report` 被调用，且正文包含取自该工具的片段）
- **Pass Condition**：默认模板驱动了对比；工具 trace 含 load_report 调用记录
- **Evidence**：集成测试 `test_default_template_triggers_comparison`

### AC-10：自动月报触发时点与幂等
- **Type**：`rule`
- **Given**：用户开启 `monthly_enabled`；FrozenClock 设在 2026-11 最后交易日 `T` 的 16:30 之后；该期 hs300 bars 已同步
- **When**：调度器 tick 运行（评估上一个已结束 period 2026-11）
- **Then**：为该用户入队一份 `trigger=auto` 的 2026-11 月报生成（先 rebuild）；同一 tick/后续 tick 不重复入队（已存在进行中/成功 auto 报告则跳过）；未开启的用户不入队
- **Pass Condition**：只在最后交易日 + 16:30 后 + 已开启 + 未生成过时触发；幂等去重
- **Evidence**：调度器单测 `test_auto_report_scheduler_trigger_and_dedup`（注入 Clock + FakeCalendar + FakeQueue）

### AC-11：自动报告错过窗口不补跑
- **Type**：`rule`
- **Given**：用户开启月报自动，但 2026-11 最后交易日起 3 个自然日内 bars 始终未同步（日历不含该日），且窗口已跨入 12 月
- **When**：宽限期过后调度器 tick（仍评估 2026-11）
- **Then**：不为 2026-11 生成 auto 报告，记录 `missed_auto_report` 事件；进入后续 period 后不回头补 2026-11
- **Pass Condition**：无补跑；missed 事件可查（日志/状态接口）
- **Evidence**：调度器单测 `test_auto_report_missed_window_no_backfill`

### AC-12：LLM 失败降级
- **Type**：`rule`
- **Given**：LLM provider 返回失败（FakeProvider 配置为 error）
- **When**：生成报告
- **Then**：报告 `status=failed`，`error` 含可读 code + `what_to_do`；不写半截 content；job 终态 failed；不 500
- **Pass Condition**：失败收口干净，用户可见原因
- **Evidence**：集成测试 `test_report_generation_llm_failure_degrades`

### AC-13：报告正文不过校验（无投资建议/脚本）
- **Type**：`rule`
- **Given**：FakeProvider 返回含「买入/目标价」或 `<script>` 的正文
- **When**：生成报告（过校验器）
- **Then**：校验拦截 → 重试一次仍失败则 `failed` 或清洗后落库（与 chat validator 策略一致）；前端渲染时脚本不执行
- **Pass Condition**：违规内容不直接作为成功报告展示
- **Evidence**：单测 `test_report_content_validation`

### AC-17：报告详情可查看执行过程
- **Type**：`rule`
- **Given**：用户有一份 `succeeded` 的报告
- **When**：打开报告详情
- **Then**：页面渲染 Markdown 正文，并展示执行过程时间线（planner 决策、`load_report`/指标等工具调用、LLM 调用），数据来自 `GET /chat/turns/{turn_id}/trace`，复用问答历史详情的 `TimelineList`
- **Pass Condition**：执行过程可见且与该报告 turn 一致；不是空白/占位；report turn 的 event **不参与** `chat_turn_event` 的 180 天 TTL 清理（随报告长期保留）
- **Evidence**：前端手工验收 + 组件测试断言渲染 `TimelineList`

### AC-18：报告 turn 不混入问答历史
- **Type**：`rule`
- **Given**：用户生成了一份报告（产生一条 `kind='report'` 会话与 turn）
- **When**：用户请求 `GET /chat/conversation`（单会话，返回 messages）
- **Then**：返回的 messages 不含任何 report turn；报告仅在 `/reports` 可见
- **Pass Condition**：聊天会话只含 `kind='chat'` 的 turn；报告与聊天互不可见
- **Evidence**：API 测试 `test_report_turn_excluded_from_chat_conversation` + 前端手工验收

### AC-19：清空对话不删除报告
- **Type**：`rule`
- **Given**：用户已有一份 `succeeded` 报告
- **When**：用户调用 `DELETE /chat/conversation`（清空对话，API-115）
- **Then**：报告正文（`chat_message`）、trace（`chat_tool_call`/`chat_turn_event`）、`review.report` 记录均保留；`GET /reports/{id}` 仍返回正文；`GET /chat/conversation` 不含 report turn
- **Pass Condition**：清空聊天后报告可读、trace 可查、无 dangling
- **Evidence**：API 测试 `test_clear_chat_keeps_reports`

### AC-14：前端报告页与模板编辑器可用
- **Type**：`rubric`
- **Dimension**：前端报告功能完整度与可用性
- **Scale**：1-5
- **Anchors**：1 = 仍为占位页，无真实功能；3 = 列表+详情可用但缺模板编辑/自动开关；5 = 月报/年报 Tab、每 period 最新 2 份卡片、Markdown 详情渲染、重新生成、模板编辑器（含恢复默认与乐观锁冲突提示）、自动开关设置，全部联通且移动端可用
- **Pass Threshold**：>= 4
- **Evidence**：前端手工验收 + `tsc` 通过 + 页面组件测试

### AC-15：分层与契约门禁
- **Type**：`rule`
- **Given**：实现完成
- **When**：`make typecheck`（含 import-linter L1–L5）、`make api-check`、`make api-snapshot` 后 diff 干净、`make sdk`、`make lint`
- **Then**：全部通过；delivery 不 import review/api/worker；新错误码在枚举 + API-Catalog §3；新表在 RLS gate 清单
- **Pass Condition**：门禁全绿，无临时放宽
- **Evidence**：CI 门禁输出

### AC-16：默认模板质量
- **Type**：`rubric`
- **Dimension**：默认月报/年报 skill.md 的可用性
- **Scale**：1-5
- **Anchors**：1 = 模板为空或无对比指令；3 = 有基本结构但对比视角单一/指令模糊；5 = 结构清晰（概览→收益→回合→行为→对比→总结→口径脚注），明确指示调用 load_report 取上期对比，数字口径说明清楚，用户稍改即可用
- **Pass Threshold**：>= 4
- **Evidence**：人工评审默认模板文本 + 生成样例报告

## Open Questions
- [x] 生成方式：LLM 自由生成（已确认，废弃旧确定性模板）。
- [x] 最新 2 份语义：每 period 内最新 2 份（已确认）。
- [x] load_report 范围：报告生成 + 聊天均可用（已确认）。
- [x] 自动触发时点：最后交易日 16:30 后 + 先 rebuild，月报/年报都做默认关（已确认）。
- [x] 编排与持久化（用户反馈确认）：plan-execute 新编排、不做 checkpoint、复用 chat 表、详情展示执行过程（等同问答历史详情）。
- [x] Q1（已定）：最大工具步数 = 8、总超时 = 120s（独立 ToolExecutor，settings 可配）。
- [x] Q2（已定）：调度 tick = 15min、宽限期 = 3 个自然日（可跨月）、触发时间 = 16:30。
- [x] Q3（已定）：API-042 直接从 §1/§4 详情/§6/§13 移除并同步 sdk；跨租户复用 `NOT_FOUND`，仅"存在但未完成"用 `REPORT_NOT_READY`（不新增 `REPORT_NOT_FOUND`）。
