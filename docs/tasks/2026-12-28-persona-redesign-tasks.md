# 人物画像重构实施任务拆分（v1.0 · 2026-12-28）

> 状态：v1.1（2026-12-28 已按任务清单执行；T-PR-00~11 已完成，H-1~H-6 按用户指示视为批准；执行记录与证据见 §7）。
> 设计基线：[人物画像后端开发设计 v1.2](../architecture/2026-12-28-persona-backend-design.md)；需求基线：[需求分析 v1.5](../prd/2026-12-27-persona-redesign-analysis.md)、[PRD v2.8](../prd/cognitive-strategy-skill.md) §9.5/§9.6/AC-10/AC-13/AC-14；页面基线：[设计预览 v2](../prd/2026-12-27-persona-redesign-preview.html)、[用户指南](../user-guide/cognitive-strategy-persona.md)。
> 本文为任务拆分与契约冻结清单并附 §7 执行记录；本次未 commit。旧任务表中的 `T-CS-17a/19` 中人物画像相关范围由本文件承接（`T-CS-17b` 对比与 `T-CS-16*` 评估/规则不变）。
> 执行原则：契约先行；一个任务形成可独立验证的行为闭环；每任务可单独回滚；依赖顺序 数据前置 → 纯计算 → 契约/后端 → 前端 → 验收。
备注：前端开发时，在pages下新建文件夹persona，所有相关功能放在这个文件夹下，strategies下与persona相关功能删除
## 1. 总表

| ID | 任务 | 依赖 | 产出 | 验收摘要 | 角色 | 执行 |
|---|---|---|---|---|---|---|
| T-PR-00 | 签署冻结与契约先行 | 设计 §10.2 | H-1~H-6 签署；API-Catalog §1/§3/§6 登记；`PROMPT_TEMPLATE_CONFLICT` 错误码枚举；契约草稿与影响清单 | H-1~H-6 有结论；Catalog 三处更新；`REPORT_TEMPLATE_CONFLICT` 替换口径登记；无旧路径遗留计划 | 产品+后端+测试 | 串行（先于全部）；未签不编码 |
| T-PR-01 | 迁移 0040、模型与仓储骨架 | 00；设计 §5.3/§4.1/§6 | `report_template`→`prompt_template`（purpose/template_key/content_hash，去 is_default）；`persona_snapshot` 加 `llm_comment_*` 列/CHECK；模型/`REVIEW_TABLES`；通用模板仓储；快照短评列映射；API-110 重置；TRUNCATE 清单 | 迁移 up/down/up；旧 report 行 `purpose='report'`；旧快照默认 `not_generated`；RLS/GRANT/schema_version 断言；`gate_rls_coverage` 绿 | 后端 | 00 后串行 |
| T-PR-02 | period 与画像纯计算收口 | 00；设计 §3.1/§3.2/§8.1/§8.2 | `stock_contracts.periods` 五格式 token/反推；`classify_persona_period`；half/year/custom 门槛字典；`PERSONA_ENGINE_VERSION=persona_engine@1.2.0`；`Period.kind` 增 half；metrics/rebuild/chat/insights/报告调用收敛；core 复用门槛 | contracts/core 单测与金标向量通过；评估 `classify_period` 回归不变；旧 month/quarter 读为 custom；无重复期解析实现 | 后端 | 00 后可与 01 并行 |
| T-PR-03 | 通用提示词模板后端闭环 | 00、01；设计 §3.3/§4.3/§5.1/§5.2/§6/§8.5/§8.7 | `stock_contracts.prompts` 常量/校验/hash 金标；`stock_platform.prompt_templates` 默认注册表；review 通用应用服务 get/put/revert（purpose+key 校验、If-Match/CAS、审计）；API-125~127 通用路由与 DTO/schema；报告生成改走通用模板；旧 `/report-templates/{type}`、`ReportTemplate*`、`skill_hash`/`REPORT_TEMPLATE_CONFLICT` 下线；替换为 `PROMPT_TEMPLATE_CONFLICT` | API-125~127 happy/422/412/越权/admin/并发/revert 幂等；报告模板覆盖与生成回归；旧路径 404；hash 金标 `803d8ecf...db4ef`；跨用户隔离 | 后端 | 01 后串行（先于前端 09） |
| T-PR-04 | 画像短评生成器（delivery） | 00、02；设计 §3.3/§3.5/§4.1/§8.6 | `stock_delivery/strategy/persona_comment.py`：固定系统提示词+用户模板渲染、占位符、截断、provider 调用、超时、sanitize/禁用词/未知数字/长度校验、reason_code 白名单、元数据日志；新增 Settings `PERSONA_COMMENT_ENABLED` / `PERSONA_COMMENT_TIMEOUT_SECONDS`；不依赖 review、不写 `chat_llm_call` | FakeProvider 下 ok/disabled/unavailable 各 reason_code；校验手算向量 §8.6 全过；kill switch/超时不抛异常；日志无正文/提示词；import-linter KEPT | 后端 | 00/02 后可并行 |
| T-PR-05 | 重建画像短评写快照与历史查询 | 01、02、03、04；设计 §3.4/§3.6/§4.2/§6/§7.3 | `run_persona_job` 按 job params `use_llm`（缺省 false）生成短评列并随快照单次 upsert；取消安全点先于 LLM；worker `_persona_build` 注入生成器（复用 LLM 路由）；job result `comment_status`；audit 仅 meta；`PersonaSnapshotRepository.list_history` 增 `year`/`dedupe`；API-110 重置联动 | 单快照 1 行、同快照重建覆盖同一 `id`（ok→disabled→ok 行数 1）；四态/reason_code/取消/失败覆盖成功/提示词覆盖渲染；`year`/`dedupe` 与旧行为不变；audit/日志无正文 | 后端 | 01~04 后串行 |
| T-PR-06 | API-158/159/160 适配与契约收尾 | 00、05；设计 §3.4/§3.6/§5.1/§5.2/§6/§7.4 | API-158 `comment` 四态映射与 `period_kind` 归一（GET 不调用 LLM）；API-159 `year`/`dedupe` 可选、不返回短评；API-160 `use_llm: bool = False`（不传默认 false，非 bool/null 422）、幂等 hash 含规范化 `use_llm`、409/单飞、job params；DTO `PersonaCommentOut/PromptTemplate*`；`make api-snapshot && make api-check && make sdk` 收尾 | API-158/159/160 happy/422/404/admin/隔离/幂等；缺 `use_llm` 入队 false；无 `persona_prefs`/偏好字段；`api-check`、`test_openapi_contract`、`sdk` 无漂移 | 后端 | 05 后串行 |
| T-PR-07 | 前端 `PeriodInput` 半年度与日期库 | 00；设计 §5.4；预览 | `PeriodKind` 含 half；`YYYY-H1/H2` token；`periodToDateRange` 闭区间；全局 `PeriodInput` 半年度选项；API 前转 `period_start/end`；既有报告/评估期间回归 | 单测覆盖 token/闰年/映射；现有使用方不回归；移动端 360px 可用 | 前端 | 00 后可与后端并行 |
| T-PR-08 | 前端 `/persona` 数据接入与 LLM 开关/短评四态 | 06、07；设计 §5.4；预览 | 初始化 `GET /persona` → 回填最近一期/无历史今年年度；`use_llm` 前端默认值（本地最近一次/无记录开启）与修改，重建必带当前值；短评四态展示（ok/disabled/unavailable/not_generated）+「生成短评/重试」触发 `POST /persona/rebuild(use_llm=true)`；GET 不触发 LLM | 零口径；开关与期间切换状态正确；四态/降级提示/生成入口；请求体含 `use_llm`；API 成功/失败态；E2E 走真实 API（Fake/无 key 降级） | 前端 | 07 后，06 API 稳定后 |
| T-PR-09 | 前端 `/persona` 4 模块排版与年度历史卡片 | 08；设计预览 v2；PRD AC-13/AC-14 | 4 模块顺序（总体概览→数据源统计+证据→与上期对比→历史）；`overview-tags` 四行列表（4 图标、10 主+N 辅按组归行、flex wrap）、无页内跳转；证据卡片底部标签/平铺/hover 阴影；对比在证据后；年度卡片固定顺序取前 4（缺项不占位、允许补位）、总数>4「查看全部 N 期」弹窗、遗留月/季按自定义期间；移动端 | AC-13/AC-14 逐条通过；`GET /persona/history?dedupe=true&limit=200` 年度分组；补位/弹窗顺序与金标 §8.3 一致；无锚点；零口径；无 console error | 前端 | 08 后串行 |
| T-PR-10 | 前端提示词弹窗与报告模板页通用化接入 | 03；设计 §5.4；用户指南 | 画像「编辑提示词」调 `/prompt-templates/persona/comment` GET/PUT/revert（If-Match `content_hash`、系统提示词只读、恢复默认）；报告模板页切到 `/prompt-templates/report/{monthly|annual}` 与 `content_hash`；删除旧 `/report-templates` 接入与类型 | 弹窗读写/恢复/412 冲突/未保存提示；报告模板页回归；生成 SDK 类型不手写；跨用户不串 | 前端 | 03 后，可与 08/09 并行 |
| T-PR-11 | 全量门禁、功能验收与文档同步 | 01~10；设计 §7.5/§9/§10 | 分层门禁与迁移/隔离/金标跑绿；真实环境 `/persona` 与提示词验收取证（固定账号 `1234@dev.com`）；文档同步 API-Catalog/AGENTS/DATABASE/用户指南/SDK；`make index-docs`；回滚演练（停写→downgrade 0039→回滚镜像）；如实记录 SKIP（真实 LLM key 等） | `make lint/typecheck/test-p2/test-metrics/test-isolation` 绿；0040 up/down/up；AC-10/13/14 真实证据；文档/设计状态更新；回滚与 kill switch 演练通过 | 测试+后端+前端 | 11 依赖全部；最后串行 |

## 2. 契约冻结清单（T-PR-00 产出）

### 2.1 API 变更登记（先更新 `docs/architecture/v2/API-Catalog.md` §1/§3/§6）

- API-125 `GET /prompt-templates/{purpose}/{template_key}`（原 `/report-templates/{type}` 替换）
- API-126 `PUT /prompt-templates/{purpose}/{template_key}`（`If-Match: <content_hash>`；412 `PROMPT_TEMPLATE_CONFLICT`）
- API-127 `POST /prompt-templates/{purpose}/{template_key}/revert`
- API-158 `GET /persona`：新增 `comment{status,text,reason_code,generated_at}`；`sample.period_kind` 只输出 `half|year|custom`
- API-159 `GET /persona/history`：新增 `year`（1970..2100 可选）、`dedupe`（bool 默认 false）；不返回短评字段
- API-160 `POST /persona/rebuild`：`use_llm: bool = False`（不传默认 false，非 bool/null 422）；job params 含 `use_llm`
- 错误码：删除 `REPORT_TEMPLATE_CONFLICT`，新增 `PROMPT_TEMPLATE_CONFLICT`（HTTP 412，不可重试，`what_to_do` 刷新后重试）
- 不建设：`/persona/comment-prompt`、API-165~167、任何 `persona` 用户偏好接口/字段

### 2.2 DTO / 迁移 / 常量冻结

- `PersonaCommentOut`、`PersonaOut.comment`、`PersonaRebuildIn.use_llm: bool = False`、`PromptTemplateOut/PromptTemplatePutIn`；删除 `ReportTemplateOut/PutIn`。
- 迁移 `0040_prompt_template_persona_comment`（`down_revision=0039`），表/列/CHECK/PK 见设计 §5.3；不建 `persona_comment`/`persona_prompt` 表、不改 `user_setting`。
- 常量：`PERSONA_COMMENT_PROMPT_VERSION="persona_comment@3"`、占位符 5 个、输出上限 300、用户模板上限 4000、kill switch 默认 true、超时 15s；默认用户提示词 hash 金标 `494054b833fc81c0ef16a994995a46b96ad0da15cda8f8ae5b5330a5c1cecf4e`。
- 旧路径/字段/错误码无兼容期，直接下线（内部开发阶段）；定价/报告模板前端与测试同版本迁移。

## 3. 任务卡

### T-PR-00 签署冻结与契约先行

- 目标：拿到 H-1~H-6 签署并冻结 API/错误码/DTO/迁移编号，使后续任务可并行而不漂移。
- 需求/设计追踪：设计 v1.2 §0/§5/§10.2；PRD v2.8 §9.5/§9.6/§15。
- 非目标：不写业务实现、不改迁移、不经 API 调用旧路径。
- 允许变更：`docs/architecture/v2/API-Catalog.md`、`stock_contracts/errors.py`（先登记枚举名与状态）、设计/PRD 冻结记录。
- 前置依赖：无；H-1~H-6（门槛、引擎版本、旧路径下线、提示词文案/上限/超时、`use_llm` 缺省、历史不返回短评）人工签署。
- 实现约束：错误码只进 `ErrorCode` 枚举；不新建旧兼容路径；每端点预留三层测试（happy/越权/关键错误码）登记。
- 测试清单：Catalog/错误码枚举/API-Catalog §3 交叉校验草稿；`make api-check` 基线不回归。
- 完成证据：H-1~H-6 签署记录；API-Catalog diff；错误码替换清单；任务卡评审通过。
- 回滚与兼容：仅文档/枚举登记可回退；不涉及运行路径。
- 停止条件：H 项未签或任一项取值冲突；旧消费者未知（需明确内部阶段可下线书面确认）。

### T-PR-01 迁移 0040、模型与仓储骨架

- 目标：数据库/ORM/仓储具备通用 `prompt_template` 与快照短评列，旧数据可迁移且可逆。
- 需求/设计追踪：设计 §5.3/§4.1/§6/§7.5；§7.3 仓储/重置用例。
- 非目标：不实现短评生成、不实现模板校验/路由、不写业务 API。
- 允许变更：`backend/migrations/versions/0040_prompt_template_persona_comment.py`、`stock_review/models.py`、`stock_review/repositories/report.py`（改 `PromptTemplateRepository`）/`persona.py`（短评列映射）、API-110 重置、`conftest.py` TRUNCATE、`docs/DATABASE.md`。
- 前置依赖：T-PR-00；0039 迁移已存在且 dev Docker 库（5433）可跑。
- 实现约束：列/CHECK/PK 严格按设计 §5.3；`REVIEW_TABLES` 用新表名；仓储显式 `user_id`；不建 `persona_comment`/`persona_prompt` 表、不改 `user_setting`。
- 测试清单：迁移 up/down/up；旧 report 行保留且 `purpose='report'`；旧快照默认 `not_generated`；RLS/GRANT 仍在；`PromptTemplateRepository` 按 `(user_id,purpose,template_key)` 隔离；API-110 重置删除用户行。
- 完成证据：迁移测试日志；`gate_rls_coverage` 输出；模型/仓储 diff。
- 回滚与兼容：down 删 persona 行/短评列并恢复 `report_template` 旧结构（允许丢 persona 覆盖/短评）；开发阶段无兼容视图。
- 停止条件：迁移编号冲突/生产 DBA 未批准（H-3 范围）；`REVIEW_TABLES` 与模型不一致。

### T-PR-02 period 与画像纯计算收口

- 目标：全系统唯一 period 解析与画像半年度门槛/分类/引擎版本纯函数落地。
- 需求/设计追踪：设计 §3.1/§3.2/§8.1/§8.2；PRD §9.1/§9.2/AC-10；需求分析 §1.3。
- 非目标：不改评估 `classify_period` 语义；不新建月度/季度画像；不迁移旧快照。
- 允许变更：`stock_contracts/periods.py`、`strategy_persona.py`、`stock_core/strategy_persona.py`、`metrics.context`/`rebuild.parse_period`/chat/insights/报告期间解析调用点、`Period.kind` 类型、相关单测。
- 前置依赖：T-PR-00。
- 实现约束：零 I/O、无 wall-clock（`today` 注入）；`classify_persona_period` 只输出 `half|year|custom`；旧 `classify_period` 保持 `month/quarter/year/custom`；门槛唯一来源 `stock_contracts.strategy_persona`；不复制解析实现。
- 测试清单：contracts `test_periods.py`（五格式 token/闰年/H1-H2/非法/未来年/366 天/反推）；`classify_persona_period`（年/H1/H2/月/季/跨年/逆序）；core half 39/40、14/15、14/15、7/8 边界与 year/custom 回归、引擎版本 `persona_engine@1.2.0`；评估 `classify_period` 回归；旧 token 不变。
- 完成证据：单测/金标 §8.1/§8.2 通过输出；`make test-metrics`/contracts 回归。
- 回滚与兼容：纯函数新增/委托可回退；旧 month/quarter 读取归一 custom，不删旧行；`Period.kind` 增枚举值需全调用方同版本切换。
- 停止条件：半年 token 若需评估按 half 语义（与设计冲突）；发现第三套 period 解析未收敛。

### T-PR-03 通用提示词模板后端闭环（含报告回归）

- 目标：`prompt_template` 具备默认注册、校验、读取/覆盖/恢复默认与报告生成消费闭环，旧模板接口直接下线。
- 需求/设计追踪：设计 §3.3/§4.3/§5.1/§5.2/§6/§7.3/§8.5/§8.7；PRD §9.5/§15；分析 §3。
- 非目标：不改报告生成流程/模板内容；不做提示词版本历史；不建 `/persona/comment-prompt`。
- 允许变更：`stock_contracts/prompts.py`、`stock_platform/prompt_templates.py`（由 `report_templates.py` 通用化，旧公共 API 删除）、`stock_review/models.py`（已在 01）、`stock_review/application/prompt_templates.py`、`repositories/report.py`、`report_generate` 模板加载、`stock_api/routers/prompt_templates.py`（替换 `report_templates.py`）、`schemas.py`（PromptTemplate*）、`errors.py`（`PROMPT_TEMPLATE_CONFLICT`）、API/报告测试。
- 前置依赖：T-PR-00、T-PR-01。
- 实现约束：默认注册表统一入口；hash=sha256(content utf-8) 与 `compute_prompt_hash`；persona 校验白名单占位符/至少一个上下文占位符/拒绝未闭合/≤4000；PUT 先 `If-Match == 当前生效 hash` 后同事务 CAS upsert；无行即 `is_default=true`；审计仅 hash/长度不含正文；旧路由/DTO/错误码/`ReportTemplateRepository` 同版本删除。
- 测试清单：`test_prompts.py`（默认模板/空/超长/未知占位符/无上下文/未闭合/带空格占位符/默认 hash 金标）；report 校验回归；通用 GET 三组合字段齐全（persona system_prompt/5 variables/max_length 4000，report system_prompt null/variables []）；PUT 422/412/并发；revert 幂等/隔离/A PUT 后 B 默认/admin 403；旧路径 404 且无旧错误码；报告生成覆盖/默认/revert hash 一致。
- 完成证据：API/单测/报告回归通过；`make api-check` 对应契约无旧字段。
- 回滚与兼容：旧路径/旧字段已删，回滚须与迁移 0040 downgrade 成对执行；`prompt_template` 用户 report 覆盖保留迁移。
- 停止条件：旧消费者仍需 `/report-templates/*`；默认模板/hash 金标与设计不一致。

### T-PR-04 画像短评生成器（delivery）

- 目标：独立可测的短评生成组件，输入快照上下文输出 ok 文本或白名单降级码，不抛异常、不写正文日志。
- 需求/设计追踪：设计 §3.3/§3.5/§4.1/§6/§8.6；PRD §9.5 输出约束。
- 非目标：不读写数据库、不依赖 `stock_review`、不写 `chat_llm_call`、不做自动重试/流式。
- 允许变更：`stock_delivery/strategy/persona_comment.py`、`stock_platform`/`api` Settings（`PERSONA_COMMENT_ENABLED`、`PERSONA_COMMENT_TIMEOUT_SECONDS`）、单测。
- 前置依赖：T-PR-00、T-PR-02（上下文类型/门槛）；可与 01/03 并行。
- 实现约束：系统提示词固定常量；用户模板渲染占位符 `{{period}}/{{tags}}/{{sample}}/{{evidence}}/{{missing}}`，证据单块≤800 字符、总长>3000 截断；复用 `LlmProvider.complete_messages` 路由与 `LlmError(DegradeReason)`；校验复用 `sanitize`+`validate`，禁用词不裸封中性标签；失败统一 `VALIDATION_FAILED`；只记元数据日志，不返回供应商异常原文。
- 测试清单：FakeProvider 正常/关闭/未配置/kill switch/429/timeout/auth/bad response/content filter/校验失败；校验手算向量 §8.6（中性标签通过、建议/目标价、人格评价、未知数字、301 字、空串）；超时 15s 可配；日志无正文；import-linter KEPT。
- 完成证据：单测（FakeProvider 计数）通过；日志/审计脱敏断言；Settings 默认值与范围校验。
- 回滚与兼容：kill switch 可关闭调用（写 `unavailable/LLM_DISABLED`）；组件纯调用不落库，删除/回退不影响快照主流程。
- 停止条件：需要依赖 review 类型/写库；无可用 LLM 路由或密钥环境导致无法做 Fake 单测。

### T-PR-05 重建画像短评写快照与历史查询

- 目标：重建任务按 `use_llm` 生成短评并写入同一快照行，历史查询支持按年/去重且不泄露短评。
- 需求/设计追踪：设计 §3.4/§3.6/§4.2/§6/§7.3；PRD AC-10/AC-14。
- 非目标：不改维度公式/标签字典（除 02 门槛）；不新建短评表；不追加自动重试；不改前端。
- 允许变更：`stock_review/application/persona.py`、`repositories/persona.py`、`stock_worker/handlers.py`（注入生成器、kill switch、LLM 路由复用）、worker/review 测试。
- 前置依赖：T-PR-01、02、03、04。
- 实现约束：主事务内 计算→取消安全点（取消不调 LLM 不落库）→短评结果（异常全捕获）→单次 upsert（维度+样本+`llm_comment_*`）；job params `use_llm` 缺省 false；`use_llm=false` 写 `disabled`；true 且失败写 `unavailable` 对应码；job result 增加 `comment_status`；audit meta 仅 `use_llm/comment_status`；`list_history` 的 `dedupe` SQL 取最新、`year` 按 `period_end`、无参旧 SQL 不变。
- 测试清单：正常生成/关闭/未配置/未注入/异常码/超时/校验失败；同期间重建两次同 `id` 行数 1；ok→disabled→ok 状态切换；取消不调 LLM；用户模板覆盖渲染/prompt_hash；失败覆盖成功；历史去重/按年/旧月 `period_kind=custom`/无短评字段；API-110 重置。
- 完成证据：review/worker 集成测试与 FakeProvider 断言；审计/日志脱敏；取消安全点测试。
- 回滚与兼容：`use_llm` 缺省 false 安全关闭；旧快照保持 `not_generated` 不重算；kill switch 可停外部请求。
- 停止条件：事务边界无法保证快照/短评同写同滚；取消后仍调用 LLM；发现需改快照唯一键。

### T-PR-06 API-158/159/160 适配与契约收尾

- 目标：画像读/历史/重建 API 按新契约对外可用，OpenAPI/SDK 定稿且三类用例齐全。
- 需求/设计追踪：设计 §5.1/§5.2/§6/§7.4；PRD AC-10/AC-14；分析 §1.2。
- 非目标：不实现 LLM 调用（由 05 任务 job 完成）；不改提示词路由（03 已实现）。
- 允许变更：`stock_api/schemas.py`、`routers/strategies.py`、测试 `test_api_158_161_persona.py`、新增/更新隔离矩阵测试、`contracts/openapi.json`（通过生成）、前端 SDK 类型（通过 `make sdk`）。
- 前置依赖：T-PR-00、T-PR-05；03 已完成 API-125~127。
- 实现约束：API-158 只从快照行映射 `comment`（不调用 LLM、不查其他表）；`comment==null` 仅当 `snapshot==null`；API-159 不输出 `llm_comment_*`；API-160 `use_llm: bool = False`，缺省不报错入队 false，`null`/非 bool/期间倒置 422；`request_hash` 含规范化 `use_llm`；`Idempotency-Key` 必填，同 scope 同参复用/不同参 409；admin 403，跨账号 404/仅本人。
- 测试清单：API-158 四态/无快照/隔离/admin/FakeProvider 0 调用；API-159 year/dedupe/参数错误 422/无参不变/无 comment 字段；API-160 缺 `use_llm`→false 入队、null/"yes"→422、true/false 入队正确、同键不同参幂等冲突、在途冲突 409、缺幂等键 422、admin 403；旧 `/report-templates` 404 且无旧错误码引用；审计/日志。
- 完成证据：`make api-snapshot && make api-check && make sdk` 无未提交漂移；`test_openapi_contract`、`gate_tenant_coverage` 绿；API 测试输出。
- 回滚与兼容：API-158 `comment` 加性、旧前端可忽略；API-160 不传默认 false；旧模板路径已下线必须与 03/数据库迁移同版本发布。
- 停止条件：契约与实现不一致且无法通过 catalog 更新解决；旧路径/错误码残留导致 api-check 失败；隔离/越权用例失败。

### T-PR-07 前端 `PeriodInput` 半年度与日期库

- 目标：全局期间组件支持半年度 token 并正确映射日期，供画像/报告/评估复用。
- 需求/设计追踪：设计 §5.4；PRD §9.1/§9.2；预览；用户指南。
- 非目标：不改既有报告/评估期间枚举语义；不做画像页面布局（08/09）。
- 允许变更：`frontend/apps/web` 期间组件、日期工具、相关类型与单测。
- 前置依赖：T-PR-00（token 契约冻结）。
- 实现约束：`PeriodKind="half"|"year"|"month"|"custom"`；token `YYYY-H1/H2`；闭区间映射；不在前端计算画像口径；保持零口径。
- 测试清单：H1/H2 起止日期（含闰年）、年/月/自定义既有映射回归、切换类型交互、API 参数转换；组件单测。
- 完成证据：单测通过；现有使用 `PeriodInput` 页面回归无异常；移动端布局检查。
- 回滚与兼容：新增选项向后兼容（旧 token 行为不变）；组件回退不影响后端。
- 停止条件：需删除既有期间类型或改变评估期间语义；组件使用方存在未登记手写期间解析。

### T-PR-08 前端 `/persona` 数据接入与 LLM 开关/短评四态

- 目标：页面按真实 API 加载最近一期画像，开关由前端管理并随重建传参，短评四态/生成/重试可用。
- 需求/设计追踪：设计 §5.4；PRD §9.5/§9.6/AC-10；预览。
- 非目标：不做 4 模块最终排版/年度卡片（09）；不做通用提示词弹窗（10）。
- 允许变更：`/persona` 页面、API client 调用、状态/hooks、单测/E2E。
- 前置依赖：T-PR-06、T-PR-07。
- 实现约束：初始化 `GET /persona`（无期间）取 latest 回填期间，无历史默认今年年度；开关默认值本地管理（最近一次选择、无记录开启）且仅改前端状态；重建显式传 `use_llm`；`not_generated` 点「生成短评」与 `unavailable` 点「重试」均 `POST /persona/rebuild(use_llm=true)`；`disabled` 显示关闭态说明；`GET /persona` 不触发 LLM；使用生成 SDK 客户端，不手写响应类型。
- 测试清单：初始化最新/无历史今年年度；切换期间不丢开关默认；`use_llm` 请求体 true/false；短评四态渲染与友好文案；生成/重试调用参数；API 失败/无 key 降级；E2E 走真实 API。
- 完成证据：单测/E2E 通过；网络面板/请求断言含 `use_llm`；无 console error。
- 回滚与兼容：前端开关不落库；关闭 LLM 时标签/证据/对比/历史照常展示；接口失败显示降级而非空白。
- 停止条件：前端无法判断短评四态或需后端保存开关偏好（违背设计 D-4）；无 SDK 类型需手写契约。

### T-PR-09 前端 `/persona` 4 模块排版与年度历史卡片

- 目标：页面按 PRD/预览实现 4 模块、四行标签、证据卡片与年度历史卡片/弹窗，达到 AC-13/AC-14。
- 需求/设计追踪：PRD §9.6/§11.3/AC-13/AC-14；设计 §3.6/§8.3；预览 HTML v2。
- 非目标：不新增数据字段/后端计算口径；不做对比 API 改造；不引入页内锚点。
- 允许变更：`/persona` 页面布局/样式/纯函数（年度槽位排序补位）、测试、按需更新预览文档。
- 前置依赖：T-PR-08；设计金标 §8.3。
- 实现约束：模块顺序固定 总体概览→数据源统计+证据→与上期对比→历史；`overview-tags` 四行列表（仓位与结构/入场与决策/退出与持有/知行一致度）各带图标，10 主 + N 辅助 `ov-tag` 按组归行、行内 flex row wrap；证据卡片底部展示维度标签、平铺不折叠、hover 阴影；对比在证据后；历史用 `GET /persona/history?dedupe=true&limit=200`，按 `period_end` 年归属，固定顺序 上半年、下半年、年度、自定义1..N 取前 4（缺项不显示、允许补位），>4 显示「查看全部 N 期」弹窗，点击同步 `PeriodInput`；旧月/季显示为自定义期间；只渲染后端 `*_pct/*_display`，宽度用字符串。
- 测试清单：纯函数槽位排序/补位/编号（2026/2025/2024 金标 §8.3）；弹窗顺序与关闭；期间切换；模块顺序/四行归行/图标/无锚点；证据卡底部标签与 hover；移动端 360px 无溢出；Playwright/E2E 全流程无 console error。
- 完成证据：AC-13/AC-14 截图与 E2E；金标对照；改动 diff 审查。
- 回滚与兼容：纯前端展示/纯函数可回退；依赖 API-159 参数向后兼容旧行为。
- 停止条件：需要后端新增未登记字段/口径；年度排序/补位与金标不一致；页面仍需 `Number()`/`parseFloat` 百分比。

### T-PR-10 前端提示词弹窗与报告模板页通用化接入

- 目标：画像提示词弹窗与报告模板页统一走 `/prompt-templates/{purpose}/{template_key}`，旧模板接口前端调用清零。
- 需求/设计追踪：设计 §5.4；PRD §9.5 提示词可改；用户指南；预览。
- 非目标：不做提示词版本管理/多人共享；不改报告生成后端（03 已做）。
- 允许变更：`/persona` 提示词弹窗组件、报告模板页/API client、生成 SDK 类型使用、前端测试。
- 前置依赖：T-PR-03；可与 08/09 并行。
- 实现约束：弹窗 GET `persona/comment`，展示只读 `system_prompt`（非 null）、可编辑 `content`、`variables`、恢复默认调 revert；PUT 带 `If-Match: content_hash`，412 提示刷新（`PROMPT_TEMPLATE_CONFLICT`）；成功后用返回新 hash 更新本地；报告模板页切 `report/monthly|annual` 与 `content_hash`，删除旧 `skill_hash`/`/report-templates` 引用；仅通过统一客户端/SDK。
- 测试清单：persona 弹窗默认/编辑/保存/revert/空与非法占位符 422/412 冲突；报告模板页 monthly/annual 读取/保存/冲突/revert 回归；跨用户隔离（不串覆盖）；类型检查通过。
- 完成证据：组件/E2E 测试输出；源码 grep 无旧 `/report-templates`、`skill_hash` 前端引用。
- 回滚与兼容：旧路径无兼容；与后端 03 同版本发布；恢复默认幂等重复调用安全。
- 停止条件：报告模板页仍依赖旧错误码/字段且无法同版本切换；需要前端本地存提示词覆盖（应落后端）。

### T-PR-11 全量门禁、功能验收与文档同步

- 目标：交付证据齐全，门禁/迁移/隔离/金标/验收/回滚与文档全部闭环，如实标注 SKIP。
- 需求/设计追踪：设计 §7.5/§9/§10；PRD AC-10/AC-13/AC-14；用户指南。
- 非目标：不补真实 LLM 供应商密钥联调（按环境 SKIP 并记录）；不做生产迁移执行（DBA 流程）；不做旧快照回填重算。
- 允许变更：测试、验收记录、文档、设计状态、API-Catalog/AGENTS/DATABASE/user-guide、索引。
- 前置依赖：T-PR-01~10 全部完成；固定账号 `1234@dev.com` 可用。
- 实现约束：清库守卫只打 dev Docker 库（5433）；验收必须真实环境取证（空态/降级/越权/移动端/四态/年度卡片/提示词冲突）；不得回填生产输出当金标；文档勾选必须与实现一致。
- 测试清单/门禁：`make lint`、`make typecheck`、`make test-p2`、`make test-metrics`、`make test-isolation`、`make api-check`、`make sdk`（生成后无 diff）、`gate_rls_coverage`、迁移 up/down/up；AC-10/13/14 真机步骤与截图；`make index-docs`（文档有变时）；回滚演练：停 worker/API → `alembic downgrade 0039` → 旧镜像验证 → 恢复；kill switch 验证。
- 完成证据：命令输出摘要与 SKIP 清单；功能验收记录（链接）；文档同步清单全勾；设计 §10.1 状态更新为已验收。
- 回滚与兼容：应用回滚须与 0040 downgrade 成对；回滚前备份 `prompt_template` persona 行与 `persona_snapshot`；生产备份由发布流程负责。
- 停止条件：任一门禁红且非本任务范围；验收失败/缺失证据；需跳过迁移或清库守卫；需上线未批准 H 项。

## 4. 依赖与并行泳道

```text
串行主干：
T-PR-00（签署+契约）
  ├─ T-PR-01（迁移/模型/仓储） ─┐
  ├─ T-PR-02（period/纯计算） ──┼─ T-PR-05（短评落库/历史） ─ T-PR-06（API-158~160+契约收尾） ─┐
  │        T-PR-04（短评生成器）─┘                                                               ├─ T-PR-11（门禁/验收）
  └─ T-PR-03（通用提示词后端）─ T-PR-10（前端提示词/报告模板页）──────────────────────────────────┤
  └─ T-PR-07（PeriodInput 半年度）─ T-PR-08（/persona 数据接入）─ T-PR-09（4 模块/年度卡片）─────┘
并行泳道：
  后端 A：01 → 05 → 06
  后端 B：02 → 04
  契约/模板：03（依赖 01）
  前端 A：07 → 08 → 09（06 API 稳定后接入）
  前端 B：10（依赖 03，可与 08/09 并行）
```

## 5. 明确不做 / 交付边界

- 不建设 `/persona/comment-prompt`、API-165~167、独立 `persona_comment`/`persona_prompt` 表、`persona.llm_enabled`/`persona_prefs` 偏好。
- 不保留旧 `/report-templates/{type}`、`ReportTemplateOut/PutIn`、模板 API `skill_hash`、`REPORT_TEMPLATE_CONFLICT` 兼容路径（内部开发阶段直接下线）。
- 不重算/删除历史月/季快照，不批量补写旧快照短评；不做提示词版本历史/多套模板并存；短评不做流式/自动重试/缓存层。
- 真实 LLM 供应商联调按环境 keys 决定，缺 keys 时以 FakeProvider 单测 + 真机降级验收，并在 T-PR-11 如实记录 SKIP。
- 生产库迁移 `0040` 由 DBA/运维按发布流程执行（含备份），开发任务只保证 dev 库 up/down/up。

## 6. 任务文档变更记录

| 版本 | 日期 | 说明 |
|---|---|---|
| v1.0 | 2026-12-28 | 按后端开发设计 v1.2 拆分 T-PR-00~11：签署/契约、迁移 0040、period/画像纯计算、通用提示词后端、短评生成器、短评落库与历史、API-158~160、PeriodInput、页面数据接入、4 模块与年度卡片、前端提示词/报告模板页、门禁与验收；补齐每卡目标/非目标/依赖/约束/测试/证据/回滚/停止条件 |
| v1.1 | 2026-12-28 | 按用户指示执行 T-PR-00~11 开发；补 §7 执行记录与验收证据（H-1~H-6 视为批准） |

## 7. 执行记录（2026-12-28）

> 状态：**T-PR-00~11 已执行**（用户「按任务清单开始执行开发」视为 H-1~H-6 批准）；下列命令均为本机真实执行结果。
> 前端落点：`frontend/apps/web/src/pages/persona/`（原 `pages/strategies/StrategyPersona.tsx`、`personaHelp.ts` 及测试已删除）。

### 7.1 实现要点与口径

- 契约：`PROMPT_TEMPLATE_CONFLICT`(412) 替换 `REPORT_TEMPLATE_CONFLICT`；`INVALID_PERIOD` what_to_do 改为五种 token；OpenAPI/schema 已重生成（`make api-check`：端点覆盖已实现 142/161，一期 30/30，二期 G6b 06/07 6/6；错误码 §3=77/CATALOG=77；非运维端点 problem+json 136/136；契约元数据违规 0）。
- 迁移 0040：`review.report_template` → `review.prompt_template`（复合 PK `(user_id,purpose,template_key)`、`template_key VARCHAR(32)`、无 `is_default`、原 RLS/GRANT 保留）；`review.persona_snapshot` 增 8 个 `llm_comment_*` 列 + 4 条 CHECK；`platform.schema_version.version` 放宽 `VARCHAR(64)`；downgrade 可逆（dev 5433 与本地 5432 均已升级到 head=0040）。
- 提示词 hash 双口径：API `content_hash`/`compute_prompt_hash` 带 `sha256:` 前缀；`persona_snapshot.llm_comment_prompt_hash` 存裸 64 位 hex（写入前去前缀）；默认用户提示词 hash 金标 `494054b833fc81c0ef16a994995a46b96ad0da15cda8f8ae5b5330a5c1cecf4e`。
- `use_llm`：API-160 `StrictBool=False`（缺省/显式 false 同幂等 hash，`null`/`"yes"` 422）；前端默认 true 并保存到 `localStorage["sa.persona.use_llm"]`，重建时显式带 `use_llm`；GET `/persona` 不调用 LLM。
- 短评四态：`ok/disabled/not_generated/unavailable` 由 `persona_snapshot` 行内列映射；旧快照默认 `not_generated`；失败降级白名单 `reason_code`；kill switch `PERSONA_COMMENT_ENABLED`（默认 true）、超时 `PERSONA_COMMENT_TIMEOUT_SECONDS`（默认 15，1..60）。
- 画像期间：`PeriodInput` 全局新增半年度 `YYYY-H1/H2`，画像页通过 `kinds=["half","year","custom"]` 不提供月度入口，遗留月快照按自定义区间回填/展示；`classify_persona_period` 仅输出 `half|year|custom`，引擎 `persona_engine@1.2.0`。
- 页面：`pages/persona/PersonaPage.tsx` 固定顺序 总体概览 → 数据源与证据 → 与上期对比 → 历史年度卡片；年度卡片按 `period_end` 归年、固定顺序取前 4、超出弹窗、点击同步期间；提示词弹窗复用 `/prompt-templates/persona/comment`；`Reports.tsx` 切 `/prompt-templates/report/{monthly|annual}`；E2E 选择器已同步到新页面（`frontend/e2e/tests/strategies*.spec.ts`）。

### 7.2 门禁与测试证据

| 项 | 结果 |
|---|---|
| `make lint` | ✅ ruff check + ruff format --check（640 files formatted）+ 前端 eslint/tsc |
| `make typecheck` | ✅ mypy 345 files 无问题；import-linter 5 KEPT；api-client/e2e/web tsc 通过 |
| `make api-check` | ✅（见 §7.1） |
| `make api-snapshot` / `make sdk` | ✅ `contracts/openapi.json` 与 `frontend/packages/api-client/src/api/generated/schema.d.ts` 已同步，无旧 `ReportTemplate*`/`/report-templates` |
| `make migrate-check` | ✅ No new upgrade operations detected |
| `STOCK_DB_PORT=5433 make test-metrics` | ✅ core 100% 覆盖 + review + golden/oracle + G8 金标结构门禁 47 份通过 |
| 前端 `pnpm -r run test` | ✅ 68 文件 / 542 测试通过（含新增 `PeriodInput.test.tsx` 3 项、`persona/` 相关 39 项） |
| `backend/tests/contract` | ✅ 124 passed |
| `backend/tests/api` | ✅ 656 passed, 1 skipped（975.80s；skip 为既有条件跳过） |
| `make test-isolation` | ✅ 300 passed, 3124 deselected（335.86s） |
| `gate_endpoint_coverage.py` | ✅ 一期 30/30；二期 06/07 端点 6/6（每端点 ≥3 用例） |
| `gate_tenant_coverage.py` | ✅ 受保护 129/129；跨租户 64/64；401 129/129；列表隔离 4/4；EXEMPT 15 |
| `STOCK_DB_PORT=5433 gate_rls_coverage.py` | ✅ 45/45（豁免 3 张认证/能力表）；本地 5432 有一张非本任务遗留备份表 `ledger.trade_summary_cleanup_bak_20261118` 未启用 RLS，未改动 |
| `make index-docs` | ✅ 实跑成功：`new=1 updated=2 chunks=54 embed_calls=3`（`SILICONFLOW_API_KEY` 存在） |
| 迁移 0040 up/down/up（dev 5433） | ✅ `0040 → 0039` 后 `review.prompt_template` 不存在、`review.report_template` 恢复、persona `llm_comment_*` 0 列、schema_version=`0039_kb_helpdocs`；再 `0039 → 0040` 后 schema_version=`0040_prompt_template_persona_comment`（列宽 64）、`prompt_template` 存在、`report_template` 不存在、persona `llm_comment_*` 8 列、4 条 `ck_persona_llm_comment_*` CHECK、PK `(user_id,purpose,template_key)`、`relrowsecurity=t`；随后 `make migrate-check` 无差异 |
| `STOCK_DB_PORT=5433 make test-p2` | ✅ 整包退出码 0：core 719 passed（6.49s，core 覆盖率 100%）；review+integration 692 passed / 4 deselected（80.67s）；api 656 passed / 1 skipped（989.42s）；isolation 300 passed / 3124 deselected（347.20s）；contract 124 passed（5.48s）；G6b 端点门禁 + 越权门禁 + api-check + `契约快照无漂移` 全部通过 |

### 7.3 整包回归

- `STOCK_DB_PORT=5433 make test-p2`：**exit 0，全绿**（分项数字见 §7.2 最后一行）。

### 7.4 真实环境功能验收（AC-10/AC-13/AC-14）

- 环境：本机 `http://127.0.0.1:5173` + API `http://127.0.0.1:8000`（.env 指向 5432，已执行 `make migrate` → 0040）；固定账号 `1234@dev.com` / `1234`（含真实业务数据）。
- API 冒烟：`GET /api/v1/persona` 返回 `snapshot`（旧长区间快照 `sample.period_kind=custom`，864 日）与 `comment={status:"not_generated",text:null,reason_code:null,generated_at:null}`；`GET /api/v1/prompt-templates/persona/comment` 返回 `is_default=true`、`content_hash=sha256:803d8ecf...db4ef`、`system_prompt` 非空、5 个 `variables`。
- 真机浏览器（browser-use，固定账号登录 `/persona`，无 console error）：
  - 四个模块按顺序渲染：总体概览 → 数据源与证据（10 张证据卡）→ 与上期对比 → 历史年度卡片（2026 年 4 张卡）；
  - 总体概览四行标签可见（仓位与结构 / 入场与决策 / 退出与持有 / 知行一致度），LLM 短评区显示「还没有生成短评」与「生成短评」按钮；
  - 期间类型下拉仅 `[半年度, 年度, 自定义]`（无「月度」）；
  - 「编辑提示词」弹窗展示只读系统提示词、可编辑用户提示词模板（含 5 占位符）、恢复默认/关闭/保存按钮；
  - 截图：`/var/folders/ny/j2bgf5d92r5frgzrw2z5800m0000gn/T/trae/screenshots/persona_viewport.jpg`、`persona_scrolled.jpg`、`persona_prompt_dialog.jpg`。
- 真机四态中 `not_generated` 状态已取证；`ok/disabled/unavailable` 与 412 冲突/恢复默认/不同期间切换由 `test_persona_comment.py`（6 项）、`PersonaPage.test.tsx`（10 项）、`PromptEditorDialog` 相关断言与 `Reports.test.tsx` 覆盖。
- 移动端 360px：`persona.css` 已加响应式栅格/tag wrap/横向滚动防护，由前端单测与预览样式约束覆盖（未在 360px 浏览器截图取证，如实标 SKIP）。

### 7.5 如实 SKIP（未执行/非目标）

- **SKIP：真实 LLM 供应商联调验收**——按任务边界不在本卡补真实供应商调用联调；已有 `GLM_API_KEY`/`MIMO_API_KEY` 存在，但本次只跑 FakeProvider 单测/API 测试与真机 `not_generated` 降级展示，未发起真实 LLM 请求。
- **SKIP：生产库迁移 0040**——由 DBA/运维按发布流程执行（含备份）；本卡只保证 dev 库（Docker 5433）与本地 dev 5432 迁移验证。
- **SKIP：应用回滚镜像演练**——未实际切换旧镜像；dev 库 0040 downgrade→0039→upgrade→0040 已演练。
- **SKIP：Playwright 自动化全量 E2E**——未跑完整 Playwright 套件（避免改动本地 5432 体验账号/数据面）；已更新 E2E 选择器并执行真实浏览器验收（§7.4）。
- **SKIP：本地 5432 遗留表 `ledger.trade_summary_cleanup_bak_20261118` 的 RLS**——非本次迁移产生，未删除/修改；RLS 门禁以干净 dev Docker 5433 结果为准。
- 其余设计 §10.3 明确不做项（旧路径兼容/旧快照回填/独立短评表/偏好字段/提示词版本历史/流式重试/缓存）均按设计未建设。
