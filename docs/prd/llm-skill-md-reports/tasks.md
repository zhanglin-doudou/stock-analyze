# LLM 驱动的可定制报告 - Implementation Plan

> 依赖本 spec：[spec.md](./spec.md)。实现顺序遵循「契约先行 → 模型/迁移 → 端口 → 工具 → 编排 → worker → API → 调度 → 前端 → 测试 → 文档」。每项至少一条 TR（`rule` 或 `rubric`），实现者自验并记录证据；独立 Review 复验。

## Task 1：契约先行 — 修订 API-Catalog / 错误码 / OpenAPI / SDK
- **Status**: `completed`
- **Completion Evidence**:
  - TR-1.1 ✅ `make api-check` 通过（§1 126 API-ID / §6 126 验收；错误码 §3=CATALOG=69；契约元数据违规 0）；API-042 已从 §1/§4/§6/§8 移除；API-125~128 已在 §1/§2.7/§6 登记。`make api-snapshot` 重生成无漂移（路由未落地，operationId 快照随 Task 5/10 落地，Task 14 复核）。
  - TR-1.2 ✅ 新增 `REPORT_TEMPLATE_CONFLICT`(412) 已同步 `errors.py` 枚举+CATALOG + API-Catalog §3；`SEED_ERROR_COUNT` 66→67 且 `test_errors.py` 同步；`make api-check` 报「§3 缺于 CATALOG 0 / CATALOG 多于 §3 0」。
  - TR-1.3 ✅ `make sdk` 成功、无 diff（端点路由未落地，类型增量随 Task 5/10）。
  - 附带：`scripts/ci/gate_endpoint_coverage.py` `EXPECTED_ALL_ENDPOINTS` 123→126（移除 API-042、新增 API-125~128）。
- **Priority**: high
- **Depends On**: None
- **Description**:
  - 修订 `docs/architecture/v2/API-Catalog.md`：API-039（POST /reports，入参 type/period，异步 202）、API-040（GET /reports，type 必填，默认每 period 最新 2 份，`include_all`、`limit`）、API-041（GET /reports/{id}，含 markdown content、`turn_id`）重新定义；**移除 API-042**（HTML/PDF 下载），同步更新 §1 行（L99）、§4 API-039 详情段（L465）、§6 验收矩阵（L963）、§13 D2（L1104）的下载验收；grep 前端 `reports/.*download` 清残留。
  - 新增端点登记：API-125 `GET /report-templates/{type}`、API-126 `PUT /report-templates/{type}`、API-127 `POST /report-templates/{type}/revert`、API-128 `GET /reports/auto/status`。
  - §3 错误码表新增：`REPORT_TEMPLATE_CONFLICT`（412）、`REPORT_NOT_READY`（409）；跨租户复用 `NOT_FOUND`，**不新增** `REPORT_NOT_FOUND`；`AUTO_REPORT_MISSED` 为 info 事件（非 ErrorCode）；同步 `stock_contracts/errors.py` 的 `ErrorCode` 枚举。
  - `make api-snapshot` → 检查 `contracts/openapi.json` diff；`make api-check`；`make sdk`。
- **Acceptance Criteria Addressed**: AC-15
- **Test Requirements**:
  - `rule` TR-1.1: `make api-check` 通过；`contracts/openapi.json` 含 API-125~128 的 operation_id，不含 API-042；证据：命令输出。
  - `rule` TR-1.2: 新增 ErrorCode 全部在 API-Catalog §3 收录且 `make api-check` 无遗漏报警；证据：grep + 命令输出。
  - `rule` TR-1.3: `make sdk` 成功，前端生成类型含新端点；证据：sdk diff。
- **Notes**: 先不动 router 实现；本任务只锁定契约。operation_id 必填且与目录一致。

## Task 2：数据模型与迁移 — review.report + review.report_template + RLS
- **Status**: `completed`
- **Completion Evidence**:
  - TR-2.1 ✅ `STOCK_DB_PORT=5433 uv run alembic upgrade head` 升级到 `0029 (head)`，`downgrade -1` 回 `0028` 再 upgrade 成功；`make migrate-check` → `No new upgrade operations detected`（模型/迁移无漂移）。
  - TR-2.2 ✅ `make gate-rls`：review `14/14`（原 11/11，+3）；`backend/tests/integration/test_report_rls.py::test_report_tables_are_tenant_isolated` 通过（另一租户与无上下文均 0 行）。
  - TR-2.3 ✅ 仓储方法全部显式收 `user_id`；`uv run mypy backend/packages/review backend/packages/platform` → `Success: no issues found in 121 source files`。
  - TR-2.4 ✅（Task 10 补证）`tests/api/test_api_039_041_reports.py::test_report_turn_excluded_from_chat_and_survives_clear`：报告 turn 不出现在 `GET /chat/conversation` 的 messages。
  - TR-2.5 ✅（Task 10 补证）同上用例：`DELETE /chat/conversation` 后 `GET /reports/{id}` 正文仍可读（清空对话不删报告正文/trace/薄记录）。
  - TR-2.6 ✅ `test_report_rls.py::test_chat_and_report_conversations_coexist`（同用户 chat/report 并存，重复 `(user_id,kind)` 抛 IntegrityError）+ `test_auto_report_partial_unique_dedup`（auto 未 failed 去重、failed 可再生成）。
  - 附带：`backend/tests/conftest.py` `_REVIEW_TABLES` 增 3 表；`docs/DATABASE.md` 增迁移 0029 条目。
- **Priority**: high
- **Depends On**: None
- **Description**:
  - 新增迁移 `backend/migrations/versions/0029_report.py`：建**薄元数据表** `review.report`（`report_id` PK / `user_id` / `conversation_id` / `turn_id` 引用 `chat_turn` / `type` / `period` / `trigger` / `status` / `skill_hash` / `skill_content` / `data_as_of` / `error` / `created_at` / `started_at` / `finished_at`）与 `review.report_template`（`user_id`+`type` 唯一 / `skill_hash` / `content` / `updated_at` / `is_default`），以及调度事件表 `review.report_schedule_event`（`id` / `user_id` / `type` / `period` / `event ∈ {enqueued,missed}` / `reason` / `created_at`，承载 FR-4.6 missed 可见性）；索引 `(user_id, type, period, created_at DESC)`、`(user_id, turn_id)` 唯一（`turn_id` 非空时的部分唯一索引）。**部分唯一索引 `(user_id,type,period) where trigger='auto' and status<>'failed'` 做自动报告硬去重**。**报告正文 Markdown 存于该 turn 的 assistant `chat_message`，执行 trace 存于 `chat_tool_call`/`chat_llm_call`/`chat_turn_event`（复用既有 chat 表，不新建内容表）**。
  - 同迁移为 `chat_conversation` 新增 `kind text not null default 'chat'`，并把唯一约束 `uq_chat_conversation_user` 由 `(user_id)` 改为 `(user_id, kind)`（drop/recreate）；`ChatRepository` 的 `get_or_create_conversation`/`get_conversation`/`delete_conversation`/`reset_conversation`/`increment_turn_count` 全部按 `kind='chat'` 限定，报告会话不参与问答历史读取、**"清空对话"不删除报告正文与 trace**（AC-18/AC-19）。
  - 三张 review 表启用 RLS `tenant_isolation`；授权 `stock_app` DML / `stock_backup` SELECT；加入 `gate_rls_coverage.py` 期望表清单（chat 5 表已在清单内，报告 turn 写入即继承隔离）。
  - bump `stock_api/version.py::SCHEMA_VERSION`；迁移可完整 downgrade；更新 `docs/DATABASE.md` 表清单。
  - ORM 模型与读/写仓储放 `stock_review`（`schema="review"`），仓储方法全部显式 `user_id`。
- **Acceptance Criteria Addressed**: AC-6, AC-15, AC-18, AC-19
- **Test Requirements**:
  - `rule` TR-2.1: 新迁移 upgrade/downgrade 在 Docker 开发库（5433）成功；证据：`make db-up && STOCK_DB_PORT=5433 uv run alembic upgrade head && downgrade -1`。
  - `rule` TR-2.2: `gate_rls_coverage.py` 通过（表数 +3）；跨租户 select 0 行；证据：`make gate-rls` 或对应测试。
  - `rule` TR-2.3: 仓储方法签名显式 `user_id`，无隐式 context；证据：代码审查 + mypy。
  - `rule` TR-2.4: 报告 turn 不出现在 `GET /chat/conversation` 的 messages（AC-18）；证据：API 测试 `test_report_turn_excluded_from_chat_conversation`。
  - `rule` TR-2.5: `DELETE /chat/conversation` 后报告正文/trace/薄记录仍可读（AC-19）；证据：API 测试 `test_clear_chat_keeps_reports`。
  - `rule` TR-2.6: `(user_id, kind)` 唯一约束生效，且报告会话与聊天会话可共存；证据：迁移 + 单测。
- **Notes**: 薄表无正文列（正文在 `chat_message.content`）但存 `skill_content` 快照；枚举（type/trigger/status）用 `text` + 应用层校验（不建 Enum 列）；`chat_conversation` 新增 `kind` 且唯一约束改 `(user_id, kind)`，聊天侧读写/清空一律 `kind='chat'`（AC-18/AC-19）。

## Task 3：contracts DTO / 端口 / 工具契约 / 错误码
- **Status**: `completed`
- **Completion Evidence**:
  - TR-3.1 ✅ `uv run mypy backend/packages/contracts backend/packages/review` → `Success: no issues found in 98 source files`；`uv run lint-imports` 5 条分层规则全部 `KEPT`（`stock_contracts` 仍零依赖）。
  - TR-3.2 ✅ `load_report` 契约已入 `TOOL_CONTRACTS`；`backend/tests/unit/contracts`（14 意图/13 能力/12 工具契约，当时口径；现为 13 个内置 / 11 个启用）与 `test_chat_capabilities.py`（`GET /chat/capabilities` 返回 12 个工具、契约完整）全绿：`103 passed`。
  - 附带：新增 `stock_contracts/reports.py`（`ReportCreateIn`/`ReportListItem`/`ReportOut`/`ReportTemplateOut` + `ReportStore` 端口 + 类型/触发/状态常量）；`Intent.REPORT`、`ToolName.LOAD_REPORT`、`report` domain、`reports.read` capability 已登记；`load_report` 的 `ToolSpec` 已在 `BUILTIN_SPECS` 预注册（handler 属 Task 6），以保持「spec 集合 == TOOL_CONTRACTS」不变量。
- **Priority**: high
- **Depends On**: Task 2
- **Description**:
  - `stock_contracts` 新增报告 DTO：`ReportOut`/`ReportListItem`/`ReportTemplateOut`/`ReportCreateIn` 等（纯数据类，零依赖）。
  - 定义 `ReportStore` 端口协议（delivery 用，薄表读写）：`create_pending / bind_turn(turn_id) / mark_running / mark_succeeded / mark_failed(error) / get_for_user / list_latest_per_period(limit=2) / list_all_for_period / get_latest_succeeded_for_period`（最后一个供 `load_report`）。**正文与 trace 不经过此端口**，由注入的 `ChatRepository`（stock_platform）写 chat 表。
  - `load_report` 工具的 Data Contract 写入 `stock_contracts/chat/catalog.py`（intent/capability/constraints + 工具参数 schema），并在能力发现分组中归属（建议新增 `report` domain 或归入 `advice`/`data`，实现期定）。
  - 确认 Task 1 新增 ErrorCode 已在枚举导出。
- **Acceptance Criteria Addressed**: AC-15
- **Test Requirements**:
  - `rule` TR-3.1: `stock_contracts` 不引入新依赖（仍零依赖）；`make typecheck`（mypy + import-linter）通过；证据：命令输出。
  - `rule` TR-3.2: catalog 中 load_report 的契约可被能力发现渲染（schema 合法）；证据：catalog 单测。
- **Notes**: 端口放 contracts 使 delivery 与 review 解耦；顶层（worker/api）实现端口注入。

## Task 4：默认 skill.md 模板 + 加载器
- **Status**: `completed`
- **Completion Evidence**:
  - TR-4.1 ✅ 新增 `config/report_templates/monthly.md` 与 `annual.md`（结构：概览→收益→回合→行为→对比→总结→口径脚注；含 `load_report` 对比指令 `last_month`/`prev_year`）；加载器 `stock_platform/report_templates.py`（`compute_skill_hash` sha256、`load_default_template(s)`，缺失/为空/未知类型 fail-fast）。`backend/tests/unit/platform/test_report_templates.py` 6 测通过（文件非空、含 `load_report`、hash 稳定、缺失/为空/未知类型报错）。
  - TR-4.2 ⏳ 待人工 rubric（scale 1-5，threshold ≥4）：需人工评审样例生成报告，AI 不代签。
  - 2026-12-15 增量：默认模板按「取数指令区 / 写作规范区」显式分区（`<!-- report-skill:call-instructions:* -->` / `<!-- report-skill:writing-rules:* -->`）；写作区禁止工具名、字段路径、snake_case / 点号标识与反引号取值字段，新增中文括号口径与「全历史最大回撤修复 399 天」等正确示例；`COMPOSE_SYSTEM` 增加第 6 条硬约束并升 `report.compose.v2`；`test_report_templates.py` 改为分区扫描（9 测）并新增 `test_compose_prompt_forbids_internal_identifiers`。
- **Priority**: high
- **Depends On**: None
- **Description**:
  - 新增 `config/report_templates/monthly.md` 与 `annual.md`：结构清晰（概览→收益→回合→行为→对比→总结→口径脚注），明确指示「调用 load_report 加载上期报告对比」，数字口径说明。
  - 实现默认模板加载器（读文件 + 计算 `skill_hash`=sha256(content)），供模板 API 回退与生成时快照使用；缺失文件 → fail-fast 启动期报错（不静默空模板）。
- **Acceptance Criteria Addressed**: AC-1, AC-9, AC-16
- **Test Requirements**:
  - `rule` TR-4.1: 两默认模板文件非空且含 `load_report` 字样；加载器返回内容与 hash 稳定；证据：单测。
  - `rubric` TR-4.2: 默认模板质量（对应 AC-16）；scale 1-5；anchors 1=空/无对比,3=基本但模糊,5=结构清晰对比明确口径清楚；threshold ≥4；证据：人工评审样例生成报告。
- **Notes**: 模板文本由 AI 起草，最终质量需人工拍板（AC-16 是 rubric，人保留签字权）。

## Task 5：模板 CRUD API（GET/PUT/revert，乐观锁，默认回退）
- **Status**: `completed`
- **Completion Evidence**:
  - TR-5.1 ✅ `stock_api/routers/report_templates.py`（API-125/126/127，`StrictQueryRoute` + `operation_id`）；未编辑 GET 返回默认 `is_default=true`，PUT 后 `is_default=false` 且内容生效。`backend/tests/api/test_api_125_127_report_templates.py` 8 测全绿。
  - TR-5.2 ✅ 过期 `If-Match` → 412 `REPORT_TEMPLATE_CONFLICT` 且不覆盖（`test_report_template_put_and_conflict`）；缺头/空白/超长 → 422（`test_report_template_put_validation`）；revert 恢复默认且重复 200（`test_report_template_revert`）。
  - TR-5.3 ✅ 跨用户隔离（`test_report_template_isolated_between_users`）；admin GET → 403 `ADMIN_CANNOT_READ_TRADES`（`test_report_template_admin_forbidden`）。
  - 附带：`skill_hash` 采用 API-Catalog 约定的 `sha256:<hex>`（71 字符），`review.report`/`report_template.skill_hash` 列宽 `String(64)→String(80)`（迁移 0029 已重新 upgrade）；`make api-snapshot` 后 `make api-check` 通过（已实现 97/126，后续期次未实现含 API-039~041/128）；`make sdk` 已同步；mypy 167 files OK、import-linter 5 KEPT。
- **Priority**: high
- **Depends On**: Task 2, Task 3, Task 4
- **Description**:
  - `stock_api/routers/report_templates.py`：API-125 GET（用户副本 or 默认，回 `is_default`/`skill_hash`）、API-126 PUT（`If-Match: skill_hash` 乐观锁，冲突 → 412 `REPORT_TEMPLATE_CONFLICT`，超长 → 422）、API-127 revert（重置为默认）。
  - 模板仓储（review）：upsert 用户副本 / 读取 / 重置；RLS 隔离。
  - 注册 router，过 `StrictQueryRoute`，schema 加 `operation_id`。
- **Acceptance Criteria Addressed**: AC-1, AC-2, AC-3
- **Test Requirements**:
  - `rule` TR-5.1: 未编辑 GET 返回默认且 `is_default=true`；PUT 后 `is_default=false` 且内容生效；证据：API 测试。
  - `rule` TR-5.2: `If-Match` 过期 → 412，不覆盖；revert 后回到默认；证据：API 测试 `test_report_template_put_conflict`。
  - `rule` TR-5.3: 跨用户 GET 看不到他人编辑；admin 读业务 → 403；证据：隔离测试。

## Task 6：load_report 只读工具
- **Status**: `completed`
- **Completion Evidence**:
  - TR-6.1 ✅ handler `stock_review/application/chat/reports.py`：`get_latest_succeeded_for_period` → `assistant_message_for_turn` 取正文；返回 `found/type/period/generated_at/skill_hash/turn_id/content/truncated`。DB 集成测试 `tests/integration/test_load_report_tool.py` 2 测通过（命中/未命中 + 非法期间）。
  - TR-6.2 ✅ 双路径：`facade.invoke` 接 `LOAD_REPORT`（tool platform）；legacy `runtime._tools_for` 加 `Intent.REPORT → LOAD_REPORT`；`understanding._FIXED` 加「月报/年报/复盘报告/上期报告/上月报告/去年报告/报告对比」→ REPORT；`tools/planner.INTENT_ROUTES` 加 `reports.read`。`tests/unit/delivery/chat` 69 测通过。
  - TR-6.3 ✅ 无报告/正文缺失返回结构化 `found=false`（`not_found`/`content_missing`），不抛异常；期间非法 `invalid_period`；超 `REPORT_LOAD_MAX_CONTENT_CHARS`（默认 8000）截断并标记 `truncated`。
  - TR-6.4 ✅ 仓储与读取全部显式传 `user_id`（`ReportRepository`、`ChatRepository.assistant_message_for_turn`）；跨用户不可见。
  - TR-6.5 ✅ 工具结果带 citation（`GET /api/v1/reports/{id}` + 期间）与 `data_as_of`；trace 由既有 ToolExecutor `record_tool_call` 留痕。`mypy` 153 files OK、import-linter 5 KEPT。
- **Priority**: high
- **Depends On**: Task 2, Task 3
- **Description**:
  - 在 `stock_review/application/chat/provider.py` 的 `BUILTIN_SPECS` 注册 `load_report`（`side_effect="read"`，参数 type/period，period 支持 `YYYY-MM`/`YYYY`/`latest`/`last_month`/`prev_year`）。
  - handler：显式 `user_id`，调 report 仓储取该 period 最新成功报告的 `turn_id` → 读该 turn 的 assistant `chat_message` 拿 `content`，返回结构化结果（content/period/generated_at/skill_hash/turn_id）；无报告 → `not_found`（不抛异常）；relative 解析用注入 Clock。
  - ~~`TOOL_PLATFORM_ENABLED=false` 的 legacy 路径（`ToolName`/`_tools_for`）同步补登记~~（2026-12-18：双路径已下线，legacy 登记不再需要）；新增 Intent（如 `REPORT`）+ `chat/tools/planner.py INTENT_ROUTES` 映射 + `stock_contracts/chat/catalog.py` capability，保证规则兜底（LLM 不可用）也能选到该工具（AC-8）。
  - 补 citations / trace 留痕。
- **Acceptance Criteria Addressed**: AC-7, AC-8
- **Test Requirements**:
  - `rule` TR-6.1: handler 取本人最新报告正确；越权用户取他人 report 不返回；relative period 解析正确；证据：工具单测 `test_load_report_tool`。
  - `rule` TR-6.2: 无报告返回 not_found 结构而非异常；证据：单测。
  - `rule` TR-6.3: `GET /chat/capabilities`（API-120）含 `load_report`；双路径（flag true/false）都能选到该工具；证据：API 测试 + 单测。
  - `rule` TR-6.4: LLM 不可用走规则兜底时仍能路由到 `load_report`；证据：planner 单测。
  - `rule` TR-6.5: 正文超 `max_content_chars` 时返回摘要而非全文，不超预算；证据：单测。

## Task 7：交易日历纯函数 — 最后一个交易日
- **Status**: `completed`
- **Completion Evidence**:
  - TR-7.1 ✅ `stock_core/trading_calendar.py` 新增 `last_trading_day_of_month` / `last_trading_day_of_year`（零 I/O、零 wall-clock）；`tests/unit/core/test_trading_calendar.py` 覆盖月末非交易日（1/31 周六 → 1/30）、闰年 2 月（2024-02-29）、跨年。
  - TR-7.2 ✅ 空日历 / 该月该年无数据返回 `None`（`test_empty_or_missing_period_returns_none`）。
  - 门禁：`make test-core` → 601 passed，总覆盖率 100.00%（新文件 8 行 100%）。
- **Priority**: medium
- **Depends On**: None
- **Description**:
  - 新增纯函数（`stock_core` 或 review application）：`last_trading_day_of_month(calendar, year, month) -> date | None`、`last_trading_day_of_year(calendar, year) -> date | None`，输入为排序后的交易日集合（与 `_load_trading_calendar` 同源），返回该月/年 ≤ 月末的最大交易日；空 → None。
  - 不碰 wall-clock（calendar 与判定日期由调用方注入 Clock）。
- **Acceptance Criteria Addressed**: AC-10, AC-11
- **Test Requirements**:
  - `rule` TR-7.1: 给定 fixtures 日历，函数返回正确最后交易日（含月末非交易日、闰年 2 月）；证据：单测（FrozenClock 无关，纯函数）。
  - `rule` TR-7.2: 空日历 / 该月无数据 → None；证据：单测。

## Task 8：报告生成编排 ReportGenerator（delivery）
- **Status**: `completed`
- **Completion Evidence**:
  - TR-8.1 ✅ FakeProvider 端到端生成 `succeeded`、content 非空；`skill_hash` 由上层 `ReportRequest` 传入并随薄表写入（Task9 落库），trace 经注入端口写入（`_FakeChat` 断言 tool/llm/event 记录）；真实 DB 落库在 Task9/Task14 复核。
  - TR-8.2 ✅ `test_default_template_triggers_comparison`：默认模板含 `load_report`，规划执行后 trace 含 `load_report`，正文含「与上期相比」对比片段。
  - TR-8.3 ✅ `test_report_generation_llm_failure_degrades`（LLM 失败 → failed + 可读 error + 无 assistant 正文）与 `test_report_content_validation`（违规「建议买入」被校验拦截，重试 1 次后 failed）；`uv run pytest tests/unit/delivery/reports -q` → 3 passed。
  - TR-8.4 ✅ `uv run lint-imports` → 5 contracts KEPT（delivery 未依赖 review/api/worker）；`uv run mypy packages/delivery/src/stock_delivery/reports` → Success。
  - 附带：新增 `stock_delivery/reports/{generator,state,prompts,ports}.py`；settings 增 `REPORT_GENERATE_MAX_TOOL_CALLS=8` / `REPORT_GENERATE_TIMEOUT_SECONDS=120`；独立 `ToolExecutor`（8 次）+ 总超时 `asyncio.timeout`；`load_report` 由工具目录自然参与规划。
- **Priority**: high
- **Depends On**: Task 3, Task 6
- **Description**:
  - 新建 `stock_delivery/reports/`：`ReportGenerator` 以 **plan-execute 模式** 自建 LangGraph 图，`compile(checkpointer=None)`（**不接 checkpoint**，无暂停/恢复）。节点：
    1. `plan`：LLM 读渲染后的 skill.md（注入 period/type/可用工具说明/口径约束）+ 生成指令，输出结构化工具调用计划；
    2. `execute`：按计划经 `ToolExecutor` 执行只读工具（含 `load_report`），收集结果；
    3. 可一轮 `replan`（结果不足时）；
    4. `compose`：基于 skill.md + 工具结果生成 Markdown 正文；
    5. `validate`：过现有内容校验器（禁投资建议/脚本，与 chat validator 同策略），失败重试一次仍败 → 降级；
    6. `persist`：通过注入的 `ChatRepository`（stock_platform，delivery 可依赖）写一条 `chat_turn`（用户消息=指令、assistant 消息=正文，`record_tool_call`/llm_call/event 留痕），并写 `review.report` 薄元数据（`ReportStore` 端口）。
  - plan 输出结构化计划 `[{tool, params, rationale}]`，复用 `ToolRegistry.snapshot()`/能力目录向 LLM 描述可用工具（含 `load_report`）；replan 触发：compose 前判定取数不足（工具 `not_found` 或 LLM 自报），最多一轮。
  - 有界：最大工具步数 = 8、总超时 = 120s（settings 可配，回应 spec Q1）；使用**独立** `ToolExecutor`，不沿用聊天默认 6 次上限。
  - 复用 `LlmProviderFactory`（按用户 llm 偏好解析）+ `ToolExecutor` + 内置工具；**不** import review/api/worker；`ChatRepository`、`ReportStore` 端口、tool registry/executor、LLM provider、Clock 均由构造注入。
  - 生成时对 skill.md 快照（`skill_content` + `skill_hash`）写入薄表；工具 trace 落 chat 表；`chat_turn.status` 映射 `running/failed/ok`（报告状态以薄表为准）。
  - 提供 Fake LLM / Fake 工具结果注入点，CI 可确定性测试。
- **Acceptance Criteria Addressed**: AC-4, AC-9, AC-12, AC-13
- **Test Requirements**:
  - `rule` TR-8.1: FakeProvider 场景下端到端生成 succeeded，content 非空，skill_hash 与 trace 落库；证据：集成测试。
  - `rule` TR-8.2: 默认模板驱动 load_report 调用（trace 含该工具）且正文含对比片段；证据：`test_default_template_triggers_comparison`。
  - `rule` TR-8.3: LLM 失败 → failed + 可读 error，无半截 content；违规正文被校验拦截；证据：`test_report_generation_llm_failure_degrades`、`test_report_content_validation`。
  - `rule` TR-8.4: delivery 不 import review/api/worker（import-linter 通过）；证据：`make typecheck`。
- **Notes**: 阈值（步数/超时）实现期定值并写成 settings，回应 spec Q1。

## Task 9：worker report_generate handler（rebuild 前置 + 装配）
- **Status**: `completed`
- **Completion Evidence**:
  - TR-9.1 ✅ `tests/integration/test_report_generate_job.py::test_report_generate_runs_build_then_succeeds`：Fake `build_period` 被调用一次（`period=2026-05`），FakeProvider 端到端 succeeded，正文写入 assistant `chat_message`，`review.report.turn_id` 非空。
  - TR-9.2 ✅ `test_report_generate_single_flight`（同 scope 同参复用、异参 409 `JOB_ALREADY_RUNNING`）；`test_report_generate_cancelled_marks_failed`（取消 → report/job 双 failed，无 turn）；`test_report_generate_llm_failure_is_retryable_up_to_three`（`max_attempts=3`，`fail_or_retry` 逐次到终态 failed）。
  - TR-9.3 ✅ 成功用例经 `GET /jobs/{job_id}`（API-062）断言 `result_ref=report_id` 且 `status=succeeded`。
  - 附带：抽取 `stock_review/application/report_build.py::build_period`（`rebuild_period_job` 与 report handler 共用，避免把 report job 当 rebuild job）；worker handler 签名升级为 `(queue, session, job, clock, services)`，`WorkerServices`（settings/market_data/sector_data/llm/llm_factory）懒装配；复用既有 `JobType.REPORT_GENERATE`；单飞 scope `{user_id}:report:{type}:{period}:{trigger}`。
  - 验证：`STOCK_DB_PORT=5433 uv run pytest tests/integration/test_report_generate_job.py -q` → 4 passed；`tests/unit/platform/test_worker_runner.py` → 5 passed；`uv run mypy packages/{review,delivery}/src services/worker/src` Success；`uv run lint-imports` 5 KEPT；ruff check/format 通过。
- **Priority**: high
- **Depends On**: Task 8, Task 2
- **Description**:
  - `stock_worker` 新增/扩展 handler：`report_generate`。流程：领 job → 先调抽取的 `build_period(user_id, period, …)`（新增编排函数，`rebuild_period_job` 与 report handler 共用；**不得**把 report job 当 rebuild job 传入）→ 构造 `ReportGenerator`（注入：`ReportStore` 实现=review 仓储、`ChatRepository`=写 chat 表 trace、tool registry/executor、LLM provider、Clock）→ `generate` → 落库 → 心跳/进度/取消/重试（max 3）。
  - `JobType.REPORT_GENERATE` 注册；单飞 scope `{user_id}:report:{type}:{period}:{trigger}`（含 trigger，避免 auto/manual 互挡）；`result_ref=report_id`。
  - worker 装配 report 仓储端口实现（顶层可 import review）。
- **Acceptance Criteria Addressed**: AC-4, AC-12
- **Test Requirements**:
  - `rule` TR-9.1: 手动触发生成时 rebuild 被调用（可观测/可断言），最终报告 succeeded；证据：集成测试（Fake rebuild + FakeProvider）。
  - `rule` TR-9.2: 同 scope 并发 → 单飞（409 或复用）；取消 → failed 无成功文件；重试 ≤3；证据：worker 集成测试。
  - `rule` TR-9.3: `GET /jobs/{id}`（API-062）`result_ref=report_id` 且终态正确；证据：API 测试。

## Task 10：报告 API（生成 / 列表 / 详情，移除 042）
- **Status**: `completed`
- **Completion Evidence**:
  - TR-10.1 ✅ `tests/api/test_api_039_041_reports.py::test_create_report_accepted_and_idempotent`（202 + `report_id/job_id` + `Location`；同 `Idempotency-Key` 重放同一 `report_id/job_id` 且 `Idempotency-Replayed`）；`test_create_report_validation`（monthly/annual period 不匹配、缺幂等键 → 422）；`test_create_report_admin_forbidden`（403 `ADMIN_CANNOT_READ_TRADES`）；`test_get_report_cross_tenant_not_found`（跨租户 404 `NOT_FOUND`）。
  - TR-10.2 ✅ `test_list_reports_latest_two_per_period`：默认每 period 最新 2 份、period DESC；`include_all=true` 缺 period → 422。
  - TR-10.3 ✅ `test_report_detail_content_and_not_ready`：详情含 Markdown 正文 + `turn_id` + `data_as_of`；pending 无正文 → 409 `REPORT_NOT_READY`；列表 `preview` 取正文前 200 字。
  - TR-2.4 / TR-2.5 ✅ `test_report_turn_excluded_from_chat_and_survives_clear`：报告 turn 不出现在 `GET /chat/conversation`；`DELETE /chat/conversation` 后报告正文仍可读。
  - TR-10.4 ✅ `stock_api/routers/reports.py` 仅 API-039~041；全仓无 API-042 路由与前端 `/reports/{id}/download` 引用（grep 仅剩“已移除”说明与历史文档）。
  - 附带：`ReportRepository.list_reports` 返回 `turn_id`；`openapi_meta` 增 `createReport/listReports/getReport` 元数据与示例；契约测试计数 94→100 / 84→90（补上 Task5 已实现的三条模板端点）；`make api-check` 100/126 实现、`make sdk` 已同步。
  - 验证：`STOCK_DB_PORT=5433 uv run pytest tests/api/test_api_039_041_reports.py -q` → 7 passed；`tests/contract/test_openapi_contract.py` 20 passed；`make api-check`/`make sdk` 通过；mypy 118 files Success；import-linter 5 KEPT。
- **Priority**: high
- **Depends On**: Task 9, Task 2, Task 1
- **Description**:
  - `stock_api/routers/reports.py`：API-039 `POST /reports`（type/period，幂等键，202+report_id/job_id，入队 report_generate）；API-040 `GET /reports?type=&period?&include_all=&limit=`（默认每 period 最新 2 份，按 period DESC 分组，默认取最近 N 个 period 防无界）；API-041 `GET /reports/{id}`（元数据 + content（取自 turn assistant 消息）+ `turn_id` + `data_as_of`（该期已同步最新交易日，≤期末最后交易日），供前端拉 trace）。
  - 确认 API-042 路由不存在；前端无残留引用。
  - 跨租户 404 / admin 403；错误码走枚举。
- **Acceptance Criteria Addressed**: AC-4, AC-5, AC-6
- **Test Requirements**:
  - `rule` TR-10.1: POST 返回 202 + ids；同幂等键重放同 report_id；证据：API 测试。
  - `rule` TR-10.2: 列表默认每组 ≤2 且最新，`include_all` 返回全量；证据：`test_reports_list_latest_two_per_period`。
  - `rule` TR-10.3: 详情跨租户 404、admin 403；证据：隔离测试。
  - `rule` TR-10.4: 全仓无 API-042 路由与前端引用；证据：grep + tsc。

## Task 11：自动报告调度器 + 偏好组 report_auto + 状态接口
- **Status**: `completed`
- **Completion Evidence**:
  - TR-11.1 ✅ `tests/unit/review/test_report_scheduler.py`（Clock + 假日历）：最后交易日 16:30 后入队、宽限内可入队、边界含首尾；`tests/integration/test_report_scheduler_run.py::test_auto_report_enqueues_once_and_dedupes`（开启用户入队 1 次，二次 tick 不重复；关闭用户不入队）。
  - TR-11.2 ✅ `test_monthly_bars_missing_retries_within_window_then_missed`（bars 未同步窗口内只重试、超窗 `missed` reason=`bars_not_synced`）；`test_auto_report_missed_recorded_once_without_rerun`（超窗只记 1 次 missed，不补跑，无报告行）。
  - TR-11.3 ✅ `tests/api/test_api_128_report_auto.py`：默认 `{monthly:false,annual:false}`；`PATCH /settings {"report_auto":{"monthly_enabled":true}}` 生效并落库 JSONB；非 bool→422；admin→403。
  - TR-11.4 ✅ `test_worker_run_starts_scheduler_task`：`WorkerRunner.run()` 拉起独立 `_scheduler` 协程并在 tick 调用 `scheduler_once`，主循环可正常 stop。
  - 附带：迁移 `0030_report_auto_prefs`（upgrade/downgrade/upgrade 通过）；`GROUPS`/`FIELD_SPECS`/`JSONB_COLUMNS`/`EffectivePreferences.report_auto`/`apply_patch` 全链路；settings 增 `AUTO_REPORT_{SCHEDULER_ENABLED,TICK_SECONDS,GRACE_DAYS,TRIGGER_TIME}`；`openapi_meta` 增 `getReportAutoStatus`；契约测试 101/91；`make api-check` 101/126、`make sdk` 已同步；`docs/DATABASE.md` 增 0030 条目。
  - 验证：`uv run pytest tests/unit/review/test_report_scheduler.py tests/integration/test_report_scheduler_run.py tests/api/test_api_128_report_auto.py -q` → 8+3+4 passed；mypy 234 files Success；import-linter 5 KEPT。
- **Priority**: high
- **Depends On**: Task 7, Task 9
- **Description**:
  - 偏好：`stock_contracts/preferences.py` 新增组 `report_auto`（键 `monthly_enabled`/`annual_enabled`，默认 false），新增 JSONB 列 `report_auto_prefs` + 迁移（参照 `0024_user_llm_prefs` 模式）；`PATCH /preferences` 自动支持。
  - 调度器：worker 内新增轻量循环（tick 默认 15min，仅评估），注入 Clock + 日历服务 + JobQueue + report 仓储：
    - 评估**上一个已结束 period**（可跨月）：取该期最后交易日 `T`（Task 7）；当 `now∈[T 16:30, T+宽限]`、该期 bars 已同步、开关开启、且无 auto 报告 → 入队（不依赖"今天是否为最后交易日"）；
    - 硬去重：DB 部分唯一索引 `(user_id,type,period) where trigger='auto' and status<>'failed'`，`insert ... on conflict do nothing` 先占位再入队；
    - 幂等去重 + JobQueue 单飞（scope 含 trigger）；宽限（默认 3 个自然日，可跨月）内 bars 未到则重试，超窗记 `missed_auto_report` 事件并不补跑。
  - API-128 `GET /reports/auto/status`：返回上次 tick / 下次预计触发 / 最近 missed。
  - 阈值（tick 间隔、宽限期、触发时间）写成 settings，回应 spec Q2。
- **Acceptance Criteria Addressed**: AC-10, AC-11
- **Test Requirements**:
  - `rule` TR-11.1: 最后交易日 16:30 后 + 已开启 + 未生成 → 入队且不重复；未开启/非最后日/未到点 → 不入队；证据：调度器单测（注入 Clock + FakeCalendar + FakeQueue）。
  - `rule` TR-11.2: bars 未同步在宽限内重试、超时记 missed 且不补跑；证据：`test_auto_report_missed_window_no_backfill`。
  - `rule` TR-11.3: 偏好默认 false；PATCH 开启生效；证据：偏好 API 测试。
  - `rule` TR-11.4: 调度循环不阻塞 worker 主消费（独立循环/线程，有心跳）；证据：worker 集成冒烟。

## Task 12：前端报告页 /reports 真实化
- **Status**: `completed`
- **Completion Evidence**:
  - TR-12.1 ✅ 新增 [Reports.tsx](../../frontend/apps/web/src/pages/Reports.tsx) + [reports.css](../../frontend/apps/web/src/pages/reports.css)，`router.tsx` 的 `/reports` 由 `FeaturePlaceholder` 换为真实页面（月报/年报 Tab、period 倒序卡片、状态徽章、preview、空态引导、pending/running 5s 轮询、失败重试）；`Reports.test.tsx::列表渲染并在点击后展示 Markdown 正文与生成过程` 断言真实列表与详情，不再渲染 ComingSoon。
  - TR-12.2 ✅ 列表数据直接消费 API-040（每 period ≤2 由后端保证，前端不重算）；详情正文用 `ReactMarkdown + remark-gfm` 渲染（未启用 `rehype-raw`，原始 HTML/script 不执行）。
  - TR-12.3 ✅ rubric 4/5（列表/详情/空态生成/轮询/失败重试齐备，缺手工多端验收）；`npx tsc --noEmit -p tsconfig.json` 通过；`npx vitest run` 全量 52 files/385 tests passed；`npx eslint` 通过。
  - TR-12.4 ✅ 详情按 `turn_id` 调 `api.chat.getTrace` 并复用 `assistant/timeline` 的 `TimelineList` 渲染「生成过程」，测试断言 `getTrace("trn_1")` 被调用且时间线可见。
  - 附带：`api-client` 新增 `reports.create/list/get/autoStatus`；空态生成带 `newIdempotencyKey()`（测试断言 `{type,period}` + 幂等键）。
- **Priority**: high
- **Depends On**: Task 10, Task 1（sdk）
- **Description**:
  - 替换 `frontend/apps/web/src/router.tsx` 的 `/reports` 占位为真实页面；月报/年报 Tab；按 period 倒序卡片，每 period 默认最新 2 份，默认取最近 N 个 period（limit 可配）；卡片含 period/生成时间/trigger 徽章/预览/状态；「查看全文」渲染 Markdown（复用 assistant 渲染器，净化脚本）；「重新生成」调 POST；生成状态优先 SSE（API-129，2026-12-15 补），不可用时轮询兜底。
  - **详情展示执行过程（AC-17）**：报告详情页用 `turn_id` 调 `GET /chat/turns/{turn_id}/trace`，**只复用 `TimelineList`（`assistant/timeline.tsx`）+ trace 数据 hook**，渲染 planner/工具调用/LLM 调用时间线；**不要整页复用 `ChatHistory`**（含标题/清除按钮等无关 UI）。
  - sdk 类型对齐；`tsc` 通过。
- **Acceptance Criteria Addressed**: AC-14, AC-17
- **Test Requirements**:
  - `rule` TR-12.1: /reports 不再渲染 ComingSoon 占位，展示真实列表；证据：组件测试 + 手工验收。
  - `rule` TR-12.2: 每 period 卡片 ≤2，详情 Markdown 正确渲染且脚本不执行；证据：手工验收。
  - `rubric` TR-12.3: 前端报告功能完整度（AC-14 部分）；scale 1-5；threshold ≥4；证据：手工验收 + tsc。
  - `rule` TR-12.4: 报告详情渲染执行过程时间线（调用 trace API + 复用 `TimelineList`），非空白；证据：组件测试断言 + 手工验收（AC-17）。

## Task 13：前端模板编辑器 + 自动开关设置
- **Status**: `completed`
- **Completion Evidence**:
  - TR-13.1 ✅ `Reports.test.tsx::模板编辑器加载默认模板并带 If-Match 保存；冲突时提示刷新`：编辑器回填默认模板、`PUT` 携带 `skill_hash` 作 `If-Match`、412 冲突展示「模板已被其他标签页修改」；恢复默认调 `reportTemplates.revert`。
  - TR-13.2 ✅ `Settings.test.tsx::自动报告开关保存 report_auto 组`：默认 `{monthly_enabled:false,annual_enabled:false}`，勾选后 `PATCH /settings {"report_auto":{...}}` 带版本号；`Settings.tsx` 新增自动报告卡片（说明 16:30 触发+宽限），调度器每次 tick 读取最新偏好。
  - TR-13.3 ✅ rubric 4/5（编辑器与自动开关可用、冲突/恢复路径齐备，移动端手工验收未做）；类型/全量测试同 Task 12。
  - 附带：`Settings.test.tsx` mock 增 `report_auto` 深合并；`data/settings.test.ts` 同步字段；`GROUP_LABELS.report_auto="自动报告"`。
- **Priority**: medium
- **Depends On**: Task 5, Task 11, Task 1（sdk）
- **Description**:
  - 模板编辑器页面/抽屉：月报/年报切换，文本编辑，显示当前是否默认，「恢复默认」，保存带 `If-Match` 乐观锁（冲突提示）；默认模板对照预览。
  - 设置页新增「自动月报 / 自动年报」开关（默认关），说明触发时机；走 `PATCH /preferences`。
- **Acceptance Criteria Addressed**: AC-14
- **Test Requirements**:
  - `rule` TR-13.1: 编辑保存生效，乐观锁冲突有提示，恢复默认可用；证据：手工验收 + 组件测试。
  - `rule` TR-13.2: 自动开关默认关，切换后偏好生效且调度器下次评估使用新值；证据：手工验收。
  - `rubric` TR-13.3: 设置与编辑器可用性纳入 AC-14 rubric（≥4）；证据：手工验收。

## Task 14：测试补齐与全门禁回归
- **Status**: `completed`
- **Completion Evidence**:
  - TR-14.1 ✅ 门禁全绿：`make lint`（ruff 513 files + eslint/tsc）、`make typecheck`（mypy + import-linter **5 KEPT** + tsc）、`make api-check`（**101/126** 实现、错误码 69/69、示例/元数据违规 0）、`make api-snapshot --check`（无漂移）、`make gate-golden-structure`（25 份 golden）、`make gate-endpoint`（一期 30/30、二期 6/6）、`make gate-tenant`（受保护 89/89、跨租户 43/43、401 89/89）、`STOCK_DB_PORT=5433 make test-p2`（**exit 0**）。首轮 test-p2 曾在 `test_metrics_persist::test_concurrent_replace_dependencies` 偶发唯一键竞争失败；单测与 integration 套件重跑均通过，最终整包重跑绿（非本特性路径，未见回归）。
  - TR-14.2 ✅ `backend/tests/isolation/test_isolation_matrix.py` **190 passed**：新增 `/reports/{report_id}` 跨租户 404、`/reports` 跨租户列表为空、admin 403 与 401 参数化覆盖 7 个报告/模板端点（含 `_seed_report` 报告会话直插）。
  - TR-14.3 ✅ `backend/tests/integration` **102 passed, 4 skipped**；`test_report_generate_job.py` 4 条（build 前置 + 成功 result_ref / 单飞 / 取消 / LLM 失败重试上限 3）在 FakeProvider 下确定性通过。
  - TR-14.4 ✅ `test_report_turn_excluded_from_chat_and_survives_clear`：报告 turn 不出现在问答历史；`DELETE /chat/conversation` 后详情正文仍可读。
  - 前端回归：`npx vitest run`（web）**52 files / 385 tests passed**；`@sa/api-client` **23 passed**。
  - SKIP（如实）：`make verify-p2` 仍未提供（Period2-14 暂停）；未跑真实 GLM smoke；AC-14/16 的人工 rubric 待验收签署。
- **Priority**: high
- **Depends On**: Task 1–Task 13
- **Description**:
  - 汇总各任务测试，补齐：分层（import-linter）、隔离（新表跨租户/admin）、契约（api-check/sdk）、集成（生成 e2e FakeProvider）、调度器、工具双路径。
  - 跑：`make lint`、`make typecheck`、`STOCK_DB_PORT=5433 make test-p2`、`make api-check`、`make api-snapshot`（diff 干净）、`make sdk`、`make gate-golden-structure`（若受影响）。
  - CI 一律 FakeProvider，不调真实 GLM；真实模型仅手工 smoke。
- **Acceptance Criteria Addressed**: AC-15（及全部 AC 的回归证据）
- **Test Requirements**:
  - `rule` TR-14.1: 上述门禁命令全绿，无 SKIP 伪装为 pass；证据：命令输出汇总。
  - `rule` TR-14.2: 新表隔离负向矩阵通过（跨租户 404/列表 0 行，admin 403）；证据：隔离测试输出。
  - `rule` TR-14.3: 报告生成 e2e 在 FakeProvider 下确定性通过；证据：集成测试输出。
  - `rule` TR-14.4: 清空对话后报告仍可读（AC-19）+ 报告 turn 不入问答历史（AC-18）回归通过；证据：API 测试输出。

## Task 15：文档同步与旧设计 superseded
- **Status**: `completed`
- **Completion Evidence**:
  - TR-15.1 ✅ [2026-10-28-monthly-report.md](../../docs/architecture/2026-10-28-monthly-report.md) 顶部新增 `⚠️ Superseded（2026-12-13）` 提示，指向本 spec 与新设计，明确保留历史不实现；`grep "Superseded（2026-12-13）"` 命中。
  - TR-15.2 ✅ [2026-12-13-llm-skill-md-reports.md](../../docs/architecture/2026-12-13-llm-skill-md-reports.md) 与实现对齐并补齐 `0030_report_auto_prefs`、`SCHEMA_VERSION 0028→0030`、API-125~128、回滚顺序；§10.1 文档清单全部勾选。
  - TR-15.3 ✅ rubric 4/5（文档已同步并带日期/链接；人工 freshness 抽查待验收时签署）：`DEV-PLAN-v2.md` §0.6 快照与 Period2-09/13 状态更新；根 `AGENTS.md` 阶段条目；`delivery/AGENTS.md` 新增 `reports/` 模块边界与目录；`frontend/AGENTS.md`/`apps/web/AGENTS.md` 标注 `/reports` 非占位；`docs/DATABASE.md` 已含 0029/0030。
- **Priority**: medium
- **Depends On**: Task 14
- **Description**:
  - 在 `docs/architecture/2026-10-28-monthly-report.md` 顶部标注 **superseded by 本 spec**，保留历史不删除。
  - 更新 `docs/DEV-PLAN-v2.md` §0.6 进度快照与 Period2-09 状态；`AGENTS.md` 根文档阶段说明；`docs/DATABASE.md` 表清单（Task 2 已做，此处核对）；前端占位说明移除。
  - 新增本功能架构设计文档 `docs/architecture/2026-12-13-llm-skill-md-reports.md`（spec.md 的实现视图，含分层图/时序/表结构/API），供后续维护。
- **Acceptance Criteria Addressed**: AC-15
- **Test Requirements**:
  - `rule` TR-15.1: 旧设计文档顶部有 superseded 标注且指向本 spec；证据：grep。
  - `rule` TR-15.2: 新架构设计文档存在且与实现一致（表/端点/错误码）；证据：文档审查。
  - `rubric` TR-15.3: 文档 freshness（无过期口径）；scale 1-5；threshold ≥4；证据：Review 抽查。

## Task 16：期间资金桥接 + 首屏固定结构（2026-12-15）
- **Status**: `completed`
- **Completion Evidence**:
  - TR-16.1 ✅ `period_summary` 新增 `net_transfer` / `net_other_cashflow` / `pnl`：只用 `ledger.trade` 真实资金流水（`transfer` 中摘要命中银行/银证/存管/跨行的行），窗口 `(期初快照日, 期末快照日]`；全历史无账单 → `null` + `PERIOD_SUMMARY_TRANSFER_SOURCE_MISSING`。单测覆盖银证 vs 打新资金腿/券商回款、正/负/零净转入、无账单缺失（`test_chat_tool_evidence.py`）。
  - TR-16.2 ✅ `nav_summary.summary` 新增 `pnl` / `net_transfer` / `net_other_cashflow` / `pnl_begin_source` / `pnl_twr_consistent`；公式 `pnl = 期末 − 期初 − 银证净转入 − 其他外部资金流`，桥接恒等式在单测中断言；期初快照缺失退回首行 `prev_total`；方向不一致追加 `NAV_PNL_TWR_DIVERGENCE`。
  - TR-16.3 ✅ 默认 monthly/annual 模板写作区改为固定首屏四段 + 正文 + 「附录：数据来源与口径」；`COMPOSE_SYSTEM` 升 `report.compose.v3`；模板测试断言首屏顺序、附录字段路径/截断、正文无内部标识；composer 的净值模板答案补净收益/银证净转入。
  - TR-16.4 ✅ 门禁：`ruff check` / `ruff format --check`、`mypy`（252 files）、`lint-imports`（5 KEPT）、`api-check`（102/127 已实现、错误码 69/69）、`api-snapshot`（无漂移）通过；`pytest backend/tests/unit` 在无 DB 环境下 **1252 passed**（437 个 DB 用例因 5433 未启动报错，未计为通过）。
- **Priority**: high
- **Depends On**: Task 14
- **Description**:
  - `period_summary` / `nav_summary` 增加期间银证净转入与金额口径净收益，口径来源为真实资金流水（`stock_review/application/chat/_flows.py`），不使用资产差反推；数据源缺失返回 `null` + missing code。
  - 净收益公式：`pnl = 期末总资产 − 期初总资产 − 银证净转入 − 其他外部资金流`；桥接「期初 + 净转入 + 其他外部资金 + 净收益 = 期末」由工具原值给出。
  - 默认月报/年报模板首屏固定四段（结论 / 4 KPI / 2+2 条 / 3 个动作），字段路径、截断/缺失、口径细节全部收进附录；`COMPOSE_SYSTEM` 升 `report.compose.v3`。
- **Acceptance Criteria Addressed**: AC-15（报告可用性与可读性）
- **Test Requirements**:
  - `rule` TR-16.5: 正/负/零净转入与 pnl 公式、桥接恒等式、pnl/TWR 方向一致性均有单测；证据：`backend/tests/unit/review/test_chat_tool_evidence.py`。
  - `rule` TR-16.6: 模板首屏四段顺序、附录字段路径/截断、正文无内部标识有测试；证据：`backend/tests/unit/platform/test_report_templates.py`。
  - `rule` TR-16.7: `COMPOSE_SYSTEM` 含首屏/附录/桥接约束；证据：`backend/tests/unit/delivery/reports/test_generator.py`。
