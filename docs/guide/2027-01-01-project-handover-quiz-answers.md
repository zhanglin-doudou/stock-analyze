# stock-analyze 交接问答测试 · 答案卷

> 配套：[交接文档](2027-01-01-project-handover.md) ｜ [题目卷](2027-01-01-project-handover-quiz.md)
> 用法：先做题再看本卷。每题给「参考答案 + 对应章节」，答案要点对齐即可，不要求逐字一致。

---

## A. 项目与架构

**A1.** 面向个人 A 股投资者的交易复盘平台：把券商对账单变成可复盘的回合、净值、指标、归因与结论。核心模块：账单导入/流水维护、FIFO 回合与回合洞察、资产/净值与基准三线、18 项指标、五因子归因与板块配置、认知策略与人物画像、LLM 报告与分享、星星助手问答。（§1.1）

**A2.** 一期已完成（30/30 端点验收）；二期核心已落地（回合、净值、资产、18 指标、Dashboard、API-083、板块、归因、洞察、偏好、映射 v2、LLM 报告、认知策略、人物画像、基准三线、RAG、分享）。二期暂停 5 项：导出（API-059/060）、隐私 API-057 与行为规则 API-058、导出前端页、越权全量（Period2-14；`make verify-p2` 已提供）、前端零口径完整规则。（§1.2）

**A3.** 浏览器 SPA → 宿主 Caddy（TLS）→ web nginx（静态 + `/api` 反代/限流/安全头）→ FastAPI api × N → 应用层（review/ledger）→ PostgreSQL（RLS）。`core` 是零 I/O 纯计算内核，由应用层单向调用；`market.*` 是公共缓存（无 RLS），只由 CLI 在 live 模式同步；CLI（`stock_api.cli`）负责行情/板块/基准同步、索引、seed，API 读路径不联网。（§3.1、§4.7）

**A4.** L1 `stock_contracts`（无依赖）；L2 `stock_core`（只依赖 contracts）；L3 `stock_platform`（contracts/core）；L4 `stock_ledger`/`stock_review`/`stock_delivery`（contracts/core/platform，delivery 可依赖 review，反向不可）；L5 `stock_api`/`stock_worker`（可依赖全部下层）。由 import-linter 强制，`make typecheck` 即跑，违反阻断提交；共享对象应上提到 contracts。（§3.2）

**A5.** 需求是单机部署、单人维护、100 用户量级；模块化单体部署简单、调试集中、事务一致、成本低；api 无状态可水平扩，worker 可独立扩；后续可平滑演进到多机/托管 PG/K8s。代价：单机是单故障域、PG 单点、扩展上限受单机资源约束（缓解：api≥2 副本 + PITR + 重建 SOP）。（§3.1、ADR-0013、§10）

**A6.** `openapi.json` 由 `make api-snapshot` 从 FastAPI 生成；`schema.d.ts` 由 `make sdk`（openapi-typescript）生成。都不能手改。顺序：API-Catalog → `openapi_meta.OPERATION_META` → router/schema → 用例/隔离矩阵/契约计数/门禁常量 → `make api-snapshot && make api-check && make sdk` → 前端接入。（§4.4、§9.3）

**A7.** 外部数据源：akshare（行情/THS 目录）、同花顺板块详情页（成分抓取，需 cookie）、中证指数 csindex（基准成分权重）；由 CLI 在 `MARKET_MODE=live` / `SECTOR_MODE=live` 下同步写入 `market.daily_bar` / `market.pull_range` / `market.sector*` / `market.instrument` 等公共缓存；replay 模式读 `fixtures/market/`。API 读路径只读缓存、不联网。（§2、§3.1、§4.12、§4.13）

**A8.** 任选 4 个：ECharts、Playwright 作为前端测试框架（仅后端截图用）、Redis/Celery/Kafka、K8s、MSW。原因：项目明确未引入，不要假设已安装（依赖/lock 里没有或仅作为可选 peer），引入需走设计评审。（§2）

---

## B. 硬约束与契约

**B9.** 浮点误差会在对账/收益复算里累积成假断链。标度：金额 2 位、价格 6 位、数量 4 位、比率 8 位；内部用 `Money/Price/Qty/Ratio`（`Scaled` 子类，整数 `units`），DB 列 `*_units`（BigInteger）；API 边界用 `str(Money(...))` 转定点字符串；禁止用 float 构造 `Scaled`。（§4.1）

**B10.** 统一时间来源，保证可确定性复放：生产 `SystemClock`（UTC 存储、东八区业务日），测试 `FrozenClock`；domain/core/application 禁止直接取系统时间，否则时间相关逻辑无法测试、seed 无法复现。（§4.2）

**B11.** 应用层：仓储方法显式收 `user_id`（`TenantContext` 只从 token 取），让隔离边界可审查、可单测；数据库层：RLS 策略 `tenant_isolation` + 每事务 `SET LOCAL app.user_id` + 非 owner 非 BYPASSRLS 角色。只靠应用层单点失误即泄漏；只靠 RLS 对开发者不友好、难调试且策略需逐表维护，双层是 defense in depth。（§4.3、ADR-0020）

**B12.** `stock_owner`：迁移/测试（owner 不受 RLS）；`stock_app`：API/worker 运行时（非 owner、NOBYPASSRLS、仅 DML，受 RLS）；`stock_backup`：只读备份/校验。应用用 owner/超级用户会绕过 RLS 掩盖隔离缺陷。worker 的 `queue_db`（owner）只用于跨租户 `claim/reap/heartbeat` 队列控制面，handler 业务读写仍走 app 会话。（§4.3、DATABASE §2）

**B13.** `SET LOCAL` 只在当前事务生效，事务结束自动失效，避免连接归还池后变量残留导致串号；忘了设则 RLS 谓词 fail-closed 返回 0 行（写会违反策略）。缓解：`SET LOCAL` + 连接归还钩子强制 `RESET` + 应用角色无 BYPASSRLS + 并发串号专项测试。（§4.3、DATABASE §5）

**B14.** 跨账号资源越权 → 404 + `NOT_FOUND`（不泄露资源存在性，防枚举探测）；admin 读业务明细 → 403 `ADMIN_CANNOT_READ_TRADES`（这是身份/角色越权，不是资源归属越权，管理员身份是公开的）。（§4.3、根 AGENTS 坑 7）

**B15.** RFC 7807 `application/problem+json`：`type/title/status/detail/instance` + `code/user_message/what_to_do/retryable/request_id/errors[]`。禁止 `HTTPException`/字符串错误码是为了统一走中间件、保证六字段、且 `make api-check` 能校验错误码枚举与文档一致。新增错误码改：`stock_contracts/errors.py` → API-Catalog §3 → `make api-check`。（§4.4）

**B16.** 不是错误码，是 200 响应里的降级语义/响应字段（`missing[]` 码如 `SECTOR_DATA_MISSING`、`SECTOR_BENCHMARK_WEIGHTS_MISSING`；`sample_status`/`status=blocked/insufficient/degraded`）；不可用数值显式 `null`，不输出 0；降级不是失败，不用错误体。（§4.4、§6）

**B17.** ① `scripts/ci/gate_endpoint_coverage.py` 的端点计数常量（`EXPECTED_ALL_ENDPOINTS` 等）；② `stock_api/openapi_meta.py` 的 `OPERATION_META`（api_id/scope/idempotent/async/error_codes）；③ `backend/tests/isolation/test_isolation_matrix.py` 四张矩阵（或 `gate_tenant_coverage.py` 的 `EXEMPT` 写明原因）。漏改分别报端点总数/二期计数不一致、契约测试 `KeyError`、越权/401 覆盖缺失。每端点 ≥3 条用例（happy/越权/关键错误码），命名 `backend/tests/api/test_api_NNN_*.py`。（§4.4、backend/AGENTS §1）

**B18.** 会话 access JWT（HS256，15min，只存内存）、refresh token（不透明串，DB 存 SHA-256，轮换+复用检测，HttpOnly cookie `sa_refresh`，30d）、PAT（`pat_`+43 字符，仅创建时明文返回，DB 存哈希，scope read/write，read 只允许 GET/HEAD）。（§4.5）

**B19.** 长期凭据移出 JS 可见范围：XSS 最多拿到 15 分钟 access；refresh 走 cookie 后 JS 读不到，且同源部署无需 CORS。`SameSite=Lax` 防跨站 POST 携带 cookie（CSRF 兜底）。`Secure` 由 `STOCK_AUTH_COOKIE_SECURE` 显式配置，缺省仅 `STOCK_ENV=prod` 为 true，本地 http 关闭。（§4.5、ADR-0027）

**B20.** 写操作三件套：`Idempotency-Key`（16~128 字符）、审计留痕（不含敏感明文）、RFC 7807 错误体。长任务：`202 Accepted` + `Location: /api/v1/jobs/{id}`，SSE 进度 + `GET /jobs/{id}` 轮询兜底，可取消/续跑。（§4.6）

**B21.** 作用域 `(user_id, key)`；同 key 同 body → 重放首次响应（同一 job_id/body，`Idempotency-Replayed: true`）；同 key 异 body → 422 `IDEMPOTENCY_KEY_REUSED`；首次仍在执行 → 409 `IDEMPOTENCY_IN_PROGRESS`（附 job_id）。（API-Catalog §0.6）

**B22.** 避免凭证来源歧义与混淆攻击；同时带两种 → 401 `MULTIPLE_CREDENTIALS`；所有 401 必须带 `WWW-Authenticate: Bearer realm="api"`。（API-Catalog §0.2）

---

## C. 异步任务与 worker

**C23.** 少一个有状态中间件（单人运维友好）；任务与业务同库，可在同一事务「写结果+完成标记」；吞吐足够。出队用 `FOR UPDATE SKIP LOCKED`；租约（默认 90s）防 worker 崩溃后任务永久占用，心跳续租防长任务被误回收，过期回收（reaper）把过期租约任务放回重跑。（§4.6、ADR-0015）

**C24.** 同一 scope 同一时刻只允许一个活跃 job；靠 `(kind, scope_key) WHERE status IN (pending, running)` 部分唯一索引 + 入队前检查。同参复用返回既有 job_id（`X-Job-Reused`），异参 409 `JOB_ALREADY_RUNNING`。（§4.6）

**C25.** API-082：`sync_asset_quotes → build_assets`（成功后入队 `build_trade_context`）；API-083：`sync_asset_quotes → rebuild_period`（单事务 rounds→assets→nav→metrics）；API-039/自动调度：`sync_asset_quotes → rebuild_period → report_generate`。入口 job 终态 `result_ref=/api/v1/jobs/{下一段 job_id}`，逐段串联；202 响应 `type` 保持不变（build_assets/rebuild_period/report_generate），`job_id` 指向入口 sync job。（§4.6）

**C26.** detecting 阶段：确定目标日期区间（full/auto）→ 按买卖数量经 `PositionReplay` 推演每只证券的持仓区间（跳过不需要行情的证券）→ 查 `market.daily_bar` 覆盖求缺口（含 `end` stale 缺口，回溯窗 45d）→ 生成补拉计划。不调用 `compute_daily_valuations`/`load_prices` 是为了避免重计算/长事务/纯内存推演，只做轻量 DB 读。清仓后需求区间止于清仓前最后一个工作日，之后不再计入，避免对已清仓标的浪费补拉。（§4.6、设计 2026-12-30 §3）

**C27.** 成功 → 入队后续；失败/超时 → 记录 failed，仍入队后续（`quotes_pull_attempted=true`）；取消 → `finish(CANCELLED)`，不投递后续。入队后续本身失败（异参 409/配额）→ 本 job 抛错走 runner 失败重试（attempt<3 回 pending 退避）。链式入队时用 `exclude_job_id` 排除自身并发配额。（§4.6、设计 §3.5）

**C28.** `assets` 车道只消费 `build_assets` + `rebuild_period`，各自独立并发配额（默认每进程 2+2，互不占槽）；`general` 消费其余 kind（`exclude_kinds`），单进程 2 协程（含 `sync_asset_quotes`、`report_generate`、`rebuild_rounds`、`build_trade_context` 等）。`_reaper` 与自动报告调度只在 general 运行（reaper 用 SKIP LOCKED 安全但只需一个实例；调度器多进程会重复入队）。多进程由 compose 副本编排。（§4.6、设计 §7.1）

**C29.** 300s（`WORKER_JOB_TIMEOUT_SECONDS`）；超时退出事务自动回滚、独立事务标 `failed` + `JOB_TIMEOUT`、不重试；风险是 `rebuild_period`/`strategy_eval`/大用户全量 `build_assets` 等重任务可能被截断，需上线后观测（设计 §9 风险 1）。（§4.6、§10 #6）

**C30.** 为了不在网络补拉期间持有长事务（释放连接、避免长事务锁）；三段边界：① 短读事务 detecting → 提交；② 无事务 pulling（预算 240s）；③ 短事务 chaining（取消检查 + 入队后续 + finish，`exclude_job_id`）。（§4.6、设计 §3.6）

**C31.** 入口 job 终态 `result_ref` 指向下一段 job，前端收到终态后按 `result_ref` 续订（`useStaleAssetBuild` 跟随链）；`useJobCompletion` 提供公共 SSE + 低频轮询兜底（断线/终态）；SSE 断线用 `Last-Event-ID` 续传，最终以 `GET /jobs/{id}` 终态为准。（§4.6、§4.14）

---

## D. 核心业务口径

**D32.** 列映射和账单类型分两阶段确认（先认列、再认类型），避免一上来全量解析出错；`/imports/preview` 不落库（草稿存 `import_preview`，隔离明细存 `quarantine_rows`）；去重键 `dedupe_key + occurrence_idx`（bag 去重），同日同价同量多笔靠 `occurrence_idx` 区分，不会被吞并。（§4.7）

**D33.** 撤销：同步软删批次流水 + 失效标记（origin/增量撤销），行数回退；超卖修订（API-107~109）解决对账单缺口导致卖出数量大于持仓（无法 FIFO 配对）的问题：补录未配对部分成本并可选计入打新，服务端注入资金腿+买入腿，注入行带 `revision_of`、不混入真实成交，支持撤回并重算回合/资产。（§4.7）

**D34.** 稳定序配对、分批减仓、股息按除息日持股数归属、送转/配股调整、桥接恒等式（数量/成本守恒）；期望值来自手算表或独立 oracle（`tests/oracle/naive_fifo.py` 等），禁止用被测代码生成，防止「自证正确」。（§4.8、§4.10）

**D35.** 份额法 TWR 与 XIRR/MWR；`MWR−TWR` 反映现金流时点影响（差异）；`back_solved` 是期初资产反推；`NAV_UNRELIABLE` 表示净值不可靠区间（无资产值，不输出数字）。（§4.9）

**D36.** `total_assets_units = cash_units + market_value_units`；不建 `market_value >= 0` 是因为超卖持仓按 0 截断（不产生负市值），卖款计入现金与总资产。增量依赖：变更指纹 + 水位线（`asset_build_state`）+ 45 天安全窗；增量结果必须与全量逐行相等。（§4.9）

**D37.** 因为资产/持仓/暴露/金额类数据都由 `build_assets` 产出（保证唯一口径与一致写）；`POST /holdings/rebuild` 只刷新行业列（scope=sector）；`build_trade_context` 单独重建逐笔上下文（streak/MFE/MAE/前瞻等），在 `build_assets` 成功后入队。（§4.9）

**D38.** 不复权（ADR-0025 D1）：净值公式需要真实市价；前复权会让总资产绝对值/MWR/权重失真且可能为负；账单已把股息计入现金流，前复权又折入价格会重复计入；qfq 历史价格时变与永久缓存不相容。债券/伪代码/货基按含费成本估值（`needs_quote` 过滤）；可转债归并 canonical 上市代码。（§4.9）

**D39.** 不会自动重算。`flags_hash` 记录偏好指纹，偏好变化后旧行 `flags_hash` 不匹配 → `stale_months` 标过期；API-097 触发「立即重算」（worker `rebuild_trade_flags`）；API-111 查询是否需要重建及未覆盖月份/原因。概念过滤在读路径生效，不触发重算。（§4.8、§6）

**D40.** 持有期分桶（scalp/short/position/long）、买卖 5/10/20 日 B0~B3 前瞻收益（真实交易日历）、状态旗标（抄底/止损卖飞/止盈卖飞、收益回撤、日内/波段做T、日内调仓）、逐笔买卖理由与覆盖率；前瞻缺失显式输出 `null`，不用 0 或省略。（§4.8）

---

## E. 指标·归因·板块·基准

**E41.** 核心 10 + 探索 8，分绩效/择时/行为/选股四域；框架代算 `n / CI / inputs_hash / sample_status / status / conclusion`；`metric_result` 唯一键 `(user_id, metric_id, period, definition_version, params_hash)`。（§4.10）

**E42.** `blocked`：数据不可用，不返回 `value`（前端无法显示错误数字）；`insufficient`：样本不足（N<10），`conclusion=null`；`stale`：口径版本变化后旧行保留标 stale。`definition_version` bump 后写新版本行、旧行保留，趋势不跨段连线。（§4.10）

**E43.** `Σ因子（选股/板块/买点/卖点/费用）+ 残差 = 区间损益`；残差七桶：公司行动、未归因价格、无持仓股息、利息、打新收益、其他、估值差；降级只由「未归因标的损益」超容差触发，容差为期末总资产 0.2%；其余桶与 `VALUATION_GAP_ABOVE_TOLERANCE` 仅 info 披露。（§4.11）

**E44.** 需同时满足：`SECTOR_LOOKAHEAD_ENABLED=true` + 请求 `classification_lookahead=allow` + 经人工批准；仅用于五因子归因（M1），响应标 `classification_lookahead=true` 与 `missing[]=SECTOR_CLASSIFICATION_LOOKAHEAD`（info，不改 status）；描述性板块看板与 Brinson 不得使用。（§4.11、§4.12）

**E45.** 行业（THS 扁平一级）成员互斥、可加总，权重分母 `E_map`（已映射权益市值），`Σweight≈1`、`Σactive≈0`；概念多归属、不可加总，只输出 exposure/overlap。用总资产分母会把现金/非股票混入板块、主动权重失去意义。`coverage<90%` → `insufficient` 且 HHI=null，覆盖率独立披露。（§4.12）

**E46.** `Σexposure>1` 时必须带 `caveat`（`weight_mode="overlapping"`）；概念多归属若强行归一化会制造「Σ权重=1」的假象，误导配置决策。（§4.12）

**E47.** 一律 200 + `missing[]`（如 `SECTOR_DATA_MISSING`、`SECTOR_BENCHMARK_WEIGHTS_MISSING`），不可用数值显式 `null`；基准权重缺失时 `active_*` 全 null。等权近似会把「没有基准」伪装成「与基准持平」，输出 0 会被误读为真实数值。（§4.12、§6）

**E48.** 分类版本 + SCD2 成分时点区间（`effective_from/effective_to`），按 `as_of` 读取；缺失时 fail-closed（`not_covered`/blocked），禁止 assumed 近似（不能用今天的成分算过去的持仓）。lookahead 例外只针对归因并需批准，看板是描述性数据展示，不能用前瞻分类粉饰历史。（§4.12）

**E49.** cookie 缺失/失效 fail-closed：整批放弃、不写 `market.*`、旧快照保留，CLI 给修复提示；完整性闸门：按 `page_info` 页数逐页抓取，行数/去重不一致即整批失败不落库；WAF 熔断：连续 403/429 抛 `SectorWafBlockedError` 整批快速失败。限速默认 8 req/s，板级并发默认 6（`SECTOR_THS_RATE_LIMIT_PER_SECOND` / `SECTOR_LIVE_MAX_CONCURRENCY`）。（§4.12）

**E50.** 基期 = 100；`ok` 正常，`degraded` 基准缺失等显式降级（仍返回可画部分），`empty` 无数据；基准缺失显式降级、不静默回退 `hs300_tr`，避免误导对比。`market.instrument` 前缀：`idx:` / `etf:` / `stock:`（历史别名 `source=legacy`）。（§4.13）

---

## F. 助手·报告·策略·画像·分享·审计

**F51.** LangGraph `StateGraph`（固定拓扑）+ langchain-openai 兼容层；唯一工具路径 `ToolRegistry → Planner → ToolExecutor`，工具经 review 应用层查询（带 user_id/RLS），不直连 SQL；工具只能只读、写操作不属于聊天工具。（§4.15、star-assistant 指南 §5.5）

**F52.** 13 个启用中的只读工具、15 个内置；如 `portfolio_snapshot`、`period_summary`、`benchmark_summary`、`trades_query`、`rounds_query`、`load_report`、`docs_search`。`trades_query` 默认 `mode=summary`（`full` 才返回逐笔）；`rounds_query` 仅 7 个展示字段 + 顶层旗标聚合。归因 `attribution_summary` 与板块 `sector_exposure` 2026-12-15 下线。（§4.15）

**F53.** 数字必须来自后端工具证据，防止模型编造金额/指标（隐私与正确性）；`LLM_PROVIDER=none` 走模板化答案（仍含金额与来源）不阻断；`validator.py` 校验答案中的数字来自工具证据，未知数字触发重试/降级。（§4.15、§5.2）

**F54.** 停止 = 暂停（`paused`，可恢复），不是终结；`resume` 从 checkpoint 断点续跑；`clarify` 用 `Command(resume)` 恢复 `interrupt()` 挂起的澄清节点（最多 2 轮，超限结束提示重问）。新 turn 开启即把旧 `paused`/`awaiting_input` 轮次置为 `abort` 并清 `pending_prompt`，不可再恢复（running 旧轮次由在途闸门 429 拦截）。（§4.15）

**F55.** LangGraph `AsyncPostgresSaver`（`CHAT_CHECKPOINTER_ENABLED=true` 时懒启动建表），`thread_id=turn_id`，TTL 7 天。P0 问题：① `llm_logs`/`tool_logs` 把完整 messages、tool args/result 写入断点表，该表无 user_id、无 RLS，DB/DBA/备份可读全部用户提问与持仓金额，且每 super-step 全量快照导致写放大；② 缺单轮 payload 上限与体积指标。（§4.15、§10 #2）

**F56.** 报告链：`sync_asset_quotes → rebuild_period → report_generate`（三段，入口 202 `type=report_generate`）；自动调度在最后交易日 16:30 触发、宽限 3 天、超窗记 `missed`，靠部分唯一索引硬去重（`report_schedule_event`）。（§4.16、CHANGELOG 2026-12-30）

**F57.** 生成前 `data_quality` 覆盖闸门（无本期账单按「本期内没有任何操作」生成并在正文顶部加引用提示；部分覆盖降级）；`unknown_number` 是正文出现未知数字时触发重试 1 次的校验；API-042 HTML/PDF 下载已明确移除（报告为 Markdown）。（§4.16）

**F58.** 用 `If-Match` 乐观锁（`content_hash`，内容不变不建版本）；激活/归档需 ≥1 条已确认规则；单激活靠迁移 0042 的部分唯一索引 `uq_strategy_document_one_active (user_id) WHERE status='active'`，冲突返回 409 `STRATEGY_ACTIVE_CONFLICT`（并发由唯一索引兜底）。（§4.16、CHANGELOG 2026-12-29）

**F59.** 相同输入指纹复用已有 succeeded run 返回 200；`force` 才重算返回 202；四态：样本不足/不适用/违反/通过；画像只消费当前 `active` 策略的 succeeded run，避免归档/草稿策略的旧 run 导致 `rule_consistency` 漂移。（§4.16）

**F60.** 期间：半年度（YYYY-H1/H2）、年度、自定义；引擎 `persona_engine@1.2.0`（门槛 half 40/15/15/8、year 60/20/20/10、custom 5/3/3/2）；LLM 短评由 `use_llm` 开关（kill switch `PERSONA_COMMENT_ENABLED`），存在 `review.persona_snapshot` 的 `llm_comment_*` 列（1 快照 1 短评，不建独立表）；审计/会话只存 `use_llm`、`comment_status` 与元数据，不记录短评正文与用户提示词全文。（§4.16）

**F61.** 报告分享是分享时点快照（固定）；画像分享读该区间**最新**画像快照（重建自动更新）。撤销/过期返回 410 `SHARE_EXPIRED`；token 只存哈希（`token_hash`，明文仅创建时返回一次）；公开页不渲染 trace/工具/账号信息，设 `noindex`/`no-store`，并限制为仅两模块（画像：总体概览、数据源与证据）。（§4.16）

**F62.** 仅允许 `PUBLIC_WEB_BASE_URL` 同源分享页并规范化 URL（防 SSRF），超时 20s；用户窗口限流默认 10/60s（429 `RATE_LIMITED` + `Retry-After`）；并发信号量默认 1；排队超 10s 快速 429；客户端断开/取消返回 499 并释放信号量；截图隐藏 `[data-screenshot-hide]` 入口；2x 分辨率（桌面 1200 / 移动 440 宽）。（§4.16、CHANGELOG 2026-12-29）

---

## G. 前端与质量门禁

**G63.** 禁止把后端返回的定点字符串转 number 参与业务算术、禁止前端计算派生指标、禁止拼结论，只渲染 `value/conclusion/method/drilldown/status`；格式化白名单仅 `lib/format`。当前 ESLint 拦 `parseFloat/parseInt/Number/toFixed` + `zero-caliber.test.ts` 全 src 扫描；缺禁算术、禁结论拼接、禁裸 fetch、禁裸术语与 AST 断言（Period2-15 暂停项）。（§4.14、§10 #8）

**G64.** `EventSource` 不能携带 `Authorization: Bearer` 头，所以用 fetch + ReadableStream 解析 `event/data/id`；续传用 `Last-Event-ID`；终态兜底是 `GET /jobs/{id}` 低频轮询（`lib/useJobCompletion.ts`）。（§4.14）

**G65.** 一级页（单段路由）无返回按钮；二级/三级页左上角自动出现 `BackToParent`（sticky 在顶栏下）；面包屑由 `navigation.ts` 的 `pageMeta` 生成，页面禁止手写；中间层级必须用 router `Link`（渲染真实 href、SPA 不整页刷新），裸 `<a href>` 会整页刷新（2026-12-19 code review 返工点）。（§4.14、根 AGENTS）

**G66.** 公开路由：`/login`、`/register`、`/forgot-password`、`/s/:token`（报告分享）、`/s?token=...&type=persona`（画像分享）、`/404`；`/s` 公开页只读、不渲染 trace/账号信息、`noindex`，无效/撤销跳 `/404`，nginx 白名单包含 `/s` 与 `/404`。（§4.14、frontend/AGENTS）

**G67.** 自动化测试 TRUNCATE 只允许打到 Docker 开发库 `127.0.0.1:5433`，`.env` 指向 5432 时 `make test-*` 直接拒绝（exit 2）；正确跑法：`make db-up` 后 `STOCK_DB_PORT=5433 make test-p2`；本机 5432 清库只走人工 `make db-reset`。（§8.4）

**G68.** 目录：`unit / contract / api / integration / isolation / golden / oracle / perf / architecture`；golden/oracle 用独立期望值（手算表/朴素实现）防止「用被测代码生成期望值」的自证；不 mock 数据库因为 RLS 必须真连库验证（隔离是结构性保证，mock 会掩盖缺陷）。（§8.4、§4.10）

---

## H. 运维部署与排障

**H69.** 宿主 Caddy（80/443 TLS）→ 127.0.0.1:8002 → web nginx（SPA 静态 + `/api` 反代 + 限流 120r/s + 安全头 + SSE 不缓冲）→ api×N（无状态）；worker 同镜像 `worker` 入口；migrate 一次性；PostgreSQL 16 在云主机 5432（**编排外**）。`/metrics`、`/docs`、`/redoc` 在 nginx 显式 404，公网不可达（避免 SPA fallback 造成假可达）；指标需叠加 `docker-compose.metrics.yml` 且限 api 单副本，仅运维采集。（§8.6、DEPLOYMENT §0）

**H70.** 库版本落后于代码：`make migrate` 后再启动（`make dev` 启动前自动跑 `migrate-check`，失败立即中止）；`make api`/`worker`/`web` 是局部启动入口，不触发该检查（可 `SKIP_MIGRATE_CHECK=1 make dev` 跳过，但默认严格）。（§8.2、README）

**H71.** 多半是用 `stock_app` 直连但没设 `app.user_id`（RLS 默认拒绝，读到 0 行）；验证：`BEGIN; SELECT set_config('app.user_id','<uuid>',true); SELECT count(*) FROM ledger.trade; ROLLBACK;`，或跑 `make test-rls`；owner 连接不受 RLS，验证请用 app 角色。（DATABASE §5、§7）

**H72.** 看 `platform.job` 的 `status/lease_until/attempt/error_code`；SSE 进度看 `platform.job_event`（`seq` 即 event id）；worker 被 kill 后任务租约过期由 reaper 回收重跑（`reap_expired_leases`），前提是 handler 幂等。（§4.6、DATABASE §5）

**H73.** 生产库安装 pgvector 属 DBA 批准项（H-3），未获批不得部署 prod；`docs_search` 在缺 `SILICONFLOW_API_KEY` 或索引为空时降级为 `EMBEDDING_NOT_CONFIGURED` / `INDEX_EMPTY`，不阻断对话；迁移 0039 缺 `vector` 扩展会立即失败。（§10 #1、CHANGELOG 2026-12-22）

**H74.** 开放题，参考要点（任答 3 件且有理由）：① 按 §12 路线图跑通本地 + 记录环境问题；② 做文档真相校准 PR（修 `backend/AGENTS` 迁移号/端点数、ADR-0026、DATABASE 迁移清单、DEV-PLAN 056 状态）；③ 处理 P0：pgvector 审批、checkpoint 落盘最小化、把 `make e2e` 接入 CI（§8.5）；④ 按 `DEPLOYMENT.md §2` 做本地 compose 起栈 + smoke + 一次备份/恢复演练；⑤ 线上只读巡检（`/readyz`、`/version`、job 失败率、sector 同步状态、慢查询）；⑥ 核对 `gate-golden` 47/47 签署与 nightly 是否切回 approval。（§10、§11、§12）

---

## 评分与复盘

| 分数 | 建议 |
|---|---|
| ≥60 | 可独立接手日常开发；按错题回读交接文档对应章节 |
| 50~59 | 先按 §12 路线图重走 Day 2~Day 6，再开始改代码 |
| <50 | 完整走一遍 §12 路线图（两周），期间只做只读/文档类改动 |

**错题回读索引**：A→§1/§3；B→§4.1~§4.5；C→§4.6；D→§4.7~§4.9；E→§4.10~§4.13；F→§4.15~§4.16；G→§4.14/§8.4；H→§8.5/§8.6/§10。
