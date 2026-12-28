# AGENTS.md — 跨子系统强制约定

本文档是**本仓 AI 编程助手的第一入口**。任何未阅读本文档就开始编码的 AI 会在 30 秒内踩坑。

## 0. 当前阶段与固定本地账号（2026-11-20）

- **一期**：已完成（30/30 端点有验收）；**二期核心**（回合、净值、资产、18 指标、Dashboard、API-083 月度编排、板块数据 API-087/088 + `/sectors`）已落地/验收。
- **Period2-08 五因子归因**：**08a~08g 已交付并验收（2026-11-02）**，2026-11-04 完成口径收口——[设计 v1.0](docs/architecture/2026-11-02-five-factor-attribution.md) / [交叉评审](docs/reviews/2026-11-02-DevDesign-Review-five-factor-attribution.md)；含 `GET /attribution`（API-036）与 `/attribution` 页面。当前口径：`new_stock` 按本期窗口判定、打新损益进账户级桶 `ipo_pnl`；降级只由「未归因标的损益」超容差（期末总资产 0.2%）触发；`VALUATION_GAP_ABOVE_TOLERANCE`/`SECTOR_BAR_FALLBACK`/`SECTOR_CLASSIFICATION_LOOKAHEAD` 为 `info`，lookahead 需 `SECTOR_LOOKAHEAD_ENABLED=true` + 请求 `classification_lookahead=allow`。**月报已改由 LLM 可定制报告生成（2026-12-13），未接入五因子归因；`attribution_summary` 工具 2026-12-15 下线**（设计 §8.2 L715-720 的 09b 同源接入仍未做）。
- **Period2-19 用户偏好（2026-11-13）**：API-055/096/097 已交付；**Period2-20 导入映射 v2（2026-11-13）**：API-098~106 已交付，并追加平安预设、模板锁定与预设类型复制。
- **2026-11-15~19 增量（Period2-21，初始任务表外）**：超卖卖出人工修订 API-107~109（注入资金腿+买入腿、撤回、重算回合/资产，`revision_of` 标记）；账单数据治理 API-110（重置本人 `ledger`/`review` 数据）与 API-111（旗标重建状态/未覆盖原因）；`sync-market` 改增量同步；货基口径收口 2.4、送股/转增并入 `rights`。
- **智能分析助手（2026-11-20）**：迁移 `0020_chat_assistant` + `0021_chat_message_status_width`（5 表 + RLS）、GLM-4.7-Flash / GLM-4-Flash provider、10 个只读工具（2026-11-20 历史口径；现为 **15 个内置 / 13 个启用**，见下条报告工具现状与 2026-12-22 帮助文档检索）、10 轮/800K 压缩、语义理解/指代、LangGraph 单轮编排、API-077/078/112~115、回放；前端悬浮窗「星星助手」与数据菜单「问答历史」（assistant-ui + 回放轨迹）已落地。设计见 [完整开发设计](docs/architecture/2026-11-20-intelligent-assistant-design.md)。**2026-11-22 模型供应商/模型动态切换**：`config/llm_providers.json` 目录（智谱 `glm-4.7-flash`/`glm-4-flash`、小米 `mimo-v2.6-flash`/`mimo-v2.6-pro`，key 环境变量 `GLM_API_KEY`/`MIMO_API_KEY`）+ 用户偏好组 `llm`（迁移 `0024_user_llm_prefs`，设置页选择、聊天按请求路由、无需重启）；设计见 [模型供应商切换](docs/architecture/2026-11-22-llm-provider-switching.md)。
- **星星助手暂停/恢复 + 澄清等待（2026-12-07 已交付）**：`CHAT_CHECKPOINTER_ENABLED=true` 时 LangGraph `AsyncPostgresSaver`（`stock_platform.chat_checkpointer`，懒启动建表）持久化每轮 checkpoint（`thread_id=turn_id`，TTL 7 天）。**停止=暂停**（API-122 `stop` → `paused`，可恢复；`abort` 仅内部终结态；独立 `/pause` 别名已合并删除）；API-123 `resume` 从断点续跑、API-124 `clarify` 用 `Command(resume)` 恢复 `interrupt()` 挂起的澄清节点（最多 2 轮，超限结束并提示重新提问）。**新 turn 开启即作废旧 pending turn**：发送新消息时若本会话存在 `paused`/`awaiting_input` 旧轮次，置为 `abort` 并清空 `pending_prompt`，不可再恢复（running 旧轮次仍由在途闸门 429 拦截）。`GET /chat/conversation` 增加 `pending_turn`（paused/awaiting_input + `pending_prompt`），前端重开对话自动弹澄清输入框；恢复流按 `from_seq` 去重。数据迁移 `0027_chat_pause_resume`（`chat_turn.pending_prompt`）。设计见 [暂停/恢复与澄清等待](docs/architecture/2026-12-07-chat-pause-resume-checkpointer-design.md)。
- **LLM Planner P1 + 能力发现 P2（2026-11-29 已交付）**：`stock_contracts.chat.catalog` 四份语义契约（Intent/Capability/Constraints + 工具 Data Contract）、`chat.understand.v2`、`LlmPlanner`（`chat.plan.v1`，`CHAT_PLANNER_MODE=auto/rules/llm`，`llm` 失败不回落规则）、迁移 `0025_llm_planner`（`chat_turn.plan/planner`）；能力发现 `GET /chat/capabilities`（API-120，响应含 `domains/intents/tools/limits/suggestions`）与前端「星星助手」标题旁「能力介绍」Radix 弹窗（工具表格 + 示例问法填入/覆盖输入框），空态建议 chips 与弹窗同源（后端 `SUGGESTION_CASES`）。设计见 [LLM Planner 开发设计](docs/architecture/2026-11-25-llm-planner-design.md)；**未做**：能力点击埋点、输入联想/追问/tooltip、「问得最多的问题」聚类。
- **LLM 可定制报告（2026-12-13 已交付，Period2-09/13 重做；2026-12-15/16 收口）**：`review.report`/`report_template`/`report_schedule_event`（迁移 `0029_report`、`0030_report_auto_prefs`）；LLM 按用户可编辑 skill.md 模板 + 只读工具自由生成 Markdown，正文写入报告专用 chat 会话（不进问答历史、清空对话后仍可读）；worker `report_generate`（plan-execute→至多一轮 replan→compose→validate）+ 自动调度（最后交易日 16:30 触发、宽限 3 天、超窗记 missed、部分唯一索引硬去重）；API-039~041（生成/列表/详情）、**API-129 生成进度 SSE**（`meta/step/progress/done/error`，`Last-Event-ID` 续传）、API-125~128（模板 GET/PUT/revert + 自动状态），**API-042 HTML/PDF 下载已移除**；前端 `/reports` 真实页（月/年报 Tab、期间选择、SSE 状态、Markdown 详情 + trace 时间线 + 模板编辑器）与设置「自动报告」开关。**默认模板首屏固定四段**（一句话结论 / 4 KPI / 2 好 2 改 / 3 个下月动作），字段路径、截断/缺失、口径细节只进「附录」；**收益桥接** `period_summary.net_transfer` + `nav_summary.summary.pnl`（`pnl = 期末−期初−银证净转入−其他外部资金流`，`pnl_twr_consistent` 做方向校验）。生成前强制 `data_quality` 覆盖闸门（无本期账单按「本期内没有任何操作」生成并在正文顶部加引用提示、部分覆盖降级），正文未知数字触发 `unknown_number` 重试 1 次。**工具现状**：`trades_query` 默认 `mode=summary`（`full` 才返回逐笔）、`rounds_query` 仅 7 个展示字段 + 顶层旗标聚合、`attribution_summary`/`sector_exposure` 下线、`load_report` 上期报告优先（`chat.plan.v4`）。设计见 [LLM 可定制报告](docs/architecture/2026-12-13-llm-skill-md-reports.md)，任务与证据见 [tasks](docs/prd/llm-skill-md-reports/tasks.md)。
- **帮助中心文档检索（RAG over pgvector，2026-12-22 已交付）**：新增内置只读工具 `builtin.docs_search`（仅内置、`mcp_exposed=false`、单轮最多 2 次、`timeout_ms=12000`）；`stock_core.kb`（规范化/checksum/切片，零 I/O）、`stock_platform.kb`（SiliconFlow embed/rerank 客户端、离线索引、pgvector 召回）、`stock_review...chat/kb.py`（转 `ToolResult` + `[[n]]` 出处）。迁移 `0039_kb_helpdocs` 建 `platform.kb_document/kb_chunk/kb_ingest_run`（**公共数据、无 `user_id`、无 RLS**）并 `CREATE EXTENSION vector`（缺扩展立即失败）；dev 镜像换 `pgvector/pgvector:pg16`，`infra/postgres/init/00-bootstrap.sql` 预装扩展。离线索引入口 `make index-docs`（`--dry-run/--force/--path/--max-files`；退出码 0/2/3/4/5/6；`--dry-run` 不联网不写库）。未配 `SILICONFLOW_API_KEY` 或索引为空时工具**降级**为 `EMBEDDING_NOT_CONFIGURED` / `INDEX_EMPTY`，不阻断对话。设计见 [帮助中心文档检索](docs/architecture/2026-12-22-help-center-doc-rag-design.md)，任务与证据见 [tasks](docs/tasks/2026-12-22-help-center-doc-rag-tasks.md)。**H-3：生产库装 pgvector 属 DBA 批准项，未批准不得部署 prod**。
- **基准目录与三线看板（2026-12-20 设计 v1.3，r4 四项见 [v1.4 修订](docs/architecture/2026-12-20-benchmark-instrument-base100-chart-v1.4-addendum.md)）**：迁移 `0038_benchmark_instrument` 新建 `market.instrument`（类型化 id `idx:/etf:/stock:` + 历史别名 `source=legacy`，无 RLS）与 `instrument_sync_state`，`user_setting` 增 `benchmark_source/benchmark_set_at`；`sync-instruments` 做 upsert/缺席计数/连续 2 次墓碑/80% 实体与 20% 墓碑尖峰守卫（失败保留旧目录）；`sync-benchmark` 同步默认+用户在用+别名基准（指数 `index_v1` 独立覆盖）；`MarketDataSource.get_benchmark_bars` 三适配器（`idx:` 不走 `validate_symbols`）。API-055 返回 `benchmark` 对象、API-056 `PUT /settings/benchmark`（CAS/幂等/审计/覆盖校验；`benchmark_id=null` 恢复默认 `source=default`）、API-163 `GET /benchmarks/search`、API-085 扩为总资产/累积收益/基准三线基期 100 + 原始值表 + `status=ok/degraded/empty`、`limit` 为可绘制点数；`/nav` 的 `benchmark` 缺省跟随用户设置且不静默回退 `hs300_tr`；日历语义固定 `CALENDAR_BENCHMARK_ID`。
- **人物画像重设计 + 通用提示词模板（2026-12-28，T-PR-00~11 已交付）**：画像期间收敛为半年度/年度/自定义（`stock_contracts.periods` 唯一解析，引擎 `persona_engine@1.2.0`，门槛 half 40/15/15/8、year 60/20/20/10、custom 5/3/3/2）；`review.report_template` → `review.prompt_template`（复合 PK `(user_id,purpose,template_key)`，API `/prompt-templates/{purpose}/{template_key}`，错误码 `PROMPT_TEMPLATE_CONFLICT` 412，旧 `/report-templates` 与 `ReportTemplate*` 已下线）；迁移 `0040_prompt_template_persona_comment` 给 `review.persona_snapshot` 增 `llm_comment_*` 列（1 快照 1 短评，不建独立表、不改 `user_setting`）；API-160 重建支持 `use_llm`（缺省 false），API-158 只读映射 `comment` 四态、API-159 支持 `year`/`dedupe` 且不返回短评；kill switch `PERSONA_COMMENT_ENABLED`、超时 `PERSONA_COMMENT_TIMEOUT_SECONDS`；前端画像功能迁到 `frontend/apps/web/src/pages/persona/`（`strategy` 下旧画像文件删除），`PeriodInput` 支持 `YYYY-H1/H2`。设计见 [人物画像后端设计](docs/architecture/2026-12-28-persona-backend-design.md)，任务与验收记录见 [tasks](docs/tasks/2026-12-28-persona-redesign-tasks.md)。
- **其余二期项**（导出/基准与隐私/verify-p2/零口径门禁）暂停，未完成功能只用占位入口，禁止伪造数据/下载。剩余约 36 人日（二期 5 + 三期 23 + 交付 8），详见 [DEV-PLAN §0.6](docs/DEV-PLAN-v2.md#06-2026-12-13-进度快照)。
- **导入映射重构（2026-11-13 已交付）**：迁移 `0015_import_mapping_v2`；v2 两阶段导入（`X-Import-Flow: v2` 显式开启，缺省保持 legacy 严格 422）：API-098 列映射（`If-Match: <mapping_version>` 乐观锁）→ API-099 类型确认 → API-011 提交；API-106 预览刷新、API-100/101 列映射模板、API-102~105 管理员列规则。`/import` 向导最初按设计 H-1 使用**限定范围 Tailwind + shadcn**；**2026-11-19 起已全局化**（`tw-` 前缀、`preflight:false`、全局 `styles/tailwind.css`、Radix 统一在 `components/ui` 二次封装，页面按子模块导入），见 [UI 全局化决议](docs/architecture/2026-11-19-frontend-ui-globalization.md)。原设计与评审见 [设计](docs/architecture/2026-11-13-import-mapping-refactor.md) / [DevDesign-Review](docs/reviews/2026-11-13-DevDesign-Review-import-mapping-refactor.md)（H-1 范围限制已被取代，历史记录保留）。
- **固定本地测试 / 体验账号**：`1234@dev.com` / `1234`（仅本地；由 `make seed-tenants` / `make seed-demo` 创建）。
  - 隔离对照：`a@demo.example.com` / `b@demo.example.com`，管理员：`admin@demo.example.com`；本地 seed 口令统一为 `1234`。
  - `backend/tests/conftest.py` 的 `DEV_EMAIL/DEV_PASSWORD` 即该固定账号；测试和手工验收优先使用它，不要再造临时账号。
  - **禁止**把该弱口令/seed 账号用于生产或对外环境。
- 项目状态与操作入口见 [README.md](README.md)；未完成项/占位/验收 SKIP 见 [Dashboard 设计 §7](docs/architecture/2026-10-28-dashboard.md)。

## 项目级 Skill（`.agents/skills`，2026-12-08）

交付流程的阶段 playbook 放在 **`.agents/skills/<skill-name>/SKILL.md`**（名称必须与目录同名，kebab-case）。**不再使用 `.trae/skills`**。SOP 母文档见 [Vibe Coding 开发 SOP](docs/guide/2026-12-08-vibe-coding-delivery-sop.md)。

| 阶段 | Skill | 交给 LLM 做什么 |
|---|---|---|
| 1–2 需求评审 / 可行性 | `sop-requirement-review` | 核实现状、七问、写可失败的验收标准 |
| 3 开发设计 | `sop-development-design` | 十节设计（含测试用例、金标、兼容/退出） |
| 4 设计评审 | `sop-design-review` | 独立交叉评审，输出可关闭的 P0/P1 清单 |
| 5–6 任务 / 契约 | `sop-task-and-contract` | 任务卡拆分、契约先行与兼容开关 |
| 7 AI 编码 | `sop-governed-coding` | 小步实现并守住标度整数、Clock、租户、错误码、分层 |
| 8 自动化验证 | `sop-test-verification` | 跑分层门禁、金标/独立 oracle、如实报 SKIP |
| 9 功能验收 | `sop-functional-acceptance` | 真实环境取证（空态/降级/越权/移动端/手算） |
| 10 review / 合并 | `sop-code-review-merge` | 初审范围、口径、契约、安全、测试、文档 |
| 11 回归 / 上线 | `sop-release-readiness` | 回归、备份、冒烟、回滚与旧路径退役检查 |
| 12 复盘固化 | `sop-retro-hardening` | 坑位卡、规则晋升、规范变更申请 |
| 跨阶段 | `sop-defect-root-cause` | 保护现场、最小复现、根因修复、补回归 |
| 跨阶段 | `sop-doc-governance` | 文档影响清单、freshness 与 supersession |

使用规则：

1. **按阶段触发**：`description` 负责路由；跨阶段的排障和文档同步可随时插入，但不得跳过阶段退出条件。
2. **不替代铁律**：本文档中的分层、标度整数、错误码、隔离、板块口径与 HITL 优先级更高，冲突时以本文档为准。
3. **人保留签字权**：金标期望值、功能验收结论、合并批准、生产变更、规范修改只能由人签署，Skill 只备证。
4. **受保护变更**：修改或新增 Skill 视为规范变更，必须说明触发问题、影响范围、审批人与批准时间；AI 不得为了让门禁变绿自行改 Skill。
5. **保持精简**：单个 `SKILL.md` 控制在 500 行内；长表格与历史案例放 `references/`，不要复制根级铁律正文。

## 🚨 AI 最容易踩的 7 个坑（必须前置阅读）

### 1. 禁止 float，金额/价格/数量/比率一律用标度整数
```python
# DON'T — 此仓从架构上杜绝 float
amount = sum(t.price * t.qty for t in trades)

# DO — 内部 int，边界定点字符串
from stock_core.values import Money, Price, Qty
total = Money(sum(t.amount_units for t in trades))   # 全在 int 域计算
resp.amount = str(total)                               # API 边界才转字符串
```
**为什么**：浮点误差在对账/收益复算里累积成"假断链"。数据库列以 `_units` 结尾（`BigInteger`），不存浮点。

### 2. Domain 层禁止 wall-clock，时间一律注入
```python
# DON'T — 任何模块直接取系统时间
import time; start = time.time()
from datetime import datetime; now = datetime.utcnow()

# DO — 通过 Clock 端口注入
from stock_contracts.clock import Clock
def classify(self, clock: Clock) -> None:
    cutoff = clock.now()   # 测试可传 FrozenClock 确定性复放
```
**为什么**：domain 代码必须可在测试中用 FrozenClock 复放；直接取 wall-clock 的代码无法测试时间相关逻辑。

### 3. 仓储方法必须显式收 `user_id`，禁止隐式 tenant 上下文
```python
# DON'T — 隐式从 contextvars 或 request 对象取 tenant
async def TradeRepository.list(self) -> list[Trade]:
    uid = current_context().require_user()   # 错：仓储层不该依赖请求上下文

# DO — user_id 作为参数显式传入
async def TradeRepository.list(self, user_id: uuid.UUID, *, limit: int = 50) -> list[Trade]:
    stmt = select(Trade).where(Trade.user_id == user_id).limit(limit)
```
**为什么**：RLS 已兜底（即使漏过滤也不会串号），但显式传参让代码审查和单元测试都能看见"隔离边界"在哪。

### 4. 新增端点先动 OpenAPI/Catalog，再动代码（契约先行）
```
1. 在 docs/architecture/v2/API-Catalog.md §1 加端点行、§6 加验收矩阵
2. make api-snapshot              重新生成 contracts/openapi.json
3. make api-check                 校验契约完整性
4. 再写 stock_api/routers/xxx.py     # operation_id 必填
5. 再写 backend/tests/api/xxx.py  # 每个 API-ID 至少 3 条：happy / 越权 / 关键错误码
6. make sdk                       同步前端 TS 类型
```

### 5. 错误一律抛 `ApiError(ErrorCode.X, detail=...)`，禁止 `HTTPException`
```python
# DON'T
raise HTTPException(status_code=404, detail="not found")

# DO
from stock_contracts.errors import ApiError, ErrorCode
raise ApiError(ErrorCode.NOT_FOUND, detail=f"trade {trade_id} 不存在")
```
**为什么**：自动走 RFC 7807 中间件，响应体带 `code/user_message/what_to_do/retryable/request_id/errors[]` 六字段，文档错误码表 §3 已收录。

### 6. 错误码必须落在 `ErrorCode` 枚举里，禁止随手抛字符串
```python
# DON'T
raise ApiError("trade not found")    # 字符串 code，不在枚举里 → api-check 会报警

# DO
raise ApiError(ErrorCode.TRADE_NOT_FOUND, detail="...")
```
**为什么**：`make api-check` 会扫 API-Catalog §3 错误码表 vs 代码使用的 ErrorCode 枚举，不一致即失败。

### 7. 跨账号访问一律返回 404 + `NOT_FOUND`，禁止 403 + `FORBIDDEN`
```python
# DON'T — 泄露了"资源存在但属于别人"
raise ApiError(ErrorCode.FORBIDDEN, detail="该资源不属于你")

# DO — 只泄露"不存在"
raise ApiError(ErrorCode.NOT_FOUND, detail=f"trade {trade_id} 不存在")
```
**例外**：admin 读业务数据（运维角色越界）→ 403 `ADMIN_CANNOT_READ_TRADES`（这是**身份**越权，不是资源归属越权）。

---

## 板块（sector）口径铁律（2026-10-31，设计 `docs/architecture/2026-10-31-sector-data.md`）

1. **行业与概念必须分开**：行业（同花顺 THS，扁平一级，成员互斥），权重分母是 `E_map`（已映射权益市值），`Σweight≈1`、`Σactive≈0`；概念（多归属）**不可加总**，只输出 `exposure/overlap`，不输出 `weight/active`，`Σexposure>1` 时响应必须带 `caveat`。
2. **禁止等权近似**：基准成分权重缺失 → `active_*` 全 `null` + `missing[]` 码 `SECTOR_BENCHMARK_WEIGHTS_MISSING`；禁止用等权/总资产分母冒充。
3. **`market.*` 是公共缓存（无 RLS）**：同步只能走 CLI `sync-sectors`（`SECTOR_MODE=live`，或用 `sync-sector-industry` / `sync-sector-concept` 分开同步，或用 `sync-sector-bars` 只回填行业指数日线），API 读路径只读缓存、请求内不联网；`platform` 仓储 `SectorRepository` 的公共查询不收 `user_id`（这是显式例外，写进 docstring）。
4. **占位/缺失一律 200 + `missing[]`**：未同步/覆盖不足/历史成分缺失时返回 200 降级，`missing[]` 码是**响应字段**不是 `ErrorCode`；不可用数值显式 `null`，禁止输出 0。
5. **分类版本与时点**：`classification_version`（默认 `THS`）随响应透出；成分按 SCD2 时点区间读取，缺失即 fail-closed（`not_covered`），禁止 assumed 近似。**唯一例外（2026-11-02 人工批准）**：五因子归因（M1）默认同样 fail-closed；仅当部署 `SECTOR_LOOKAHEAD_ENABLED=true` 且请求 `classification_lookahead=allow`、经人工批准时，允许用最早可用快照并标 `classification_lookahead=true`/`missing[]=SECTOR_CLASSIFICATION_LOOKAHEAD`（`severity=info`，不改变 `status`，详见 [归因设计 §4.3](docs/architecture/2026-11-02-five-factor-attribution.md)）；描述性板块看板与 Brinson（M2）**不得**使用该例外。
6. **前端零口径**：板块页面只渲染后端 `*_pct`/`*_display`；偏好条宽度用后端绝对百分比串（去符号）作 CSS 宽度，不做 `Number()/parseFloat`。

**live 同步数据源链（`sector_live.py`）**：行业与概念板块统一走同花顺（THS）——目录用 akshare `stock_board_industry_name_ths` / `stock_board_concept_name_ths`；成分股因 akshare 无 THS 成分接口，改为抓取同花顺板块详情页分页表格（`http://q.10jqka.com.cn/{thshy,gn}/detail/code/{code}/page/{n}/`，需 `User-Agent` + `Referer` 头，BeautifulSoup 取 `代码` 列保留前导零）。基准权重仍走 `csindex`。**登录态**通过 `SECTOR_THS_COOKIE`（完整 cookie；`SECTOR_THS_UA` 可选覆盖 UA）注入；cookie 缺失/失效 **fail-closed**（整批放弃、不写 `market.*`，旧快照保留）。**完整性闸门**：成分按 `page_info` 页数逐页抓取，行数/去重不一致即整批失败；传输层失败按 `SECTOR_SYNC_RETRY_ATTEMPTS` 退避重试，403/429 连续触发 WAF 熔断。单板成分拉取独立超时+重试，概念板块单板块失败跳过不阻断整批（行业成员互斥校验失败则整批回滚）。**命令前提**：`sync-sector-*` 仅在 `SECTOR_MODE=live` 下写 `market.*`；`sync-sector-bars` 需先有行业目录缓存（先 `make sync-sector-industry`），缺省自 `bar_as_of` 次日续传。**出站治理（P0，2026-11-03）**：板级并发（`SECTOR_LIVE_MAX_CONCURRENCY`，默认 6）+ 全局限速（`SECTOR_THS_RATE_LIMIT_PER_SECOND`，默认 8 req/s，所有页面/日线请求与重试共用）+ WAF 熔断（连续 403/429 抛 `SectorWafBlockedError` 整批快速失败）；不再按页/按板固定 sleep，`_call` 只重试传输层失败。

---

## HITL 升级协议
升级触发器（任一触发即升级）
- 歧义（Ambiguity）：指令存在多个同样合理的解释，且选错会造成实际损害。例如“退回这个订单”，但存在两个未结订单，不得猜测。
- 置信度低：Agent 自我评估置信度 < 0.75（可根据项目校准），且操作影响非平凡。
- 影响不可逆：即将执行的操作无法轻易撤销（删除数据、合并代码、发送对外通知等）。
- 依赖缺失/阻塞：所需的外部输入、决策或上游产物尚不存在或处于阻塞状态，继续执行只能靠猜。
- 策略例外：请求要求绕过已定义的规则边界，即使 Agent 确信例外是合理的，也必须由人授权。

升级协议
- 立即 停止当前任务，将状态标记为 Blocked。
- 输出结构化的升级请求，至少包含：触发了哪个升级条件、Agent 已经掌握了哪些信息、需要人做出什么具体决策、以及Agent 当前倾向的选项（如果有）及理由。
- 不得自行解除阻塞。解除阻塞的动作必须由人完成，Agent 不得在人工响应前自行恢复执行。

## 分层铁律 L1–L5（import-linter 强制，`make typecheck` 即跑）

```
stock_contracts   不依赖任何其它包                    KEPT 验证
stock_core        只依赖 stock_contracts                KEPT 验证
stock_platform    只依赖 stock_contracts / stock_core      KEPT 验证
stock_ledger      只依赖 stock_contracts / stock_core / stock_platform
api / worker   顶层，可依赖所有下层；下层禁止反向依赖
```
违反即阻断提交。不要临时在下层 `import stock_api.xxx`——即使是"只用到一个 DTO"，也应该把 DTO 上提。

## 全局编码约定（从全仓现有代码归纳）

| 约定 | 示例 |
|---|---|
| 所有 `.py` 文件首行 `from __future__ import annotations` | 强制 |
| Router 层一律 `APIRouter(route_class=StrictQueryRoute)` | 所有 Router |
| Pydantic schema 加 `operation_id="xxx"`（与 API-Catalog 对齐） | 必填 |
| Repository 方法签名 `async def method(self, session, user_id, ...)` | 强制 user_id 参数 |
| 写操作三件套：幂等键 Idempotency-Key、审计留痕（不含敏感明文）、RFC 7807 错误体 | 长任务必须 202 + `Location: /jobs/{id}` |
| Session 用法：`async with state.db.session(user_id=uid, begin=True) as session:` | api 层 |
| 半截写入需回滚：`savepoint = await session.begin_nested()` + `await savepoint.rollback()` | ledger application 层 |
| 枚举列用 `text` 存储 + 应用层校验，不建 `Enum` 列（新值免迁移） | ledger models |
| 数据库列名：`user_id`（UUID）、`*_units`（BigInteger 标度整数） | 全仓一致 |
| SQL 注入防护：参数化查询；cursor 解码时损坏一律 `INVALID_CURSOR` 拒绝 | 仓储层 |

**禁止格式化未做修改的文件**：执行 `ruff format` / `make format` / `prettier --write` 等批量格式化前，必须限定到本次实际修改的文件；不得把无关文件（包括历史迁移等）带入纯格式化 diff。`make lint` 的 `ruff format --check` 若因既有未格式化文件报红，先向人确认，不得擅自全仓格式化。

## 前端导航与路由规则（2026-12-19）

适用于 `frontend/apps/web` 的所有页面；实现入口是 [`layout/navigation.ts`](frontend/apps/web/src/layout/navigation.ts)、[`layout/AppShell.tsx`](frontend/apps/web/src/layout/AppShell.tsx) 与 [`layout/BackToParent.tsx`](frontend/apps/web/src/layout/BackToParent.tsx)。

**页面层级**

| 层级 | 例子 | 面包屑 | 返回按钮 |
|---|---|---|---|
| 一级页（单段路由） | `/dashboard`、`/rounds`、`/rounds-insights`、`/metrics`、`/strategies`、`/chat` | 根 + 当前页 | 不显示 |
| 二级页 | `/rounds/:roundId`、`/metrics/:metricId`、`/strategies/templates`、`/chat/history` | 根 + 一级 + 当前页 | 左上角显示 |
| 三级页 | `/strategies/:strategyId`、`/strategies/:strategyId/rules`、`/strategies/:strategyId/evaluations/:runId` | 根 + 一级 + 二级 + 当前页 | 左上角显示 |

**强制约定**

1. **面包屑由路由层级生成**：`pageMeta(pathname)` 返回完整 `breadcrumb`（含根），AppShell 只负责渲染；禁止在页面里手写面包屑。
2. **一级根「交易复盘」不可点**；**当前页不可点**；两者都渲染为纯文本。中间层级**必须可点**。
3. **中间层级必须用 router `Link`**（渲染真实 `href`、同窗口、SPA 不整页刷新）。禁止用裸 `<a href>` 做站内跳转——这是 2026-12-19 code review #60 的返工点；只有 `/guide` 等 SPA 外的静态页才允许整页跳转。
4. **返回按钮统一用 `BackToParent`**：二级/三级页左上角自动出现，一级页不显示；不要在页面内重复实现。
   - `position: sticky` 吸附在 `shell-topbar` 下方（`top: var(--topbar-h)`），滚动越过顶栏后才出现底色与分隔线。
   - 图标 + 文字统一 14px，`icon` 14px；`:before`（底色）与 `:after`（分隔线）用透明度过渡，禁止生硬闪现。
   - 点击目标由 `parentLink(pathname)` 推导，必须是真实存在的上级路由；不得跳回根或当前页。
5. **新增页面接入清单**：`router.tsx` 注册路由 → `navigation.ts` 的 `TOP_LEVEL_PAGES` / `SECOND_LEVEL_PAGES` / 动态前缀补 `pageMeta` → 需要侧栏时加 `NAV_GROUPS` 项（图标遵守唯一性测试）→ 补 `router.test.tsx` / `AppShell.test.tsx`。
6. **路由改名**：`/rounds-insights` 是一级页（不再有 `/rounds/insights`）；`/chat` 为星星助手预留页、`/chat/history` 保留问答历史。改名必须同步导航、面包屑、测试与页面内链接。

## 导入排序（ruff I001 强制）

```python
from __future__ import annotations           # 必须在最上

import os                                    # 标准库
import uuid
from typing import Annotated

from fastapi import APIRouter                # 第三方

from stock_contracts.errors import ApiError     # 本仓（按层：contracts → core → platform → ledger）
from stock_core.values import Money
from stock_platform.tenant import TenantContext
```

## 门禁命令（提交前必跑）

> **清库守卫**：自动化测试的 TRUNCATE 只许打到 Docker 开发库（`127.0.0.1:5433`，
> `backend/tests/conftest.py` 的 `owner_engine` 强制校验）。`.env` 指向本机 5432 时
> `make test-*` 直接拒绝（exit 2）——本机跑测试请 `make db-up` 后以
> `STOCK_DB_PORT=5433 make test-*` 执行；清本机 5432 只走人工 `make db-reset`
> （双模式：5433 销毁卷重建 / 5432 `db-truncate` 清数据+迁移，见 docs/DATABASE.md §6）。

```bash
make lint                 # ruff + 前端 tsc（当前前端 lint 即 tsc）
make typecheck            # mypy strict + import-linter + tsc
make test-p2              # 二期主套餐（core/review/integration/API/隔离/契约）
make test-metrics         # 指标 golden/oracle/契约 + 金标结构门禁
make test-isolation       # 越权负向矩阵
make gate-golden-structure # 金标结构门禁（PR 用）
make api-snapshot         # 新增/改动端点后更新 contracts/openapi.json
make api-check            # 契约完整性校验
make sdk                  # 同步前端 TS 类型
make sync-sectors ARGS='--dry-run'   # 板块同步自检（配置/表检查，不联网不写库）
make sync-sector-industry             # 只同步行业板块（THS）
make sync-sector-concept              # 只同步概念板块（THS，可与行业分开）
make sync-sector-bars ARGS='--start 2026-04-01'   # 只回填行业指数日线（不重抓目录/成分）
make sync-market-to-cloud             # 本地 market 公共缓存 → 云主机数据库（单事务替换+行数核对）
make index-docs ARGS='--dry-run'      # 帮助文档索引自检（不联网不写库；正式跑需要 SILICONFLOW_API_KEY）
```

> `make verify-p1` 仅覆盖一期；`verify-p2` 尚未提供（Period2-14 暂停）。二期验收使用 `test-p2` + `test-metrics` + 各 gate，并在记录中明确 SKIP。

## 各子系统专属约定

| 子系统 | AGENTS.md 位置 |
|---|---|
| **backend 跨包统一规范（新增接口三处门禁数据、分层/标度/租户/错误/迁移/门禁命令）** | `backend/AGENTS.md` |
| contracts（DTO / 枚举 / 错误码 / 常量 / Clock） | `backend/packages/contracts/AGENTS.md` |
| core（纯计算 / Scaled 族 / 零 I/O 零时间） | `backend/packages/core/AGENTS.md` |
| platform（DB / 配置 / JobQueue / 幂等 / TenantContext / 板块数据源） | `backend/packages/platform/AGENTS.md` |
| ledger（模型 / 解析器 / application / 仓储） | `backend/packages/ledger/AGENTS.md` |
| delivery（交付层：依赖边界 / 星星助手架构图 / 语义契约单一来源） | `backend/packages/delivery/AGENTS.md` |
| delivery.chat（固定图 / 理解 / 上下文 / LLM / 校验 / SSE 边界） | `backend/packages/delivery/src/stock_delivery/chat/AGENTS.md` |
| api（router / schema / deps / middlewares） | `backend/services/api/AGENTS.md` |
| worker（job handler / 心跳 / 租约 / 单飞） | `backend/services/worker/AGENTS.md` |
| frontend（api-client / web / 零口径） | `frontend/AGENTS.md` |

本文档覆盖跨层与反直觉约定；进入子系统编码前，请先看对应子系统的 AGENTS.md。
