# 人物画像后端开发设计 v1.2（半年度/年度/自定义、LLM 短评入快照、通用提示词模板与历史）

> 状态：**开发设计 v1.2（2026-12-28 最后修订）；已评审/已交付**（用户 2026-12-28 指示按任务清单执行开发，视为 H-1~H-6 批准；T-PR-00~11 已实现，证据与 SKIP 见 [任务执行记录 §7](../tasks/2026-12-28-persona-redesign-tasks.md#7-执行记录2026-12-28)）。
> 需求来源：[需求分析 v1.5](../prd/2026-12-27-persona-redesign-analysis.md)（PM 2026-12-28 确认，见 §5）、[PRD v2.8](../prd/cognitive-strategy-skill.md) §9.5/§9.6/AC-10/AC-13/AC-14、[设计预览 v2](../prd/2026-12-27-persona-redesign-preview.html)。
> 影响面：公共 period token 解析收敛；人物画像期间分类与样本门槛；`persona_build` 任务重建时生成 LLM 短评并写入 `persona_snapshot`（随 `persona_snapshot_id` 唯一）；`report_template` 通用化为 `prompt_template`（用途 `report`/`persona`）并复用提示词模板接口；画像历史接口按年/去重；迁移 `0040_prompt_template_persona_comment`；OpenAPI/API-Catalog/前端 SDK。
> 不在本文范围：前端页面实现（4 模块/四行标签/证据卡片/年度卡片/`PeriodInput` 组件改造）与真实 LLM 供应商联调。

---

## 0. 已确认决策（2026-12-28，含当日第二轮修正与最后修改：`use_llm` 不传默认 `false`）

| 编号 | 决策 | 结论 | 影响 |
|---|---|---|---|
| D-1 | 画像期间 | 仅 `half`（上半年/下半年）/`year`/`custom`；月度/季度快照不删除，读路径归一为 `custom` | `stock_contracts.strategy_persona` 新分类函数；评估分类 `classify_period` 保持月/季/年/自定义 |
| D-2 | period token | 全系统统一支持 `YYYY` / `YYYY-H1` / `YYYY-H2` / `YYYY-MM` / `YYYY-MM-DD..YYYY-MM-DD`，后端解析收敛到单一模块 | 新增 `stock_contracts.periods`；`metrics.context.parse_period_label`、`rebuild.parse_period`、chat period 解析委托之 |
| D-3 | 半年度门槛 | half：日频 40 / 买入 15 / 回合 15 / 退出 8；year：60/20/20/10；custom：5/3/3/2 | `stock_contracts.strategy_persona` 门槛字典替换 month/quarter 为 half；core 纯函数按 `period_kind` 取门槛 |
| D-4 | 短评触发与开关 | **仅重建画像时调用 LLM**；`use_llm` 为 **API-160 接口参数，不传时后端默认 `false`（关闭）**；**前端设置默认值或修改**（如默认开启/记住最近一次选择），后端不保存该开关偏好 | 删除 `persona.llm_enabled` 偏好组/`persona_prefs` 列；`PersonaRebuildIn.use_llm: bool = False`；worker 只按 job params 执行 |
| D-5 | 短评持久化与唯一性 | **LLM 短评写入 `review.persona_snapshot` 行内 `llm_comment_*` 字段**；**与 `persona_snapshot_id`（快照主键 `persona_snapshot.id`，即 API 的 `persona_id`）唯一**，1 快照 1 条 | 删除 `review.persona_comment` 独立表；迁移 0040 给 `persona_snapshot` 加列；API-158 从快照行映射 `comment`；API-159 不返回短评字段；不写日志正文 |
| D-6 | 偏好不落库 | 不新增任何 `persona` 用户偏好；设置接口不改 | 前端本地/默认策略自管；后端契约无负担 |
| D-7 | 通用提示词模板表 | `review.report_template` **重命名为 `review.prompt_template`**，新增用途字段 `purpose`（`'report' \| 'persona'`）与 `template_key`（report: `monthly`/`annual`；persona: `comment`）；`skill_hash`→`content_hash`；去掉 `is_default` 列（无行即默认）；主键 `(user_id, purpose, template_key)` | 迁移 0040 直接重命名/改列/改约束；内部开发阶段不保留旧表/旧路径兼容；`REVIEW_TABLES` 替换表名 |
| D-8 | 提示词接口复用 | 通用化原报告模板 API-125/126/127：
`GET /prompt-templates/{purpose}/{template_key}`（API-125）
`PUT /prompt-templates/{purpose}/{template_key}`（API-126，`If-Match: <content_hash>`）
`POST /prompt-templates/{purpose}/{template_key}/revert`（API-127）
统一 DTO `PromptTemplateOut/PutIn`；错误码 `REPORT_TEMPLATE_CONFLICT` → `PROMPT_TEMPLATE_CONFLICT`(412) | 删除 `/report-templates/{type}` 旧路径与 `ReportTemplateOut/PutIn`；前端报告模板页与人物提示词弹窗共用同一组接口；**不再新增 API-165~167 或 `/persona/comment-prompt`**；旧错误码与旧路径直接下线 |
| D-9 | 历史口径 | 年度归属按 `period_end` 年份；固定顺序 `上半年、下半年、年度、自定义期间1..N`；可用期次取前 4（补位）；API-159 增 `year` 与 `dedupe` 查询参数（默认保持旧行为），`sample.period_kind` 读路径归一 | 仓储 `list_history` 增过滤/去重；前端按返回日期生成卡片槽位与弹窗 |
| D-10 | 引擎版本 | 分类与门槛变化，`PERSONA_ENGINE_VERSION` 升为 `persona_engine@1.2.0`；旧快照不迁移/不删除 | 新重建生成新快照行；同期间历史由 `dedupe=true` 取最新；列入签署项 H-3 |
| D-11 | 降级与守住业务 | LLM 失败/超时/校验失败/未配置只把快照 `llm_comment_status` 写为 `unavailable` 与 `reason_code`，**不让 persona_build 失败**；标签/证据/对比/历史照常 | worker 捕获全部 LLM 异常；kill switch `PERSONA_COMMENT_ENABLED`（默认 `true`） |
| D-12 | 迁移编号 | `0040_prompt_template_persona_comment`（`down_revision="0039"`，前置 `0039_kb_helpdocs`） | 先契约后迁移后代码；不建 `persona_comment`/`persona_prompt` 表、不改 `user_setting` |

---

## 1. 需求来源与验收标准

### 1.1 需求摘要（后端相关）

1. 画像期间只有半年度（上半年 `01-01~06-30`、下半年 `07-01~12-31`）、年度（`01-01~12-31`）与自定义期间；历史遗留月/季快照按自定义期间展示。`PeriodInput` 全局新增半年度，token 统一为 `YYYY-H1`/`YYYY-H2`，后端做 period 解析口径收敛。
2. LLM 短评：系统提示词固定 + 用户提示词（默认模板 + 用户可改，复用通用 `prompt_template` 表与通用提示词接口）+ 画像上下文；仅在**重新生成画像**时调用 LLM；是否开启为 **API-160 参数 `use_llm`**，由**前端设置默认值或修改**，后端不持久化该开关；**短评写入 `persona_snapshot` 行内**，与 `persona_snapshot_id` 唯一；`GET /persona` 返回 `comment` 状态与正文（若 `ok`）但不调用 LLM；LLM 不可用/超时/校验失败降级「LLM 服务不可用」；未生成提示「还没有生成短评」。
3. 通用提示词模板：`report_template` → `prompt_template`，新增用途字段 `purpose`（目前 `report` / `persona`）；加载/修改/恢复默认接口复用并通用化；内部开发阶段**不考虑兼容下线**（旧路径/旧表/旧错误码直接替换）。
4. 历史年度卡片：按 `period_end` 年份归卡，固定顺序取前 4 个（缺少不显示、允许后项补位）；总数 > 4 弹窗展示全部；同期间多次重建只展示最新；遗留月/季按自定义期间编号。
5. 页面 4 模块与排版由前端承接；后端保证字段与口径。

### 1.2 可失败的验收标准（后端）

| ID | 验收标准 | 取证方式 |
|---|---|---|
| B-AC-1 | `parse_period_token` 支持 `YYYY`、`YYYY-H1`、`YYYY-H2`、`YYYY-MM`、`YYYY-MM-DD..YYYY-MM-DD`；H1/H2 返回精确闭区间与 `kind=half`；非法/未来/超 366 天自定义全部 `INVALID_PERIOD`；既有 token 行为不变 | contracts 单测 + metrics/rebuild 回归 |
| B-AC-2 | `classify_persona_period` 上半年/下半年→`half`、整年→`year`、其余（含月/季/遗留）→`custom`；评估 `classify_period` 仍返回 `month/quarter/year/custom` 且结果不变 | contracts/core 单测 + 回归断言 |
| B-AC-3 | 半年度门槛生效：日频 39 不足/40 可判定，买入/回合 14/15，退出 7/8；年度 60/20/20/10 与自定义 5/3/3/2 不变；`PERSONA_ENGINE_VERSION="persona_engine@1.2.0"` | `tests/unit/core/test_strategy_persona.py` 边界用例 |
| B-AC-4 | API-160 `use_llm` 为可选 bool：**不传时后端默认 `false`**（不报错、不调用 LLM）；非 bool → 422；`use_llm=false` 时 worker 不调用 LLM、快照 `llm_comment_status=disabled`、API-158 `comment.status=disabled`；`use_llm=true` 且 LLM 正常：调用 1 次、`persona_snapshot.llm_comment_status=ok` + text、重复 GET 不再调用 LLM | API + worker 集成测试（FakeProvider 计数）。注：`PersonaRebuildIn.use_llm: bool = False` |
| B-AC-5 | 重建成功但 LLM 失败/超时/校验失败/未配置：job 仍 `succeeded`，快照与标签/证据完整；同快照行 `llm_comment_status=unavailable` 且 `reason_code` 命中白名单；再次重建成功后同一 `persona_snapshot_id` 行更新为 `ok`（`persona_snapshot` 不新增重复短评记录） | 集成测试 + SQL 行数/列断言 |
| B-AC-6 | API-158 `comment` 四态齐全：`ok`（正文）/`disabled`/`unavailable`/`not_generated`（旧快照默认）；`comment` 从 `persona_snapshot` 行映射且不出现在 API-159 历史项；跨账号读不到他人快照/评论，admin 403 | API 隔离矩阵 + 契约测试 |
| B-AC-7 | API-158/159/160 与设置接口均无 `persona.llm_enabled` / `persona_prefs` 偏好字段（开关仅随 API-160 参数进 job params；后端 DB 不存该开关） | 契约/设置接口/表结构断言 |
| B-AC-8 | 通用提示词 API：`GET /prompt-templates/{purpose}/{template_key}` 对 `report/monthly`、`report/annual`、`persona/comment` 均返回 `purpose/template_key/content/default_content/content_hash/is_default/variables/system_prompt/max_length/updated_at`；`PUT` 缺 `If-Match` 422、过期 412 `PROMPT_TEMPLATE_CONFLICT`、空/超长/未知占位符/无上下文占位符 422；`revert` 幂等回默认；persona `system_prompt` 固定只读；跨用户隔离、admin 403；旧 `/report-templates/*` 不再存在 | API 测试 + 单测 |
| B-AC-9 | API-159 支持 `year`（按 `period_end` 年份）与 `dedupe=true`（同 `(period_start,period_end)` 仅返回 `computed_at` 最新一条）；无新参数行为与旧版一致；旧 month/quarter 行 `sample.period_kind` 归一为 `custom` | API 测试 + 种子数据 |
| B-AC-10 | 迁移 `0040_prompt_template_persona_comment`：`report_template` 重命名为 `prompt_template`（`purpose/template_key/content_hash`、复合 PK `(user_id,purpose,template_key)`、CHECK、RLS 保留）并删除 `is_default`；`persona_snapshot` 新增 `llm_comment_*` 列/CHECK/默认 `not_generated`；down 可逆回 `0039_kb_helpdocs`；`REVIEW_TABLES`、RLS 门禁通过 | 迁移 up/down/up 测试 + `gate_rls_coverage` |
| B-AC-11 | 无 float/无 wall-clock：新增/修改 contracts/core 无 I/O、时间由入参 `today`/Clock 注入；仓储显式 `user_id`；报告模板既有生成链路改走通用模板加载后回归通过；`make lint` / `make typecheck` / `make test-p2` / `make api-snapshot` + `make api-check` 全绿 | 门禁输出 |

---

## 2. 当前实现事实与文档冲突（2026-12-28 核实）

| 事实 | 与本需求的差距 |
|---|---|
| `stock_contracts.strategy_eval.classify_period` 返回 `month/quarter/year/custom`，被评估样本门槛与人物画像构建共用 | 画像需 `half/year/custom`；评估不能改语义。新增画像专用分类并替换 persona 调用 |
| `stock_contracts.strategy_persona` 门槛字典为 `month/quarter/year/custom`（10/20/60/5、5/10/20/3、5/10/20/3、3/5/10/2），引擎 `persona_engine@1.1.0` | 替换为 `half/year/custom`（40/15/15/8 等）；升引擎版本；core 纯函数按字典读取无需改公式 |
| `stock_core.strategy_persona` 按 `period_kind` 取门槛；单测用 `quarter` | 更新为 `half` 并补边界用例 |
| period token 解析分散：`metrics.context.parse_period_label`（`YYYY-MM`/`YYYY`/自定义 ≤366 天；`Period.kind` 仅 month/year/custom）、`rebuild.parse_period` 委托前者、chat 侧另有解析；均不支持 `YYYY-H1/H2` | 新增统一 `stock_contracts.periods`，删除重复实现并全部委托；`PeriodKind` 增 half，`Period.cacheable = kind != "custom"` |
| `stock_review.application.persona.build_and_store_persona` 组装快照并 `upsert_snapshot`；`run_persona_job(queue, session, job, clock)` 只读 `period_start/period_end`，不调用 LLM | 增加 `use_llm` job 参数、注入评论生成器、生成后把短评列写入 `persona_snapshot` 同一行（随快照 id 唯一） |
| `review.persona_snapshot`（0037）：PK `id: UUID`；列含 `status/engine_version/features_version/inputs_hash/sample/dimensions/tags/comparison/missing/computed_at`；唯一键 `(user_id,period_start,period_end,engine_version,inputs_hash)`；RLS tenant_isolation；无短评列 | 0040 增加 `llm_comment_status/text/reason_code/prompt_hash/prompt_version/provider/model/generated_at` 及 CHECK；旧行默认 `not_generated` |
| `review.report_template`（0029）：PK `(user_id, type)`，`type in ('monthly','annual')`，`skill_hash/content/is_default/updated_at`；`ReportTemplateRepository.get/upsert/delete(user_id, report_type)`；默认模板 `stock_platform.report_templates.load_default_template(config/report_templates/{monthly,annual}.md)` + `compute_skill_hash` | 0040 重命名 `prompt_template`、加 `purpose`、改 `template_key/content_hash`、去 `is_default`；仓储泛化为 `PromptTemplateRepository(user_id, purpose, template_key)`；默认注册表覆盖 report+persona；报告生成/报告模板页/测试同步迁移，旧路径 `/report-templates/{type}`、`ReportTemplateOut/PutIn`、`REPORT_TEMPLATE_CONFLICT` 直接下线（内部开发无兼容） |
| 报告模板路由 `routers/report_templates.py`：GET/PUT/POST revert `/report-templates/{type}`，`If-Match: skill_hash`，max_length 由 `REPORT_TEMPLATE_MAX_CHARS` 限制，412 `REPORT_TEMPLATE_CONFLICT` | 改为 `/prompt-templates/{purpose}/{template_key}` 通用路由；DTO/错误码通用化；persona 校验占位符/上下文；不新增 `/persona/comment-prompt` |
| `platform.models.UserSetting` 有 `llm_prefs/report_auto_prefs` 等；`stock_contracts.preferences` 管 JSONB 组 | **不新增 persona 偏好**；开关由前端管理并作为 API-160 参数传入 |
| API-158/159/160：`PersonaOut{snapshot,missing}`；API-159 游标 `(computed_at,id)` 倒序返回完整快照（limit 1..200）；API-160 仅 `{period_start,period_end}` 入队 `persona_build`（`scope_key=user:persona` 单飞） | API-158 增 `comment` 映射快照列；API-159 增 `year`/`dedupe` + `period_kind` 归一；API-160 增 `use_llm`（可选，缺省 `false`）入 job params |
| worker `_resolve_report_llm(services, session, user_id)` 路由 `llm_prefs`；`LlmProvider.complete_messages(purpose, messages, max_tokens, json_mode)`；`LlmError(DegradeReason)`；报告把原始 request/response 写 `chat_llm_call` | 人物短评复用 provider 与 DegradeReason，但**不写 `chat_llm_call`/不落提示词与正文日志**，只记元数据；worker 注入 `PersonaCommentGenerator`（delivery 不依赖 review） |
| `stock_delivery.chat.validator` 提供 `sanitize` 与 `validate(answer, claims, citations, allow_tokens)`（含 `_BANNED` 建议词/未知数字校验） | 人物短评复用并叠加人物禁用/预测/人格评价正则、长度 1..300、Markdown 形态拒绝 |
| 现有用户数据重置 API-110 清理 ledger/review 数据；`persona_snapshot` 随用户删除 | 重置清理需覆盖 `prompt_template`（含 purpose=persona 行）与 `persona_snapshot`（已含短评列） |
| 旧文档（分析 v1.3/PRD v2.6/设计 v1.0）曾写：偏好 `persona.llm_enabled`、独立表 `persona_comment`、`persona_id` 唯一、新 API-165~167、`persona_prompt` 表 | 2026-12-28 第二轮 PM 修正：开关为接口参数由前端设默认；短评写入 `persona_snapshot` 且与 `persona_snapshot_id` 唯一；`report_template` 通用化为 `prompt_template` 并复用提示词接口；本文与 PRD v2.8/分析 v1.5 已同步，旧口径废弃 |

**口径消解**：

1. **「不保存」→ 写入 `persona_snapshot`**：最新 PM 修正明确短评写入快照行，天然与 `persona_snapshot_id` 唯一（1 行 1 条），不再建独立短评表；不进入 API-159 历史列表、不写日志正文。
2. **开关默认值**：原「无记录默认开启/最近一次选择」改由**前端**承担默认值管理与修改，后端只接收 API-160 `use_llm`（**不传时后端默认 `false`**）；后端不存用户偏好、无 `user_setting.persona_prefs`。
3. **提示词模板通用化**：不再有 `review.persona_prompt` 表与 `/persona/comment-prompt` 接口；`prompt_template.purpose='persona', template_key='comment'` 存用户提示词覆盖，系统提示词与默认用户提示词由常量/默认注册表提供，`system_prompt` 在 GET 响应只读返回。
4. **旧路径直接下线**：`/report-templates/{type}`、`ReportTemplateOut/PutIn`、`skill_hash`（模板 API 字段）、`is_default`（表列）、`REPORT_TEMPLATE_CONFLICT` 均在本次一并替换；报告生成与报告模板前端同版本切换。

---

## 3. 业务口径、公式、状态与边界

### 3.1 统一 period token（`stock_contracts.periods`，零依赖纯函数）

```text
PeriodRange(label: str, start: date, end: date, kind: Literal["half","year","month","custom"])

parse_period_token(raw, *, today) -> PeriodRange:
  1) strip；空串/非法 → ApiError(ErrorCode.INVALID_PERIOD)
  2) `YYYY-MM-DD..YYYY-MM-DD`（恰一个 `..`）：
       from > to / start > today / (end-start).days+1 > 366 → INVALID_PERIOD（沿用 CUSTOM_MAX_DAYS=366）
       kind=custom, label 原样
  3) `^\d{4}$`（年 ≥1970、不能未来年）→ 01-01..12-31, kind=year
  4) `^(\d{4})-H([12])$`（仅大写 H）：
       H1: 01-01..06-30；H2: 07-01..12-31；start > today 所在月首日 → INVALID_PERIOD（未来半年度）；
       label 规范为 YYYY-H1/YYYY-H2，kind=half
  5) `^(\d{4})-(\d{2})$`（月 01..12、不能未来月）→ 月初..月末, kind=month
  6) 其它 → INVALID_PERIOD（错误信息列出五种合法格式）

period_token_for(start, end) -> str:
  完整自然年 → "YYYY"；恰为 H1/H2 → "YYYY-H1"/"YYYY-H2"；完整单月 → "YYYY-MM"；其它 → "start..end"
```

- 收敛点：`metrics.context.parse_period_label`、`application.rebuild.parse_period`、chat 期间归一、insights/报告期间解析统一调用 `parse_period_token`；删除重复字符串解析。`Period.kind` 增 `half`，`cacheable = kind != "custom"`。
- 评估/规则 `classify_period` 保持 `month/quarter/year/custom`；半年 token 进入评估按 `custom` 口径（沿用现有自定义门槛，不改评估语义）。
- 画像分类与读路径归一：

```text
classify_persona_period(start, end) -> Literal["half","year","custom"]:
  同一年 01-01..06-30 或 07-01..12-31 → "half"
  同一年 01-01..12-31 → "year"
  其它（含月/季/任意区间/跨年）→ "custom"
  start > end → ValueError

PersonaSampleOut.period_kind 始终由 classify_persona_period(period_start, period_end) 计算输出（不信任 DB 旧值）；
旧月/季行读为 custom，DB 行不改写。
```

### 3.2 人物画像样本门槛（唯一来源 `stock_contracts.strategy_persona`）

| 字典 | half | year | custom |
|---|---|---|---|
| `DAILY_SAMPLE_MIN`（仓位/集中度/行业，日频） | 40 | 60 | 5 |
| `ENTRY_SAMPLE_MIN`（入场时机，买入） | 15 | 20 | 3 |
| `TRADE_SAMPLE_MIN`（决策倾向/持有耐心/风险特征） | 15 | 20 | 3 |
| `EXIT_SAMPLE_MIN`（亏损/盈利退出风格，清仓） | 8 | 10 | 2 |

- 知行一致度不变：`M ≥ 3`、覆盖 `≥ 50%`、符合 `≥ 70%`。
- `PERSONA_ENGINE_VERSION` v1.1.0 → `persona_engine@1.2.0`（`inputs_hash` 含引擎版本，旧快照不覆盖；同期间重建生成新行）。
- 历史快照不重算、不删除。

### 3.3 通用提示词模板（`review.prompt_template` + 默认注册表）

**表结构（`review.prompt_template`，迁移自 `review.report_template`）**：

| 列 | 类型/约束 |
|---|---|
| `user_id` | UUID，FK `platform.user(id) ON DELETE CASCADE`，PK 组成 |
| `purpose` | VARCHAR(16) NOT NULL，CHECK `purpose IN ('report','persona')`，PK 组成 |
| `template_key` | VARCHAR(32) NOT NULL，PK 组成；CHECK `(purpose='report' AND template_key IN ('monthly','annual')) OR (purpose='persona' AND template_key='comment')` |
| `content` | TEXT NOT NULL（用户覆盖正文；无行即用默认） |
| `content_hash` | VARCHAR(80) NOT NULL（`sha256(content utf-8)` 64 hex，沿用 `compute_skill_hash` 算法改名） |
| `updated_at` | TIMESTAMPTZ NOT NULL DEFAULT now() |

- 主键 `(user_id, purpose, template_key)`；无 `is_default` 列（`is_default = 行不存在`）；RLS/GRANT 随旧表重命名保留（迁移验证）。
- **默认模板与校验注册表**（`stock_contracts.prompts` 提供常量/校验，`stock_platform.prompt_templates` 提供加载）：

| purpose | template_key | 默认内容来源 | `variables` | `system_prompt` | `max_length` | PUT 校验 |
|---|---|---|---|---|---|---|
| `report` | `monthly` | `config/report_templates/monthly.md`（沿用 `load_default_template`） | `[]` | `null` | `REPORT_TEMPLATE_MAX_CHARS` | 非空 + 长度（沿用现有） |
| `report` | `annual` | `config/report_templates/annual.md` | `[]` | `null` | `REPORT_TEMPLATE_MAX_CHARS` | 非空 + 长度 |
| `persona` | `comment` | `PERSONA_COMMENT_DEFAULT_USER_PROMPT`（contracts 常量） | `["period","tags","sample","evidence","missing"]` | `PERSONA_COMMENT_SYSTEM_PROMPT`（固定只读） | `PERSONA_PROMPT_MAX_CHARS=4000` | 非空、≤4000、仅白名单占位符（允许 `{{ name }}`）、至少含一个上下文占位符（`tags/sample/evidence/missing`）、拒绝未闭合 `{{` |

- 人物提示词常量（`stock_contracts.prompts` 或 `strategy_persona` 再导出；单一来源）：
  - `PERSONA_COMMENT_PROMPT_VERSION = "persona_comment@3"`
  - `PERSONA_COMMENT_PLACEHOLDERS = ("period","tags","sample","evidence","missing")`
  - `PERSONA_COMMENT_MAX_CHARS = 300`（输出硬上限；提示词要求 ≤200）
  - `PERSONA_PROMPT_MAX_CHARS = 4000`
  - `PERSONA_COMMENT_SYSTEM_PROMPT`（固定）：

```text
你是交易行为复盘助手，负责把本期人物画像的确定性标签、样本与证据，写成一段像老练复盘搭档当面聊天的口语化解读。
必须遵守：
1. 只使用用户消息中提供的画像上下文，不得编造未给出的数字、标签或结论；
2. 禁止评分、排名、风格好坏评价、人格评价、买卖建议、目标价、收益预测或承诺；
3. 样本不足的维度必须明确说明“本期样本不足，暂不判断”；
4. 语气自然、生动、口语化，可以用“你”称呼本人：先用一句人话点出本期最突出的交易特点，再用关键标签或数字作证，必要时打个贴切的比方，不要逐项复述数据或照抄标签列表；
5. 不输出 Markdown 标题、列表或链接；不超过 300 字。
```

  - `PERSONA_COMMENT_DEFAULT_USER_PROMPT`（默认用户提示词）：

```text
请基于以下本期画像信息，写一段像老友复盘聊天一样的口语化中性短评（不超过 300 字）。
开头先用一句有画面感的人话点出本期最突出的交易特点；中间挑 1~2 个最有代表性的维度，用标签或关键数字自然带出，不要把全部维度挨个报一遍；最后可以轻轻提一句样本不足或值得注意的反差，但不要下好坏评价，也不要给操作建议。请用“你”来称呼本人，避免写成数据汇报或标签清单：
【期间】{{period}}
【状态与样本】{{sample}}
【中性标签】{{tags}}
【证据】{{evidence}}
【缺失与样本不足】{{missing}}
```

  - 提示词渲染占位符值（确定性、纯文本）：
    - `{{period}}`：`2026 年上半年（2026-01-01 ~ 2026-06-30）`
    - `{{sample}}`：`交易日 118；买入 16；清仓 15；回合 15；旗标 20；规则可判定 2；规则数据覆盖 60%；可判定维度 8/10；状态 ok`
    - `{{tags}}`：逐维 `仓位水平=仓位适中（样本数60）；…；知行一致度=样本不足（样本数2，不足3）`
    - `{{evidence}}`：逐维证据 `key=value`（标度整数原样字符串；长文本单块 ≤800 字符并追加 `…`）
    - `{{missing}}`：`missing` 码列表（无则「无」）
    - 用户消息总长 > 3000 字符时截断证据块并保留标记；不引入账本原文/备注/敏感信息；渲染后仍含未知 `{{...}}` → 降级 `VALIDATION_FAILED`。

### 3.4 LLM 短评字段（写入 `review.persona_snapshot`，随 `persona_snapshot_id` 唯一）

**`review.persona_snapshot` 新增列（迁移 0040）**：

| 列 | 类型/约束（默认/CHECK） |
|---|---|
| `llm_comment_status` | VARCHAR(16) NOT NULL DEFAULT `'not_generated'`，CHECK `in ('ok','disabled','not_generated','unavailable')` |
| `llm_comment_text` | TEXT NULL，CHECK `(status='ok' AND text IS NOT NULL AND char_length(text) BETWEEN 1 AND 300) OR (status<>'ok' AND text IS NULL)` |
| `llm_comment_reason_code` | VARCHAR(64) NULL，CHECK `(status='unavailable' AND reason_code IS NOT NULL) OR (status<>'unavailable' AND reason_code IS NULL)` |
| `llm_comment_prompt_hash` | VARCHAR(64) NULL（当时生效用户提示词 hash） |
| `llm_comment_prompt_version` | VARCHAR(32) NULL（固定 `persona_comment@3`） |
| `llm_comment_provider` / `llm_comment_model` | VARCHAR(64) / VARCHAR(128) NULL |
| `llm_comment_generated_at` | TIMESTAMPTZ NULL，CHECK `(status='ok') = (generated_at IS NOT NULL)` |

- **唯一性**：短评即快照列的 1:1 属性，随 `persona_snapshot.id`（本文称 `persona_snapshot_id`，API 返回字段 `persona_id`）唯一；不存在独立表、无法产生多条；`ON CONFLICT (user_id,period_start,period_end,engine_version,inputs_hash) DO UPDATE` 同时覆盖维度与短评列。
- 状态语义：

| `llm_comment_status` | 触发 | `text` | `reason_code` | `generated_at` |
|---|---|---|---|---|
| `not_generated` | 迁移默认/旧快照/未执行带短评的重建 | `NULL` | `NULL` | `NULL` |
| `ok` | 重建且 `use_llm=true`，LLM 返回并通过校验 | 正文 1..300 字符 | `NULL` | `clock.now()` |
| `disabled` | 重建且 `use_llm=false` | `NULL` | `NULL` | `NULL` |
| `unavailable` | 重建且 `use_llm=true`：kill switch 关 / 未配置 / 调用失败 / 超时 / 校验失败 | `NULL` | 白名单：`LLM_DISABLED`、`LLM_NOT_CONFIGURED`、`LLM_UNAVAILABLE`、`LLM_TIMEOUT`、`LLM_RATE_LIMITED`、`LLM_AUTH_FAILED`、`LLM_BAD_RESPONSE`、`LLM_CONTENT_FILTER`、`VALIDATION_FAILED` | `NULL` |

- 重建流程（在 `run_persona_job` 主事务内）：
  1. 读 job params `use_llm`（bool，缺省/不传按 `false`；API-160 入队时写入）；
  2. 计算快照（新分类/门槛/引擎版本 v1.2.0），得到快照对象与 `snapshot_id`（`persona_snapshot.id`）；
  3. 安全点：若任务已请求取消 → 回滚/不落库，`cancelled`，**不调用 LLM**；
  4. `use_llm=false` → 短评列 `disabled`；
  5. `use_llm=true`：
     - kill switch `settings.persona_comment_enabled=false` 或生成器未注入 → `unavailable/LLM_DISABLED` 或 `LLM_NOT_CONFIGURED`；
     - 读生效用户提示词（`prompt_template` 中 `user_id,purpose='persona',template_key='comment'`，无行用默认用户提示词）；渲染 messages（system 固定 + user 渲染）；
     - `await asyncio.wait_for(generator.generate(...), timeout=settings.persona_comment_timeout_seconds)`（默认 15s）；
     - 成功且校验通过 → `ok` + text + prompt_hash/version + provider/model + generated_at；失败 → 对应 `unavailable/reason_code`；
     - 任何异常都转换为短评状态，不向 job 抛出；
  6. 单次 upsert `persona_snapshot`（维度 + 样本 + 短评列同语句），job 结果增加 `comment_status`；audit `persona.build` meta 增加 `use_llm`、`comment_status`（不含正文/提示词）。
- **API-158 读映射**（只读，不调用 LLM）：
  ```text
  row = persona_snapshot...
  comment = {"status": row.llm_comment_status,
             "text": row.llm_comment_text,
             "reason_code": row.llm_comment_reason_code,
             "generated_at": row.llm_comment_generated_at}
  ```
  （`snapshot is None` → `comment=None`；不额外查询其他表）
- **API-159**：列表项 schema 不含 `comment`/`llm_comment_*`，保持历史列表轻量；`snapshot.sample.period_kind` 归一。
- 重试/缓存：GET 不重生成；无自动重试；用户重试/生成按钮触发带 `use_llm=true` 的 `POST /persona/rebuild`；同快照重建覆盖同一行短评列。
- 提示词改动不追溯历史快照；`llm_comment_prompt_hash` 记录生成时生效模板 hash（仅内部排障，不返回前端）。

### 3.5 输出校验（`stock_delivery/strategy/persona_comment.py`）

```text
validate_persona_comment(raw, *, snapshot_context) -> (ok: bool, fail_code: str | None):
  1) cleaned = sanitize(raw).strip()                     # 复用 chat.validator.sanitize（去 HTML/URL）
  2) 1 <= len(cleaned) <= 300，否则 "length"
  3) 禁用/越界正则（只匹配建议/指令、预测/承诺、人格评价组合，不裸词封禁标签词「回调买入/追涨倾向/止损」）：
     - 建议/指令："建议(买入|卖出|加仓|减仓|清仓|止损|止盈|换股|抄底|追涨)"、
       "(应该|必须|需要)(买入|卖出|加仓|减仓)"、"目标价"、"全仓"、"梭哈"
     - 预测/承诺："必涨"、"必跌"、"稳赚"、"保证收益"、"大概率上涨"、"明天会涨"、"胜率"
     - 人格/能力："优秀"、"很差"、"韭菜"、"赌徒"、"纪律差"、"能力差"、"能力不行"、"最佳风格"、"最强风格"
     - Markdown 标题/列表前缀（`^#{1,6} `、`^\s*[-*+]\s+`、`^\s*\d+\.\s+`）
  4) 数字白名单：复用 chat.validator.validate(answer=cleaned, claims=(), citations=(),
     allow_tokens=context_allow_tokens)；allow_tokens 来自渲染上下文（年份/日期、样本数、证据标度整数及其归一形式）
  5) 失败统一映射 VALIDATION_FAILED（不向客户端暴露具体命中词）
```

### 3.6 历史年度卡片数据口径（后端支撑）

- 年度归属 `year = period_end.year`；同 `(period_start, period_end)` 仅保留 `computed_at` 最新（并列取 `id` 最大）；`dedupe=true` 由 SQL 完成。
- 排序（前端/消费者共用）：同年度 `上半年`（01-01..06-30）→ `下半年`（07-01..12-31）→ `年度` → 其它全部 `custom`（按 `period_end` 降序、`period_start` 降序、`computed_at` 降序）编号 `自定义期间1..N`。
- 展示：排序后取前 4 个（缺项不占位、允许后项补位）；总数 > 4 显示「查看全部 N 期」弹窗。
- 旧月/季快照：`classify_persona_period` 为 `custom`（如 `02-01~03-01` 显示为自定义期间），展示实际起止日期。
- `sample.period_kind` 归一在 API 序列化层完成（`half/year/custom`）。

### 3.7 开关与偏好（不落库）

- API-160 `PersonaRebuildIn`：`use_llm: bool = False` **可选，不传时后端默认 `false`（关闭，不调用 LLM）**；`null`/非 bool → 422；job params 记录 `use_llm`（用于任务执行与幂等 hash，不属于用户偏好表）。
- 前端负责默认值（如本地记录最近一次选择/无记录默认开启）与修改，并由请求参数传入；后端设置接口/用户表**不新增** `persona` 偏好或列。
- 历史快照的 `llm_comment_status` 可供前端展示；但"下次默认开关"不由后端派发。

---

## 4. 架构边界与数据流

### 4.1 分层与模块归属

```text
stock_contracts
  periods.py                 新增：PeriodRange / parse_period_token / period_token_for（纯函数，stdlib + errors）
  prompts.py                 新增：PromptPurpose/PromptTemplateKey 常量；PERSONA_COMMENT_SYSTEM_PROMPT /
                             PERSONA_COMMENT_DEFAULT_USER_PROMPT / 占位符 / 长度；compute_prompt_hash；
                             validate_prompt_content(purpose, template_key, content)（纯函数）
  strategy_persona.py        门槛字典改 half/year/custom；classify_persona_period；
                             PERSONA_ENGINE_VERSION=1.2.0
  errors.py                  REPORT_TEMPLATE_CONFLICT → PROMPT_TEMPLATE_CONFLICT（412），旧码删除
stock_core
  strategy_persona.py        复用新门槛字典；无公式变化；单测改 half 并补边界
stock_platform
  prompt_templates.py        （由 report_templates.py 通用化/重命名）默认模板描述符注册表：
                             report/monthly、report/annual（读 config/report_templates/*.md）
                             persona/comment（来自 contracts.prompts 常量 + system_prompt + variables）
                             统一 hash/长度/校验入口；不再保留旧 report_templates 公共 API
  models.py                  仅 UserSetting 不动（无 persona_prefs）
stock_review
  models.py                  ReportTemplate → PromptTemplate（__tablename__="prompt_template"，purpose+template_key 复合 PK）
                             PersonaSnapshot 增加 llm_comment_* 列；REVIEW_TABLES 用 prompt_template
  repositories/report.py     ReportTemplateRepository → PromptTemplateRepository.get/upsert/delete(user_id, purpose, template_key)
  repositories/persona.py    build_and_store_persona upsert 包含 llm_comment_*；list_history 增 year/dedupe
  application/persona.py     run_persona_job(..., comment_generator=None) 按 job params use_llm 生成短评列并随快照 upsert；
                             不再有 persona_prompt 相关应用函数（提示词统一走通用模板应用服务）
  application/prompt_templates.py  新增/泛化：get/put/revert_prompt_template（purpose+template_key 校验、If-Match、
                             prompt_template 读写、审计）
stock_delivery
  strategy/persona_comment.py  新增 PersonaCommentGenerator（渲染/调用/校验/reason_code 映射）；
                               不依赖 review；不写 chat_llm_call；只记元数据日志
stock_api
  schemas.py                 PersonaCommentOut / PersonaOut.comment / PersonaRebuildIn.use_llm: bool = False /
                             PromptTemplateOut/PromptTemplatePutIn（删除 ReportTemplateOut/PutIn）
  routers/report_templates.py → prompt_templates.py：/prompt-templates/{purpose}/{template_key}（GET/PUT/revert）
  routers/strategies.py      API-158 映射快照短评列为 comment；API-159 新查询参数；API-160 将 use_llm 入 job params
stock_worker
  handlers.py                `_persona_build` 注入 PersonaCommentGenerator（复用 `_resolve_report_llm`）；
                             `persona_comment_enabled=false` 时不注入/传 None
  report_generate            （回归）模板加载改走 PromptTemplateRepository(purpose="report", template_key=type)
```

**依赖方向**：`stock_delivery` 不 import `stock_review`；`stock_review` 不 import `stock_delivery`（评论生成器以回调/Protocol 在 worker 注入）；contracts/platform 不依赖 api/worker。import-linter 保持 KEPT。

### 4.2 重建画像 + 短评数据流

```text
POST /persona/rebuild {period_start, period_end, use_llm?: bool = false}   (Idempotency-Key 必填)
  → API 校验日期、admin 403、非 bool/null 422；不传 use_llm 按 false 入队
  → JobQueue.enqueue(kind="persona_build", scope_key=f"{user_id}:persona",
                     params={period_start, period_end, use_llm})
  → 202 + Location
worker _persona_build:
  resolve provider（llm_prefs → services.llm_factory / services.llm）；若 kill switch 关 → generator=None
  run_persona_job(queue, session, job, clock, comment_generator=generator)
    ├─ 计算快照（classify_persona_period / 新门槛 / engine@1.2.0）
    ├─ 取消安全点（取消 → 不调用 LLM、不落库、cancelled）
    ├─ 按 use_llm 生成短评结果（disabled / ok / unavailable/reason_code；异常全部捕获）
    └─ upsert persona_snapshot（维度 + 样本 + llm_comment_* 同一行）→ job succeeded(result 含 comment_status)
GET /persona?period_start&period_end
  → 取快照（或 latest）→ 直接映射行内 llm_comment_* 为 PersonaOut.comment → 不调用 LLM、不查独立表
```

### 4.3 通用提示词模板数据流

```text
GET /prompt-templates/{purpose}/{template_key}
  → 校验 purpose/template_key 组合合法（否则 422/404）
  → 读 prompt_template(user_id,purpose,template_key)
  → 描述符（platform.prompt_templates）提供 default_content / variables / system_prompt / max_length
  → 返回 PromptTemplateOut{purpose,template_key,content,default_content,content_hash,is_default,
                           variables,system_prompt,max_length,updated_at}
  → report：content=skill.md 默认或用户覆盖；persona：content=用户提示词默认或覆盖，system_prompt 固定只读
PUT /prompt-templates/{purpose}/{template_key}   If-Match: <content_hash>   {content}
  → 缺 If-Match 422；validate_prompt_content(purpose,key,content) 失败 422
  → 当前生效 hash == If-Match 才 upsert prompt_template(content, content_hash=compute_prompt_hash)；
    否则 412 PROMPT_TEMPLATE_CONFLICT
  → 审计 prompt_template.update（purpose, template_key, content_hash, length；不含正文）→ 返回新视图
POST /prompt-templates/{purpose}/{template_key}/revert
  → delete 用户行（不存在也 200）→ 审计 → 返回默认视图（幂等）
```

### 4.4 历史查询数据流

```text
GET /persona/history?limit=50&cursor=&year=2026&dedupe=true
  → repo.list_history(user_id, limit, cursor, year=None|int, dedupe=bool)
      year != None → WHERE EXTRACT(YEAR FROM period_end) = :year
      dedupe=true → 子查询 DISTINCT ON (period_start, period_end)
                     ORDER BY period_start, period_end, computed_at DESC, id DESC
                     外层按 computed_at DESC, id DESC + cursor + limit+1
      dedupe=false → 现有 SQL 不变
  → 序列化 sample.period_kind = classify_persona_period(...)（half/year/custom）；不输出 llm_comment_*
  → PersonaPageOut{items, next_cursor}
```

---

## 5. API / DB / 前端契约差异

### 5.1 端点变更总览

| API | 变更 | 请求 | 响应/状态 | 错误码 |
|---|---|---|---|---|
| API-158 `GET /persona` | 响应新增 `comment`（映射 `persona_snapshot.llm_comment_*`）；`sample.period_kind` 归一；**无 LLM 调用** | 不变（`period_start/period_end` 可选） | `PersonaOut{snapshot, comment, missing}`；200 | 现有 `INVALID_PERIOD`/`NOT_FOUND`/admin 403 不变 |
| API-159 `GET /persona/history` | 新查询 `year`、`dedupe`（默认 `false` 保持旧行为）；`sample.period_kind` 归一；**不返回短评列** | `limit` 1..200、`cursor`、`year` 1970..2100 可选、`dedupe` bool 默认 false | `PersonaPageOut{items, next_cursor}`；item 结构不变 | 越界/坏游标 422 |
| API-160 `POST /persona/rebuild` | body 新增 `use_llm: bool = False`（可选，不传后端默认 `false`）；入队 params 含 `use_llm`；job result 增 `comment_status` | `{period_start, period_end, use_llm?}` + `Idempotency-Key` | 202 `PersonaRebuildAccepted` + `Location`；同键同参重放 `Idempotency-Replayed`；同 scope 在途同参复用 `X-Job-Reused` | 非 bool/`null`/期间倒置 422（不传 `use_llm` 不报错，按 `false`）；在途参数不同 409 `JOB_ALREADY_RUNNING`；缺幂等键 422 |
| API-125 `GET /prompt-templates/{purpose}/{template_key}` | **路径/语义通用化**（原 `/report-templates/{type}` 下线） | path：`purpose` (`report`\|`persona`)、`template_key`（report: `monthly`\|`annual`；persona: `comment`） | 200 `PromptTemplateOut` | 非法组合 422；admin 403 |
| API-126 `PUT /prompt-templates/{purpose}/{template_key}` | **通用化**（原 `/report-templates/{type}` 下线） | `If-Match: <content_hash>` + `{content}` | 200 `PromptTemplateOut` | 缺头 422、校验失败 422、过期 412 `PROMPT_TEMPLATE_CONFLICT`、admin 403 |
| API-127 `POST /prompt-templates/{purpose}/{template_key}/revert` | **通用化**（幂等） | 无 body | 200 `PromptTemplateOut`（默认视图） | 非法组合 422；admin 403 |
| ~~`/persona/comment-prompt` / API-165~167~~ | **不建设**（复用 API-125~127） | — | — | — |
| 设置接口（现有） | **无变更**（不新增 `persona` 偏好；开关不入偏好） | — | — | — |

### 5.2 DTO（`stock_api/schemas.py`）

```python
class PersonaCommentOut(StrictModel):
    status: Literal["ok", "disabled", "not_generated", "unavailable"]
    text: str | None = None
    reason_code: str | None = None
    generated_at: datetime | None = None

class PersonaOut(StrictModel):
    snapshot: PersonaSummaryOut | None
    comment: PersonaCommentOut | None = None
    missing: list[PersonaMissingOut] = Field(default_factory=list)

class PersonaRebuildIn(StrictModel):
    period_start: date
    period_end: date
    use_llm: bool = False  # 可选：不传默认 false（关闭）；前端默认值/修改后传入；后端不保存偏好

class PromptTemplateOut(BaseModel):
    purpose: Literal["report", "persona"]
    template_key: str
    content: str
    default_content: str
    content_hash: str
    is_default: bool
    variables: list[str] = Field(default_factory=list)
    system_prompt: str | None = None
    max_length: int
    updated_at: datetime | None = None

class PromptTemplatePutIn(StrictModel):
    content: str = Field(min_length=1)   # 上限与占位符校验按 purpose/template_key 在应用层执行
```

- 删除 `ReportTemplateOut`、`ReportTemplatePutIn`、`/report-templates/{type}` 路由与 `ReportTemplateRepository` 旧命名（同版本前端/报告生成/测试同步迁移；内部开发阶段不考虑兼容）。
- 错误码：新增 `ErrorCode.PROMPT_TEMPLATE_CONFLICT = "PROMPT_TEMPLATE_CONFLICT"`（HTTP 412，不可重试，what_to_do 提示刷新后重试）；删除 `REPORT_TEMPLATE_CONFLICT`；同步 API-Catalog §3 / `errors.py` / 报告前端 / 测试。
- `PersonaOut.comment == None` 仅当 `snapshot is None`；有快照必有 `comment`（可能为 `not_generated`）。
- API-158 `PersonaSummaryOut.sample.period_kind` 仍为 `str`（序列化仅 `half|year|custom`，不新增 OpenAPI enum 以兼容旧值）。

### 5.3 DB 迁移 `0040_prompt_template_persona_comment`

- 修订：`revision="0040"`, `down_revision="0039"`, `SCHEMA_VERSION="0040_prompt_template_persona_comment"`, `PREVIOUS_SCHEMA_VERSION="0039_kb_helpdocs"`, `APP_VERSION="0.1.0"`。

**A. `report_template` → `prompt_template`（重命名 + 通用化）**

```sql
ALTER TABLE review.report_template RENAME TO prompt_template;
ALTER TABLE review.prompt_template DROP CONSTRAINT ck_report_template_type;
ALTER TABLE review.prompt_template DROP CONSTRAINT report_template_pkey;      -- 名称以实际迁移为准
ALTER TABLE review.prompt_template RENAME COLUMN type TO template_key;
ALTER TABLE review.prompt_template RENAME COLUMN skill_hash TO content_hash;
ALTER TABLE review.prompt_template DROP COLUMN is_default;
ALTER TABLE review.prompt_template
  ADD COLUMN purpose VARCHAR(16) NOT NULL DEFAULT 'report';
ALTER TABLE review.prompt_template ALTER COLUMN purpose DROP DEFAULT;
ALTER TABLE review.prompt_template
  ADD CONSTRAINT ck_prompt_template_purpose CHECK (purpose IN ('report','persona')),
  ADD CONSTRAINT ck_prompt_template_key CHECK (
    (purpose = 'report' AND template_key IN ('monthly','annual'))
    OR (purpose = 'persona' AND template_key = 'comment')
  ),
  ADD CONSTRAINT prompt_template_pkey PRIMARY KEY (user_id, purpose, template_key);
-- RLS policy/GRANT 随表重命名保留（OID 不变），迁移测试断言 policy 与 grants 仍在
```

**B. `persona_snapshot` 增加 LLM 短评列**

```sql
ALTER TABLE review.persona_snapshot
  ADD COLUMN llm_comment_status VARCHAR(16) NOT NULL DEFAULT 'not_generated',
  ADD COLUMN llm_comment_text TEXT,
  ADD COLUMN llm_comment_reason_code VARCHAR(64),
  ADD COLUMN llm_comment_prompt_hash VARCHAR(64),
  ADD COLUMN llm_comment_prompt_version VARCHAR(32),
  ADD COLUMN llm_comment_provider VARCHAR(64),
  ADD COLUMN llm_comment_model VARCHAR(128),
  ADD COLUMN llm_comment_generated_at TIMESTAMPTZ;
ALTER TABLE review.persona_snapshot
  ADD CONSTRAINT ck_persona_llm_comment_status
    CHECK (llm_comment_status IN ('ok','disabled','not_generated','unavailable')),
  ADD CONSTRAINT ck_persona_llm_comment_text
    CHECK ((llm_comment_status = 'ok' AND llm_comment_text IS NOT NULL
            AND char_length(llm_comment_text) BETWEEN 1 AND 300)
        OR (llm_comment_status <> 'ok' AND llm_comment_text IS NULL)),
  ADD CONSTRAINT ck_persona_llm_comment_reason
    CHECK ((llm_comment_status = 'unavailable' AND llm_comment_reason_code IS NOT NULL)
        OR (llm_comment_status <> 'unavailable' AND llm_comment_reason_code IS NULL)),
  ADD CONSTRAINT ck_persona_llm_comment_generated
    CHECK ((llm_comment_status = 'ok') = (llm_comment_generated_at IS NOT NULL));
-- 旧行自动获得 llm_comment_status='not_generated'，其余 NULL，API-158 映射为 not_generated
```

- 不建 `persona_comment`、`persona_prompt` 表；不改 `platform.user_setting`（无 `persona_prefs`）。
- 模型/门禁：`models.py` 删除 `ReportTemplate` 改 `PromptTemplate`（`__tablename__="prompt_template"`）；`REVIEW_TABLES` 用 `PromptTemplate.__tablename__`；`PersonaSnapshot` 增 `llm_comment_*` 映射；`REVIEW_TABLES` 表数不增（仍含快照与模板表）。API-110 重置：`prompt_template` 删除（含 report/persona 用户副本）；`persona_snapshot` 随用户删除（短评随行）。
- `downgrade()`（开发/测试可逆；内部阶段可接受丢 persona 覆盖与短评）：删除 `persona_snapshot` 新增约束/列；删除 `prompt_template` 中 `purpose='persona'` 行 → 还原约束/PK/列名（`template_key`→`type`、`content_hash`→`skill_hash`、加回 `is_default BOOLEAN NOT NULL DEFAULT false`）→ 重命名回 `report_template` → 回写 schema_version `0039_kb_helpdocs`。

### 5.4 前端契约差异（供前端设计对齐）

- `PeriodInput` 全局新增半年度：`PeriodKind = "half"|"year"|"month"|"custom"`；token `YYYY-H1`/`YYYY-H2`；`periodToDateRange` 映射闭区间；调用 API-158/160 前转 `period_start/period_end`。
- 初始化：`GET /persona`（不带期间）取 latest → 回填期间；无快照默认今年年度；开关默认值由前端自管（如本地最近一次选择、无记录开启），切换仅改前端状态。
- 重建：`POST /persona/rebuild` body 必带当前开关 `use_llm`；`comment.status=not_generated` 点「生成短评」→ `POST /persona/rebuild`（`use_llm=true`）；「重试」同理；GET 不触发 LLM。
- 提示词弹窗：调用通用 `GET/PUT/revert /prompt-templates/persona/comment`；`If-Match: content_hash`；展示 `system_prompt` 只读（`system_prompt !== null`）、`content` 可编辑、恢复默认调 revert；报告模板页改用 `purpose=report` + `template_key=monthly|annual` 与 `content_hash`。
- 历史：`GET /persona/history?dedupe=true&limit=200` 构建年度卡片；弹窗可按 `year=` 拉取；前端纯函数生成槽位顺序、补位、前 4 展示与自定义编号。

### 5.5 新增配置项（Settings）

| 配置 | 默认 | 说明 |
|---|---|---|
| `persona_comment_enabled`（env `PERSONA_COMMENT_ENABLED`） | `true` | LLM 短评 kill switch；false 时不调 LLM，重建写 `unavailable/LLM_DISABLED` |
| `persona_comment_timeout_seconds`（env `PERSONA_COMMENT_TIMEOUT_SECONDS`） | `15.0` | 1..60 秒；超时 `LLM_TIMEOUT` |
| LLM provider 路由 | 沿用现有 | `llm_prefs` / `config/llm_providers.json` / `settings.llm_enabled` |

---

## 6. 权限、隔离、幂等、并发与审计

| 项 | 方案 |
|---|---|
| 隔离 | `persona_snapshot`、`prompt_template` 均 `user_id` + tenant RLS；仓储方法显式 `user_id`；A 无法读取 B 的快照/短评/模板覆盖（B 读到自己的默认）；跨账号资源路径 404；提示词接口按 `ctx.require_user()` 只操作本人 `(user_id,purpose,template_key)`，无越权读他人覆盖的路径 |
| admin | 所有 `/persona/*` 与 `/prompt-templates/*` 路由先 `ctx.forbid_admin_trades()` → 403 `ADMIN_CANNOT_READ_TRADES`（文案保持管理员不可查看策略数据） |
| 幂等（API-160） | `Idempotency-Key` 必填；`request_hash` 含规范化后的 `use_llm`（缺省按 `false`）；同键同参重放缓存体 + `Idempotency-Replayed`；同键不同参按现有幂等冲突拒绝；`scope_key=user:persona` 单飞：在途同参复用 `X-Job-Reused`，参数不同（含 `use_llm` 不同）409 `JOB_ALREADY_RUNNING` |
| 并发（API-126） | 乐观锁 `If-Match == 当前生效 content_hash`（覆盖行 hash 或默认 hash）；同一事务 `SELECT ... FOR UPDATE` / compare-and-set 后 upsert `(user_id,purpose,template_key)`；不匹配 412 `PROMPT_TEMPLATE_CONFLICT`；并发两请求仅一成功 |
| 短评唯一 | 短评是 `persona_snapshot` 行内列，主键 `id`（`persona_snapshot_id`）天然唯一；upsert 唯一键 `(user_id,period_start,period_end,engine_version,inputs_hash)` 更新同一行同一短评；单飞避免同用户并发重建 |
| 事务/失败 | run_persona_job 主事务内：快照构建 → 取消安全点 → LLM 结果（不抛）→ 单次 upsert（维度+短评列）；快照/短评要么同写要么同回滚；LLM 失败时仍 upsert 快照+`unavailable`；进程崩溃则整事务回滚，下次重建重来 |
| 审计 | `persona.build` meta：`use_llm`、`comment_status`（不写正文/提示词）；`prompt_template.update` / `prompt_template.revert`：`target_type="prompt_template"`，meta `{purpose, template_key, content_hash, length}`；设置接口无变更故无新审计 |
| 日志/脱敏 | 短评生成只记元数据（`purpose=persona_comment`, provider, model, tokens, latency_ms, status, reason_code）；不写 prompt messages/response 原文，不写 `chat_llm_call`；不向前端返回供应商异常原文；上下文字段仅来自固定目录与本期快照，不含交易备注/账户敏感信息 |
| 出站安全 | 复用 LLM provider（`llm_prefs`/`config/llm_providers.json`）；仅发送画像标签/样本/证据汇总；kill switch false 时不发外部请求 |

---

## 7. 测试用例设计

> 分层：contracts/core 单测验口径；review/worker 集成验状态机与事务；API 测试验契约/隔离/错误码/幂等；迁移测试验 up/down/RLS；报告模板回归保护通用化改造。

### 7.1 contracts 单测（新增 `test_periods.py`、`test_prompts.py`）

| 用例 | 输入 | 期望 |
|---|---|---|
| 年/半年/月/自定义 token | `"2026"` / `"2026-H1"` / `"2024-H1"` / `"2026-H2"` / `"2026-02"` / `"2024-02"` / `"2026-02-01..2026-03-01"` | 精确起止（闰年 2024-H1 含 02-29；2024-02 到 02-29）与 kind `year/half/half/half/month/month/custom` |
| 非法 token | `""`、`"2026-h1"`、`"2026-H3"`、`"2026-13"`、`"2026-02-01..2026-03-01"` 逆序、`"2027-H1"`/`"2027"`（today=2026-12-28）、367 天自定义 | 全部 `INVALID_PERIOD`（错误含格式说明） |
| 反推 token | `period_token_for` 各类区间 | `"2026"` / `"2026-H1"` / `"2026-H2"` / `"2026-02"` / `"2026-02-01..2026-03-01"` |
| 画像分类 | 年/H1/H2/月/季/跨年 | `year/half/half/custom/custom/custom`；`start>end` 抛 `ValueError` |
| 评估分类回归 | `classify_period` 月/季/年/半年/其它 | `month/quarter/year/custom/custom`（旧实现一致） |
| 提示词校验 | 默认模板；`""`；4001 字；`"{{period}}{{foo}}"`；`"无占位符"`；`"{{ period }} {{tags}}"`；未闭合 `{{` | 默认通过；空/超长/未知/无上下文/未闭合拒绝；带空格占位符通过 |
| report 校验回归 | `validate_prompt_content("report","monthly", 合法/超长/空)` | 非空且 ≤ `REPORT_TEMPLATE_MAX_CHARS` |
| 默认 hash | `compute_prompt_hash(默认用户提示词)` 独立 hashlib 计算 | `494054b833fc81c0ef16a994995a46b96ad0da15cda8f8ae5b5330a5c1cecf4e` |

### 7.2 core 单测（更新 `test_strategy_persona.py`）

| 用例 | 断言 |
|---|---|
| half 日频 39/40 | 39 → `position_level.status=insufficient`、`sample.min=40`；40 → ok；集中度/行业同 |
| half 买入 14/15 | `entry_timing` insufficient(min=15) / ok |
| half 回合 14/15 | `decision_bias`/`holding_patience`/`risk_profile` insufficient(min=15) / ok |
| half 退出 7/8 | 亏损与盈利退出 insufficient(min=8) / ok |
| year/custom 回归 | year 60/20/20/10、custom 5/3/3/2 不变 |
| 维度/标签/顺序回归 | 10 维顺序与中性标签不变（无现金缓冲、rule_consistency 置末） |
| 引擎版本 | `PERSONA_ENGINE_VERSION == "persona_engine@1.2.0"` |

### 7.3 review / worker 测试（`test_persona_comment.py` + 通用模板测试）

| 用例 | 场景 | 期望 |
|---|---|---|
| 正常生成 | Fake 返回合法短评；`use_llm=true` | upsert 后快照行 `llm_comment_status=ok`、text、prompt_hash/version/provider/model/generated_at；`persona_snapshot` 仅 1 行；job `succeeded` + `comment_status=ok`；audit 无正文 |
| 关闭 | `use_llm=false` | Fake 0 次；同一快照行 `disabled`、其余短评列 null；job `comment_status=disabled` |
| 未配置/未注入 | generator=None / kill switch false | Fake 0 次；`unavailable` + `LLM_DISABLED`/`LLM_NOT_CONFIGURED`；快照成功 |
| LLM 异常 | Fake 抛 `LlmError(LLM_RATE_LIMITED / TIMEOUT / AUTH…)` | 对应 reason_code；快照成功；`unavailable` |
| 超时 | Fake 休眠超小 timeout | `LLM_TIMEOUT`；不抛出；job succeeded |
| 校验失败 | Fake 返回「建议买入」「收益率 99%」「优秀」「301 字」 | `VALIDATION_FAILED`；text null |
| 唯一覆盖 | 同期间同输入重建两次（ok → 新 Fake 文本） | `persona_snapshot` 行数 1、同一 `id`（snapshot_id）短评列更新；不新建短评表/行 |
| 开关切换同快照 | 同一快照先 `use_llm=true` 再 `false` 再 `true` | 同一行 `ok → disabled → ok`，无重复行 |
| 取消 | job 在执行中取消（LLM 前安全点） | Fake 0 次；不落快照/短评；job `cancelled` |
| 提示词覆盖渲染 | 用户 `prompt_template(persona,comment)` 覆盖 + 重建 | Fake messages 使用覆盖模板；`prompt_hash` 等于覆盖 hash；system message 恒为固定常量 |
| 失败覆盖成功 | 第一次 ok，第二次 Fake 失败重建 | 同一行 `unavailable`、text 置空；快照成功；再次成功 ok |
| 历史去重/归一 | 种子：同期间两条不同 computed_at + 旧 month 快照 | `dedupe=true` 取最新；`year` 按 `period_end`；无参行为不变；旧月 `period_kind=custom`；响应不含 llm_comment 字段 |
| 通用模板仓储 | 无行 get → None；upsert 后 get；delete | `(user_id,purpose,template_key)` 隔离；report 与 persona 行互不影响 |
| 重置联动 | API-110 重置 | `prompt_template` 用户行删除；`persona_snapshot` 删除（短评随行） |

### 7.4 API 测试（扩展 `test_api_158_161_persona.py`；改造报告模板 API 测试为 `test_api_prompt_templates.py`）

| 用例 | 请求/场景 | 期望 |
|---|---|---|
| API-158 comment 四态 | 种子快照行 `not_generated/disabled/unavailable/ok` | 200；`comment.status` 对应；ok 带 text/generated_at；GET 期间 FakeProvider 调用 0 |
| API-158 无快照/隔离 | 空账号；A 快照 B 访问；admin | `snapshot=null,comment=null`；B 只见自身；admin 403 |
| API-159 year/dedupe | `?year=2026&dedupe=true&limit=10`；`year=0`/`limit=201`/坏 cursor | 只返回 2026 去重项且 `period_kind` 归一、无 `comment` 字段；参数错误 422；无参行为不变 |
| API-160 use_llm 缺省/解析 | 缺 `use_llm`；`use_llm=null`；`use_llm="yes"`；true/false；同键不同参重放；在途冲突 | 缺省入队 `use_llm=false`（不调用 LLM）；null/非 bool 422；入队 params 正确；幂等冲突/409 按现有语义 |
| API-160 隔离/权限 | admin；B 账号 | admin 403；数据仅本人 |
| 通用提示词 GET | `report/monthly`、`report/annual`、`persona/comment` 未覆盖 | 200 字段齐全；persona：system_prompt=固定文本、default_content=默认用户提示词、variables=5、is_default=true、hash=默认 hash、max_length=4000；report：system_prompt=null、variables=[]、is_default=true |
| 通用提示词 PUT 校验 | 缺 If-Match；空；report 超长；persona 4001 字/`{{foo}}`/仅 `{{period}}`/未闭合；成功 | 422 对应 detail；成功 200 is_default=false、新 content_hash、GET 一致 |
| 通用提示词冲突 | 两次 PUT 用旧 If-Match；并发 | 412 `PROMPT_TEMPLATE_CONFLICT`；只一成功 |
| 通用提示词 revert/隔离 | 覆盖后 revert 两次；A PUT 后 B GET；admin | revert 回默认 hash 幂等；B 仍默认；admin 403；DB 仅 A 行 |
| 旧路径下线 | `GET /report-templates/monthly`；`/persona/comment-prompt` | 404/405（路由已不存在），无旧错误码 `REPORT_TEMPLATE_CONFLICT` 引用 |
| 报告模板回归 | 报告生成读取用户覆盖模板；`prompt_template(purpose='report')` PUT 后生成引用新 hash | 报告生成使用覆盖内容；内容哈希与模板 `content_hash` 一致；revert 回默认 |
| 审计/日志 | 重建、模板 PUT/revert | audit 有 `persona.build`/`prompt_template.update|revert`（无正文）；日志无 prompt/comment 文本 |

### 7.5 迁移/门禁测试

- `alembic upgrade head` → `downgrade 0039` → `upgrade head`：表名/列/PK/CHECK/RLS/GRANT/schema_version 断言；`report_template` 不存在、`prompt_template` 存在且旧行 `purpose='report'`、`persona_snapshot` 新列默认 `not_generated`；`user_setting` 无 `persona_prefs`。
- `gate_rls_coverage.py`：`prompt_template` 有 RLS；`REVIEW_TABLES` 与模型一致；conftest TRUNCATE 清单包含 `prompt_template`、`persona_snapshot`。
- 全门禁：`make lint`、`make typecheck`、`make api-snapshot`、`make api-check`、`make sdk`、`make test-p2`、`make test-isolation`、`make test-metrics`。

### 7.6 前端契约测试清单（由前端任务实现）

`PeriodInput` H1/H2 token 与日期映射；初始锁定最近一期/无历史今年年度；开关默认值本地管理并可修改；重建传 `use_llm`；年度卡片前 4 补位/弹窗/编号；评论四态与生成/重试；通用提示词弹窗（persona/comment）与报告模板页（report/monthly、report/annual）共用接口/`content_hash`；四行标签与证据底部标签；无锚点；移动端 360px 无溢出；E2E 走真实 API。

---

## 8. 金标 / 手算向量

> 期望值来自业务定义或独立朴素实现（Python `datetime`/`hashlib`），不得由生产输出回填。

### 8.1 period 向量

| `raw` | `today` | `start` | `end` | `kind` |
|---|---|---|---|---|
| `"2024-H1"` | 2025-01-15 | 2024-01-01 | 2024-06-30（含 02-29） | half |
| `"2024-H2"` | 2025-01-15 | 2024-07-01 | 2024-12-31 | half |
| `"2025"` | 2026-01-01 | 2025-01-01 | 2025-12-31 | year |
| `"2026-02"` | 2026-03-01 | 2026-02-01 | 2026-02-28 | month |
| `"2024-02"` | 2026-03-01 | 2024-02-01 | 2024-02-29 | month |
| `"2026-02-01..2026-03-01"` | 2026-12-28 | 2026-02-01 | 2026-03-01 | custom |

### 8.2 画像分类/门槛向量

| 期间日期 | 分类 | 日频/买入/回合/退出门槛 |
|---|---|---|
| 2026-01-01..2026-06-30 | half | 40 / 15 / 15 / 8 |
| 2026-07-01..2026-12-31 | half | 40 / 15 / 15 / 8 |
| 2026-01-01..2026-12-31 | year | 60 / 20 / 20 / 10 |
| 2026-02-01..2026-03-31（旧月/季） | custom | 5 / 3 / 3 / 2 |
| 2025-10-01..2026-01-31（跨年） | custom | 5 / 3 / 3 / 2 |

边界：样本数 = 门槛 → 可判定（ok，若证据满足）；= 门槛 − 1 → `insufficient`，`sample={n,min}`，不输出 0/近似标签。

### 8.3 年度卡片排序/补位手算

- 2026（去重后）：H1、H2、年度、custom A（08-01~09-30，end 09-30）、custom B（02-01~04-30，end 04-30）、旧月（2026-03-01~03-31，end 03-31）
  → 顺序：`上半年、下半年、年度、自定义期间1`（A）、`自定义期间2`（B）、`自定义期间3`（旧月）
  → 卡片展示前 4，显示「查看全部 6 期」；弹窗完整顺序 6 项。
- 2025：H1、年度、custom C（10-01~11-30）、custom D（03-01~04-30），无 H2
  → 顺序：`上半年、年度、自定义期间1`（C）、`自定义期间2`（D）
  → 卡片展示 4 项（**补位**），总数 4 → 不显示「查看全部」。
- 2024：仅年度 → 1 项，无「查看全部」。

### 8.4 短评状态向量（重建输入 → 快照行 `llm_comment_*` → API-158 `comment`）

| 场景 | `use_llm` | LLM/开关 | `llm_comment_status/text/reason_code` | API-158 `comment` |
|---|---|---|---|---|
| 迁移旧快照 | — | — | `not_generated / null / null` | `not_generated / null / null` |
| 新快照 | false | — | `disabled / null / null` | `disabled` |
| 新快照 | true | kill switch off | `unavailable / null / LLM_DISABLED` | `unavailable + LLM_DISABLED` |
| 新快照 | true | provider 429 | `unavailable / null / LLM_RATE_LIMITED` | 同 |
| 新快照 | true | 返回「建议买入」 | `unavailable / null / VALIDATION_FAILED` | 同 |
| 新快照 | true | 返回合法中性文本 | `ok / text / null`（generated_at 非空） | `ok + text + generated_at` |
| 同快照重建 | true（新文本） | 覆盖同一行 | 行数仍 1，text 更新，`persona_snapshot.id` 不变 | 返回新 text |

### 8.5 提示词 hash 金标

- 默认用户提示词（§3.3）：`hashlib.sha256(default_prompt.encode("utf-8")).hexdigest()` = `494054b833fc81c0ef16a994995a46b96ad0da15cda8f8ae5b5330a5c1cecf4e`。
- 未覆盖时 `GET /prompt-templates/persona/comment` 的 `content_hash` 等于该值；PUT 后等于 `sha256(新 strip 内容)`；revert 回默认 hash。
- 报告默认模板 hash 沿用 `compute_skill_hash` 算法（实现改名为 `compute_prompt_hash`，结果不变；用 `config/report_templates/monthly.md` 内容独立 hashlib 校验）。

### 8.6 输出校验手算向量

| 输入 | 期望 |
|---|---|
| `"本期画像显示仓位适中、持仓均衡；知行一致度样本数2，不足3，暂不判断。"` | 通过 |
| `"入场时机为接近阶段高点买入，决策倾向无明显倾向。"` | 通过（标签中性词不误杀） |
| `"建议买入并持有至目标价，预计收益 20%。"` | 拒绝（建议/目标价 + 未知数字） |
| `"你的风格很优秀，属于短线高手。"` | 拒绝（人格/能力评价） |
| `"本期收益率为 99%。"`（快照无 99） | 拒绝（未知数字） |
| 301 个汉字 | 拒绝（超长） |
| `""` 或纯空白 | 拒绝（空） |

### 8.7 提示词通用化手算向量

| 请求 | 结果 |
|---|---|
| `GET /prompt-templates/report/monthly`（未覆盖） | `is_default=true`、`content=default_content=monthly.md`、`content_hash=sha256(monthly.md)`、`variables=[]`、`system_prompt=null`、`max_length=REPORT_TEMPLATE_MAX_CHARS` |
| `PUT /prompt-templates/report/monthly`（正确 If-Match） | 200，`is_default=false`、`content_hash` 更新；`GET persona/comment` 不受影响 |
| `GET /prompt-templates/persona/comment`（未覆盖） | `is_default=true`、`content=PERSONA_COMMENT_DEFAULT_USER_PROMPT`、`system_prompt=PERSONA_COMMENT_SYSTEM_PROMPT`、`variables=["period","tags","sample","evidence","missing"]`、`max_length=4000` |
| `PUT /prompt-templates/persona/comment` 旧 If-Match | 412 `PROMPT_TEMPLATE_CONFLICT` |
| `POST /prompt-templates/persona/comment/revert` | 200 默认视图，`is_default=true`，重复调用同结果 |
| `GET /prompt-templates/persona/monthly` / `review/comment` | 422 非法 purpose/template_key 组合（detail 列出合法组合） |

---

## 9. 灰度、迁移、兼容、回滚与旧版本退出

### 9.1 迁移步骤（按顺序）

1. **契约先行**：更新 `docs/architecture/v2/API-Catalog.md`（API-125~127 路径/字段/错误码通用化；API-158/159/160 变更；§3 错误码把 `REPORT_TEMPLATE_CONFLICT` 替换为 `PROMPT_TEMPLATE_CONFLICT`；§6 验收矩阵）→ 改 schemas → `make api-snapshot` → `make api-check` → `make sdk`。
2. **迁移 0040**：dev Docker 库跑 up/down/up（表名/列/PK/CHECK/RLS/GRANT/schema_version/旧数据 `purpose='report'`、快照默认 `not_generated`）；更新 `docs/DATABASE.md`。
3. **contracts/platform/review**：`periods.py`、`prompts.py`、persona 门槛/分类/引擎版本、通用 `prompt_templates` 默认注册表、模型/仓储（PromptTemplate、PersonaSnapshot 短评列、list_history year/dedupe）、应用服务（persona 重建短评、prompt_templates 通用服务）；报告生成改走通用模板并回归。
4. **delivery/worker**：PersonaCommentGenerator；worker 注入；kill switch。
5. **API**：schemas/router 通用化（含报告模板路由）；API/隔离测试。
6. **前端**：PeriodInput/date lib、页面 4 模块、开关/重建传参、通用提示词弹窗与报告模板页路径字段切换、年度卡片补位与弹窗。
7. **观察**：短评状态分布、LLM 调用次数（每次重建 ≤1 次）、报告生成回归、提示词接口报错率。

### 9.2 兼容性矩阵（内部开发阶段不保留旧兼容）

| 变更 | 旧行为/旧定义 | 本次处理 |
|---|---|---|
| 提示词模板表 | `report_template(user_id,type,skill_hash,content,is_default,updated_at)` | 直接迁移为 `prompt_template(user_id,purpose,template_key,content,content_hash,updated_at)`；不保留旧表、不建视图 |
| 提示词接口 | `/report-templates/{type}`、`ReportTemplateOut.type/skill_hash`、`If-Match: skill_hash`、`REPORT_TEMPLATE_CONFLICT` | 直接替换为 `/prompt-templates/{purpose}/{template_key}`、`PromptTemplateOut.purpose/template_key/content_hash`、`PROMPT_TEMPLATE_CONFLICT`；旧路由/旧 DTO/旧错误码下线；报告前端与测试同版本更新 |
| 短评持久化 | 设计 v1.0 的独立表 `persona_comment` 与 API-165~167（未编码） | 不建设/直接废弃；改为 `persona_snapshot.llm_comment_*` 行内列；不建独立表/接口 |
| 用户偏好 | 设计 v1.0 的 `persona.llm_enabled` / `persona_prefs`（未编码） | 不建设；API-160 `use_llm` 不传后端默认 `false`，由前端默认/修改传入；`user_setting` 不改 |
| API-158 | `{snapshot,missing}` | 加性 `comment`；旧快照映射 `not_generated`；旧前端忽略则无影响（新前端必须用） |
| API-159 | `limit/cursor` 全量快照 | `year`/`dedupe` 可选默认旧行为；`sample.period_kind` 旧月/季归一 `custom`（旧前端未依赖枚举）；不返回 `llm_comment_*` |
| API-160 | `{period_start,period_end}` | `use_llm` 可选，**不传后端默认 `false`**（旧调用方不报错但不会调用 LLM，短评状态为 `disabled`）；前端仍显式传 bool |
| period token | month/year/custom | 新增 `YYYY-H1/H2`；评估分类语义不变；旧 token 行为不变 |
| 画像旧快照 | 无短评列；旧引擎 v1.1.0；旧 month/quarter kind | 0040 默认 `not_generated`；读路径分类归一；不重算不删除；新重建以 v1.2.0 另起行；`dedupe=true` 同期间取最新 |

### 9.3 回滚

- **Kill switch**：`PERSONA_COMMENT_ENABLED=false` → 不调 LLM，重建写 `unavailable/LLM_DISABLED`，快照与页面照常；不改代码即可止损。
- **应用回滚**：由于旧路径/旧表已下线，应用回滚须与迁移 `0040` 降级成对执行（停 worker/API → `alembic downgrade 0039` → 回滚镜像）；回滚前备份 `prompt_template`（persona 行）与 `persona_snapshot`（如需保留短评/提示词）；旧版模板 API/报告生成恢复可用。开发/测试阶段接受丢失 persona 覆盖与短评列；生产按发布窗口备份。
- **数据保护**：`persona_snapshot` 既有维度/标签/证据列不受影响；`prompt_template` 旧 report 行迁移保留（purpose='report'）。

### 9.4 旧路径退出（本次一并完成，不留双路径）

- 删除 `routers/report_templates.py` 的 `/report-templates/{type}`、`getReportTemplate/putReportTemplate/revertReportTemplate` 旧 operation_id；新路由文件 `routers/prompt_templates.py`（或重写原文件）只保留 `/prompt-templates/{purpose}/{template_key}` 与通用 operation_id（`getPromptTemplate/putPromptTemplate/revertPromptTemplate`）。
- 删除 `ReportTemplateOut`、`ReportTemplatePutIn`、`ReportTemplateRepository`、`ErrorCode.REPORT_TEMPLATE_CONFLICT`、`ReportTemplate` 模型及 `report_template` 表名引用。
- 删除 `stock_platform.report_templates` 旧公开 API（`ReportTemplate` dataclass/`compute_skill_hash`/`load_default_template` 等改为 `prompt_templates` 通用描述符/`compute_prompt_hash`；config 目录 `config/report_templates` 保留为 report 默认文件来源，不迁移文件）。
- 旧月/季画像创建路径：门槛字典删除 month/quarter；`metrics.context.parse_period_label` 与 `rebuild.parse_period` 仅薄委托 `parse_period_token`，不再保留第二份解析。
- 旧前端 `/persona` 页面与旧模板字段引用在新页面验收后删除。

### 9.5 上线前检查清单

- [ ] `make api-snapshot && make api-check && make sdk` 无未提交 diff；API-Catalog 已移除 `REPORT_TEMPLATE_CONFLICT`/旧路径
- [ ] 迁移 `0040` up/down/up 在 dev Docker 库通过；表名/列/PK/CHECK/RLS/GRANT/schema_version 核对
- [ ] `make lint` / `make typecheck` / `make test-p2` / `make test-metrics` / `make test-isolation` 绿
- [ ] 报告生成回归：`prompt_template(report/monthly|annual)` 用户覆盖/默认/revert 均影响生成且 hash 一致
- [ ] 无真实 LLM key：重建 `use_llm=true` → job 成功 + `unavailable/LLM_NOT_CONFIGURED`；`use_llm=false` → `disabled`；GET 后无额外 LLM 调用
- [ ] FakeProvider：`ok` 写入快照行；同快照重启覆盖同一行；kill switch 生效
- [ ] 提示词跨用户隔离、If-Match 并发冲突、admin 403、旧路径 404 通过

---

## 10. 文档同步清单、HITL 决策、明确 SKIP

### 10.1 文档同步清单（实现阶段逐项勾选）

- [x] 需求分析 [2026-12-27-persona-redesign-analysis.md](../prd/2026-12-27-persona-redesign-analysis.md) v1.5（PM 多轮确认：use_llm 接口参数不传默认 false/前端默认、短评写入 `persona_snapshot` 随 `persona_snapshot_id` 唯一、通用 `prompt_template` 与接口复用）
- [x] PRD [cognitive-strategy-skill.md](../prd/cognitive-strategy-skill.md) v2.8（§9.5/§9.6/§15 同步三项修正及历史/提示词接口、`use_llm` 不传默认 false）
- [x] 任务拆分 [2026-12-28-persona-redesign-tasks.md](../tasks/2026-12-28-persona-redesign-tasks.md) v1.0（T-PR-00~11）
- [x] 用户指南 [cognitive-strategy-persona.md](../user-guide/cognitive-strategy-persona.md)（短评写入快照、Swagger/前端开关默认、提示词通用）
- [x] 设计预览 [2026-12-27-persona-redesign-preview.html](../prd/2026-12-27-persona-redesign-preview.html)（文案：快照唯一/写入快照/接口参数+前端默认、通用提示词）
- [x] API-Catalog：API-125~127 通用路径/字段/错误码替换；API-158/159/160 变更；§3 删除 `REPORT_TEMPLATE_CONFLICT` 增 `PROMPT_TEMPLATE_CONFLICT`；§6 验收矩阵；`contracts/openapi.json` 快照
- [x] `backend/packages/contracts/AGENTS.md`：period token 五格式、`prompts.py` 通用模板约定
- [x] `backend/packages/platform/AGENTS.md`：`prompt_templates` 默认注册表/文件名
- [x] `backend/AGENTS.md` / `delivery/AGENTS.md` / `worker/AGENTS.md` / `api/AGENTS.md`：快照短评列、`prompt_template`、注入 port、LLM 日志边界（仓库无 `review/AGENTS.md`，review 约定统一写入 `backend/AGENTS.md`）
- [x] `docs/DATABASE.md`：迁移 `0040_prompt_template_persona_comment`
- [x] 报告模板相关文档/用户指南：路径字段由 `/report-templates/{type}`/`skill_hash` 改为 `/prompt-templates/report/{monthly|annual}`/`content_hash`；`docs/user-guide/cognitive-strategy-persona.md` 同步半年度/年度/自定义、LLM 短评四态与年度卡片
- [x] 帮助文档索引重建（`make index-docs`，2026-12-28 实跑成功：new=1 updated=2 chunks=54 embed_calls=3）
- [x] 本设计文档状态更新为「已评审/已交付」并附任务卡与证据链接

### 10.2 HITL 决策（人工签署；未签不得进入编码/冻结）

| 编号 | 决策点 | 本设计取值 | 备选/影响 |
|---|---|---|---|
| H-1 | 半年度样本门槛未在 PM Q4 单独确认 | half 40/15/15/8；year 60/20/20/10（custom 5/3/3/2） | 可调常量；调整只改 contracts + core 测试，但影响新快照维度判定 |
| H-2 | 引擎版本升级与旧快照处理 | 升 `persona_engine@1.2.0`；旧快照不迁移不删除；历史去重取最新 | 不升级则旧期间重建可能命中旧 `inputs_hash` 复用旧门槛结果 |
| H-3 | 旧提示词模板路径/字段/错误码直接下线 | 无兼容期，同版本切换报告模板页与报告生成；查询参数等旧定义废弃 | 内部开发阶段接受；若有外部脚本调用 `/report-templates/*` 需同步改 |
| H-4 | 提示词文案/上限/超时/kill switch | 系统与默认用户提示词见 §3.3；输出 ≤300（提示 ≤200）；用户模板 ≤4000；超时 15s；`PERSONA_COMMENT_ENABLED` 默认 true | 文案变更需同步 contracts 常量与 hash 金标；上限/超时走 Settings 可配 |
| H-5 | API-160 `use_llm` 不传默认（2026-12-28 最后修改已确认） | `use_llm` 可选，不传后端默认 `false`（关闭、不调用 LLM）；非 bool/`null` 仍 422；前端默认值/修改后显式传入 | 旧调用方不报错但默认无 LLM 短评；若需默认开启由前端设置默认值解决 |
| H-6 | 短评与 API-159 历史 | 短评写快照行但历史响应不返回短评字段 | 若历史也要短评，可 add-only 增加字段（载荷增大，需评审） |

### 10.3 明确 SKIP（不做/未覆盖）

- **SKIP：真实 LLM 供应商联调验收**——无 `GLM_API_KEY`/`MIMO_API_KEY` 时用 FakeProvider 单测；真实调用验收需 keys，记录如实标 SKIP/按环境决定。
- **SKIP：生产库迁移执行**——0040 由 DBA/运维按发布流程执行（含备份）；本设计只保证 dev up/down/up。
- **SKIP：旧路径/旧字段兼容与灰度双写**——内部开发阶段明确不做兼容下线：`/report-templates/{type}`、`ReportTemplateOut`、`skill_hash`（模板 API）、`REPORT_TEMPLATE_CONFLICT`、独立 `persona_comment`/`persona_prompt` 表、`persona.llm_enabled` 偏好均不建设/不保留。
- **SKIP：历史月/季快照回填重算与数据清理**——仅展示为自定义期间，不重算、不删除、不写脚本。
- **SKIP：旧快照批量补写短评**——旧快照保持 `not_generated`；需用户重建生成。
- **SKIP：提示词版本历史/多套模板并存**——每个 `(user,purpose,template_key)` 仅保留当前覆盖；审计只记 hash/长度；`prompt_template` 不存修订历史。
- **SKIP：LLM 短评流式/自动重试/缓存层**——同步一次性返回，失败由用户重试触发重建。
- **已交付：前端实现与页面验收**——T-PR-07~10 已交付（`frontend/apps/web/src/pages/persona/`、`PeriodInput` 半年度、`/persona` 四模块与历史年度卡片、通用提示词弹窗与 `/reports` 接入）；真机验收见任务文档 §7。
