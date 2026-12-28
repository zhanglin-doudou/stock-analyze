# stock-analyze — 个人交易复盘平台

面向个人 A 股投资者的交易复盘系统：导入券商对账单，自动解析、对账并落库，生成资产持仓、FIFO 回合、净值收益、18 项行为指标、五因子归因与基准三线看板，支持认知策略评估与人物画像、LLM 可定制报告与匿名分享，并通过智能问答助手完成复盘分析。

**线上地址**：<https://www.xingst.site>

> **当前阶段（2026-12-24）**
>
> - **一期**：已完成（认证/多租户/RLS、导入、任务队列、流水维护、契约链路），30/30 端点有验收。
> - **二期核心**：已完成验收或已落地——FIFO 回合、`GET /nav`、资产表、18 指标引擎与 `/metrics`、**Dashboard 两板块（API-084）**、`POST /jobs/rebuild-period`（API-083）、**板块数据底座（API-087/088 + `/sectors`）**。
> - **Period2-08 五因子归因**：**08a~08g 已交付并验收（2026-11-02）**，2026-11-04 完成口径收口——[设计 v1.0](docs/architecture/2026-11-02-five-factor-attribution.md) / [交叉评审](docs/reviews/2026-11-02-DevDesign-Review-five-factor-attribution.md)；含 `GET /attribution`（API-036）与 [`/attribution` 页](http://127.0.0.1:5173/attribution)。月报已于 2026-12-13 以「LLM 可定制报告」重做（见下条）。
> - **Period2-18 FIFO 回合洞察增强**：**已交付并验收（2026-11-05）**——迁移 `0012_review_round_insights`、真实交易日历 B0~B3 前瞻收益、持有期分桶/旗标、`/rounds-insights` 页、回合详情洞察区块、逐笔理由编辑；含 `PUT/DELETE /trades/{trade_id}/reason`（API-090/091）、`GET /rounds/insights`（API-092）、`GET /rounds/{round_id}/insights`（API-093）、`POST /rounds/insights/refresh`（API-094）。设计见 [2026-11-04-fifo-round-insights.md](docs/architecture/2026-11-04-fifo-round-insights.md)。未覆盖：>5000 笔转后台 202 分支（构造方式见验收记录）。
> - **Period2-19 用户偏好配置**：**P0 + P1-1 + P1-2 + P1-3 已交付（2026-11-13）**——迁移 `0014_user_setting_preferences`、`GET /settings`（API-055）与 `PATCH /settings`（API-096）、`POST /settings/trade-flags/rebuild`（API-097）；账单旗标阈值/窗口参数化并带 `flags_hash` 过期识别与「立即重算」、看板/回合 stale 横幅；概念过滤 `off/hide/exclude` 接入 API-087（additive `concept.filters`/`filtered_*`/条件 ETag 与 `Cache-Control`）。设计见 [2026-11-11-user-preferences.md](docs/architecture/2026-11-11-user-preferences.md)。
> - **Period2-20 导入映射重构（2026-11-13）**：迁移 `0015_import_mapping_v2`，两阶段导入确认（列映射 API-098 → 账单类型 API-099 → 提交 API-011）、预览刷新 API-106、列映射模板 API-100/101、管理员列规则 API-102~105；追加平安证券预设 `sys:pingan`、券商模板锁定与预设类型复制。2026-12-08 起 legacy 单步链路已下线（迁移 `0028`），所有客户端统一走「映射 → 类型 → 就绪 → 提交」。
> - **2026-11-15~19 增量（未在原 DEV-PLAN 任务表内）**：超卖卖出人工修订 API-107~109（注入资金腿+买入腿、可撤回、重算回合/资产）；账单数据治理 API-110（重置本人账单数据）与 API-111（旗标重建状态/未覆盖原因）；前端 Tailwind + Radix 组件层**全局化**（取代导入页 H-1 限定域）；行情 `sync-market` 改增量同步并输出未到当日证券；货基口径收口至 2.4、送股/转增并入 `rights`。
> - **智能分析助手（2026-11-20 起，持续增强）**：迁移 `0020_chat_assistant` + `0021_chat_message_status_width`（单会话/消息/轮次/工具/LLM 调用 5 表 + RLS）；GLM-4.7-Flash / GLM-4-Flash provider（2026-11-22 扩展为多供应商）；`ChatQueryFacade` **15 个内置只读工具、13 个启用**（资产、流水、回合、回合详情、资产快照、期间资产摘要、净值、基准摘要、指标、质量、解释、上期报告、帮助文档检索；`attribution_summary` 与 `sector_exposure` 于 2026-12-15 下线，实现与契约保留）；10 轮/800K 压缩；语义理解/指代；LangGraph 单轮编排；API-077/078/112~116；回放 deterministic/llm/full；前端悬浮窗「星星助手」+ 数据菜单「问答历史」已接入 assistant-ui；回答通过 SSE 增量显示。设计见 [完整开发设计](docs/architecture/2026-11-20-intelligent-assistant-design.md)。
> - **模型供应商与 Planner（2026-11-22/25）**：`config/llm_providers.json` 支持智谱（`glm-4.7-flash`/`glm-4-flash`）与小米（`mimo-v2.6-flash`/`mimo-v2.6-pro`）动态切换（迁移 `0024_user_llm_prefs`，设置页切换无需重启）；LLM Planner（`chat.plan.v4`，`CHAT_PLANNER_MODE=auto/rules/llm`，迁移 `0025_llm_planner_plan`）与能力发现 API-120；前端能力介绍弹窗与空态建议同源。
> - **星星助手暂停/恢复与澄清等待（2026-12-06/07）**：停止改为可恢复暂停（API-122）、断点续跑（API-123）、澄清补充（API-124）；LangGraph checkpointer 默认开启（迁移 `0027_chat_pause_resume`），新 turn 会作废旧 pending turn，重开对话自动续接待澄清输入；另有 API-121 昵称更新与在途闸门 `CHAT_MAX_INFLIGHT`。
> - **邮箱验证码 + 忘记密码（2026-11-22）**：迁移 `0023_email_verification`，新增 API-117/118/119：注册邮箱验证码、认证验证策略、找回密码（全量 refresh/PAT 撤销）；阿里云 DM 默认凭据、精确 60s IP/邮箱冷却、10 分钟 TTL、10 次失败锁定；前端注册页验证码、登录页找回入口与 `/forgot-password`。设计见 [2026-11-22-email-verification](docs/architecture/2026-11-22-email-verification.md)。
> - **LLM 可定制报告（2026-12-13 交付，2026-12-15/16 收口）**：`review.report`/`report_template`/`report_schedule_event`（迁移 `0029_report`/`0030_report_auto_prefs`）；LLM 按用户可编辑 skill.md 模板 + 只读工具生成 Markdown，正文存报告专用会话（不进问答历史、清空对话仍可读）；worker `report_generate`（plan-execute→至多一轮 replan→compose→validate）+ 自动调度（最后交易日 16:30、宽限 3 天、超窗 missed、部分唯一索引硬去重）；API-039~041（生成/列表/详情）、**API-129 生成进度 SSE**、API-125~128（模板 + 自动状态），**原 HTML/PDF 下载 API-042 已移除**；前端 [`/reports`](http://127.0.0.1:5173/reports) 真实页（月/年报 Tab、期间选择、SSE 生成状态、Markdown 详情 + trace 时间线 + 模板编辑器）与设置「自动报告」开关。默认模板首屏固定四段（一句话结论 / 4 KPI / 2 好 2 改 / 3 个下月动作），字段路径/截断/缺失/口径集中进附录；收益桥接用 `period_summary.net_transfer` + `nav_summary.summary.pnl`（公式 `期末−期初−净转入−其他外部资金流`，并与区间 TWR 做方向校验）。生成前强制 `data_quality` 覆盖闸门（本期无账单失败、部分覆盖按账单止日降级），正文未知数字触发 `unknown_number` 重试 1 次。设计见 [2026-12-13-llm-skill-md-reports.md](docs/architecture/2026-12-13-llm-skill-md-reports.md)。
> - **报告分享（2026-12-18）**：迁移 `0032_report_share`，API-043/044/045/130——成功报告可生成匿名只读链接（快照固定分享时点、永久到撤销、一报告一活跃链接），匿名 `GET /shares/{token}` 只按 token 哈希命中、410 `SHARE_EXPIRED`、双桶限流、`noindex`/`no-store`；前端匿名页 `/s/<token>`。设计见 [2026-12-18-report-share.md](docs/architecture/2026-12-18-report-share.md)。
> - **人物画像分享（2026-12-28）**：迁移 `0041_persona_share`（能力表、无 RLS），API-168~171——按 `(period_start, period_end)` 开启/回显/撤销分享（一区间一活跃链接，重复开启返回原链接，无精确快照 409 `PERSONA_NOT_READY`），匿名 `GET /persona-shares/{token}` 读取该区间**最新**画像快照（重建自动更新）、无账号字段、410 `SHARE_EXPIRED`、双桶限流、`no-store`/`noindex`；前端 `/persona` 页头统一「生成链接」入口（与报告分享共用 `SharePopover`）、复用概览/证据组件的公开页 `/s?token=xxx&type=persona`（仅两模块），未开启/已撤销跳 `/404`。设计见 [2026-12-28-persona-share-design.md](docs/architecture/2026-12-28-persona-share-design.md)。
> - **分享页增强与保存图片（2026-12-28）**：公开报告/画像分享页底部展示应用地址与宣传语「记录每一笔交易，沉淀可复用的投资认知。」；登录侧分享 Popover 内提供「图片分享」按钮（下载图标），触发 **API-172 `POST /shares/screenshot`**（登录 + write scope）由后端 Playwright Chromium 以 2x 分辨率整页截图返回 `image/png`，前端按 `html title_时间戳.png` 下载；请求 `device` 区分设备（桌面 `desktop` 1200 宽 / 移动端 `mobile` 440 宽，2x 输出分别为 2400px / 880px）。接口仅允许 `PUBLIC_WEB_BASE_URL` 同源的分享页并规范化 URL（防 SSRF），超时 `SHARE_SCREENSHOT_TIMEOUT_SECONDS`（默认 20s）；截图时隐藏 `[data-screenshot-hide]` 入口。API 镜像已安装 Chromium，本地实跑需 `uv run playwright install chromium`。
- **本人审计日志（2026-12-17）**：迁移 `0031_audit_append_only`（只追加），API-065 + `/audit` 页——本人登录/Token/导入撤销/流水修改删除等事件，action/target_type/时间筛选 + 服务端游标分页；admin 聚合 API-066 仍为 API-only。设计见 [2026-12-17-audit-log-read-design.md](docs/architecture/2026-12-17-audit-log-read-design.md)。
> - **认知策略 P0（2026-12-18）**：迁移 `0033_holding_daily`/`0034_trade_context`，API-131/132/134/135/136/164——每日持仓与组合暴露（`exposure` 镜像资产日、blocked 显式降级）、逐笔入场/退出上下文（streak、MFE/MAE、前瞻、`feature_status/missing`）与后台重建（job `build_trade_context`）；`build_assets` 是持仓/金额唯一写入者。设计见 [P0 数据设计](docs/architecture/2026-12-18-cognitive-strategy-data-design.md)。
> - **认知策略 P1 + 人物画像（2026-12-18）**：迁移 `0035_strategy_docs`/`0036_strategy_eval`/`0037_persona`，API-137~162——策略文档版本化（`If-Match` 乐观锁、激活/归档）、LLM 抽取 12 类规则并逐条确认/拒绝、按期间评估（`inputs_hash` 复用/force、取消、证据）、声明/期间/版本三模式对比，人物画像与认知策略/评估解耦并支持历史；前端 `/strategies`（中心页、模板、画像 `/persona`、对比 `/strategies/compare`、详情/规则/版本/评估）。设计见 [P1 设计 v1.5](docs/architecture/2026-12-18-cognitive-strategy-p1-design.md)、[任务](docs/tasks/2026-12-18-cognitive-strategy-tasks.md)、[用户指南](docs/user-guide/cognitive-strategy.md)。
> - **基准目录与三线看板（2026-12-20）**：迁移 `0038_benchmark_instrument` 建 `market.instrument`（类型化 id `idx:/etf:/stock:` + 历史别名，无 RLS）与 `instrument_sync_state`，`user_setting` 增 `benchmark_source/benchmark_set_at`；`make sync-instruments` 与 CLI `sync-benchmark`（80% 实体闸门、连续 2 次缺席才墓碑、别名豁免）；API-163 基准搜索、API-056 `PUT /settings/benchmark`（CAS/幂等/覆盖校验，`null` 恢复默认）、API-085 扩为总资产/累积收益/基准三线基期 100 + 原始值表 + `status=ok/degraded/empty`，`/nav` 基准缺省跟随用户设置且**不静默回退** `hs300_tr`。设计见 [2026-12-20-benchmark-instrument-and-base100-chart-v1.3.md](docs/architecture/2026-12-20-benchmark-instrument-and-base100-chart-v1.3.md)。
> - **帮助中心文档检索（2026-12-22）**：迁移 `0039_kb_helpdocs` 建 `platform.kb_document/kb_chunk/kb_ingest_run`（公共数据、无 RLS）并 `CREATE EXTENSION vector`；内置只读工具 `builtin.docs_search`（单轮最多 2 次）把 `docs/user-guide` 切片、硅基流动 `bge-m3` 向量召回 + `bge-reranker-v2-m3` 重排后带出处作答；离线 `make index-docs`（checksum 增量、`--dry-run` 不联网不写库）；未配 `SILICONFLOW_API_KEY` 或索引为空时降级（`EMBEDDING_NOT_CONFIGURED`/`INDEX_EMPTY`）不阻断对话。设计见 [2026-12-22-help-center-doc-rag-design.md](docs/architecture/2026-12-22-help-center-doc-rag-design.md)，任务见 [tasks](docs/tasks/2026-12-22-help-center-doc-rag-tasks.md)。**生产库装 pgvector 属 DBA 批准项（H-3），未批准不得部署 prod**。
> - **二期剩余**：导出（2-10，API-059/060）、隐私 API-057 与行为规则 API-058、导出前端页（2-13 剩余）、`verify-p2` 与越权全量（2-14）、前端零口径完整规则（2-15，基础数值门禁已启用）。`/exports` 仍是占位入口，验收按缺失清单 SKIP，不伪造数据。
> - **三期 / 交付**：三期未开始；交付阶段进行中（Docker + nginx/Caddy 编排与部署准入清单已落地，8 项完成、9 项待运行验收，见 [部署准入清单](docs/DEPLOYMENT.md)）。
> - **进度口径**：原始 55 项任务口径见 [DEV-PLAN §0.6](docs/DEV-PLAN-v2.md#06-2026-12-13-进度快照)（2026-12-13 快照：32 完成 / 2 部分 / 21 未完成）；2026-12-17~22 的审计读取、报告分享、认知策略 P0/P1、人物画像、基准与三线看板、帮助文档 RAG 属快照后增量，未回填任务表与估时。端点：API-Catalog 登记 **166** 个，已实现 **147** 个，未实现 19 个（二期 4 + 三期 15）。
>
> 设计与验收记录见 [Dashboard 设计](docs/architecture/2026-10-28-dashboard.md)、[LLM 可定制报告设计](docs/architecture/2026-12-13-llm-skill-md-reports.md)、[认知策略 P1 设计](docs/architecture/2026-12-18-cognitive-strategy-p1-design.md)、[基准与三线看板设计](docs/architecture/2026-12-20-benchmark-instrument-and-base100-chart-v1.3.md)、[帮助文档检索设计](docs/architecture/2026-12-22-help-center-doc-rag-design.md)、[S10 验收记录](docs/reviews/2026-10-27-p207-S10-acceptance.md)、[回合洞察设计](docs/architecture/2026-11-04-fifo-round-insights.md)。

## 架构一览

![stock-analyze 运行时架构](.archify/architecture-stock-analyze-runtime-20261201-215905/visual-check/stock-analyze-runtime.visual-check.2048x1320.light.png)

主链路：浏览器 SPA → FastAPI（中间件 / 路由）→ 应用层（review · ledger 用例）→ PostgreSQL（RLS 多租户）；`core` 是零 I/O 纯计算内核，由应用层单向调用；长任务由 API 写 `platform.job`（202 + `Location`），worker 以 `SKIP LOCKED` 认领并靠租约 / 心跳续命（含报告生成 `report_generate` 与自动调度协程）。助手对话走 API `/chat`（SSE）→ LangGraph 编排 → 智谱 / 小米 LLM（出站 HTTPS），13 个启用中的只读工具（15 个内置，归因/板块已下线；含基准摘要与帮助文档检索）经 review 应用层查询、不直连 SQL；帮助文档检索走 `platform.kb`（pgvector）+ 硅基流动 embedding/rerank，索引由离线 CLI `make index-docs` 维护。行情 / 板块 / 基准目录只在 `MARKET_MODE=live`（目录同步）时经 CLI 同步进 `market.*` 缓存，API 读路径不联网。

> 图由 [Archify](https://github.com/tt-a1i/archify) 依据代码生成，绑定提交 `7d4f567`（17 处源码证据）。[交互版](.archify/architecture-stock-analyze-runtime-20261201-215905/stock-analyze-runtime.html)（明暗主题 / 查找 / 路径 / 导出）

## 功能特性

- **多租户与安全**：注册 / 登录 / 刷新令牌轮换 / 登出 / PAT；仓储层强制 `user_id` + PostgreSQL RLS 双层隔离；跨账号 404，admin 禁读业务明细。
- **对账单导入**：华泰/平安解析、列映射与账单类型两阶段确认（legacy 已下线）、预览不落库 → 提交异步任务 → 批次撤销、隔离区、bag 去重、断链补差；支持列映射模板、管理员列规则、券商模板锁定与预设类型复制。
- **流水维护**：游标分页 / ETag / If-Match 并发控制 / 修正 / 软删恢复 / 历史。
- **FIFO 回合**：稳定配对、分批减仓、股息归属、送转/配股、桥接恒等式；回合列表与配对明细。
- **超卖人工修订**：对账单缺口造成的超卖卖出，可补录未配对部分成本并选择是否计入打新（API-107~109）；服务端注入资金腿+买入腿、重算回合与资产，支持撤回，注入行带 `revision_of` 标记、不混入真实成交。
- **回合洞察**：`/rounds-insights` + 详情洞察区块——持有期分桶（scalp/short/position/long）、买卖 5/10/20 日 B0~B3 前瞻收益（真实交易日历、缺失显式 null）、回合状态旗标（抄底/止损卖飞/止盈卖飞计数、收益回撤、日内做T/波段做T、日内调仓）、逐笔买/卖理由与覆盖率；全部数字由后端格式化，前端只展示。
- **净值与收益**：份额法 TWR、XIRR/MWR、日资产/现金流、`GET /nav`。
- **资产快照**：`review.asset_daily` 逐日现金/市值/成本/浮盈；`GET /assets`、`POST /assets/build`。
- **三域指标**：18 个指标（核心 10 + 探索 8）、DAG/`definition_version`/CI/门禁状态机、`/metrics` 与三段式解释/下钻；月度一键构建（API-083）rounds→assets→nav→metrics。
- **五因子归因**：`GET /attribution`（API-036）+ `/attribution` 页——选股/板块/买点/卖点/费用五因子，`Σ因子 + 残差 = 区间损益`；残差七桶（公司行动/未归因价格/无持仓股息/利息/打新收益/其他/估值差）。`new_stock` 按本期窗口判定，打新损益进账户级 `ipo_pnl`；降级只由「未归因标的损益」超容差（期末总资产 0.2%）触发，其余桶与 `VALUATION_GAP_ABOVE_TOLERANCE`（info）只披露；期初缺板块指数 bar 可回退节后首根并标 `SECTOR_BAR_FALLBACK`（info）；lookahead 仅在 `SECTOR_LOOKAHEAD_ENABLED=true` + 请求 `classification_lookahead=allow` 时启用（info 披露）。
- **Dashboard 看板**：`/dashboard` 两个板块——资产概览（持仓/现金/仓位/总收益/峰值成本/费用 + 板块配置子块）与历史概览（平仓统计/盈亏占比/最大收益/最大回撤）；旧五卡以子块合并；另有总资产 · 累积收益 · 基准三线图（API-085）；未完成功能有占位入口。
- **基准与三线看板**：`market.instrument` 类型化目录（指数/ETF/个股 + 历史别名）+ `make sync-instruments` / CLI `sync-benchmark`（80% 实体闸门、连续 2 次缺席才墓碑）；`GET /benchmarks/search`（API-163）搜索与覆盖校验、`PUT /settings/benchmark`（API-056，CAS/幂等/`null` 恢复默认）；`GET /assets/chart`（API-085）返回总资产 / 累积收益 / 基准三线（基期=100）+ 原始值表 + `status=ok/degraded/empty`，blocked 行可见但不入轴，基准缺失显式降级、**不静默回退** `hs300_tr`。
- **持仓与逐笔上下文**：`GET /holdings/daily`（API-131）、`GET /portfolio/exposure`（API-132）每日持仓与组合暴露（`exposure` 镜像资产日、blocked 金额显式 null、`HOLDINGS_STALE`/未构建 `state=missing`），`POST /holdings/rebuild`（API-134，仅刷新行业列）；`GET /trades/{id}/context`（API-135）、`GET /trade-contexts`（API-136）、`POST /trade-contexts/rebuild`（API-164）提供 streak、MFE/MAE、前瞻收益与 `feature_status/missing`；`build_assets` 是持仓/金额唯一写入者。
- **认知策略**：`/strategies` 中心页 + 模板（API-151）——策略文档版本化（API-138~141，`If-Match` 乐观锁、内容不变不建版本）、激活/归档（API-142/143）需 ≥1 条已确认规则；LLM 按策略正文抽取 12 类规则（API-146），规则逐条编辑/确认/拒绝（API-147~150、手工 API-162），保留 `source_span/source_quote/confidence`；按期间评估（API-152~157，`inputs_hash` 复用 200 / `force` 202、`cancelled`、证据清单），三模式对比（API-161）；样本不足/不适用/违反/通过四态与覆盖度全部由后端判定。
- **人物画像**：`GET /persona`（API-158）、`GET /persona/history`（API-159）、`POST /persona/rebuild`（API-160）+ `/persona`——基于期间暴露/回合/规则结果给出行为标签与维度说明，与认知策略/评估解耦；空态按数据源诊断缺失并给出重建入口。按区间分享 API-168~171：`POST /persona/shares` / `GET /persona/share` / `DELETE /persona/shares/{share_id}` 管理链接，匿名 `GET /persona-shares/{token}` 读取最新画像；公开页 `/s?token=xxx&type=persona` 仅展示「总体概览」「数据源与证据」，无效/撤销跳 `/404`。
- **LLM 报告与分享**：`/reports`（API-039~041）LLM 按可编辑模板生成月报/年报，SSE 进度（API-129）、模板 GET/PUT/revert（API-125~127）、自动报告状态（API-128）；`POST /reports/{id}/shares`（API-043）生成匿名只读链接、`GET /shares/{token}`（API-044）渲染分享时点快照、`DELETE`（API-045）撤销即 410，`GET /reports/{id}/share`（API-130）刷新回显完整 URL，前端 `/s/<token>`。
- **板块数据**：同花顺 THS 行业（扁平一级，互斥，Σ权重=1，分母 `E_map`）+ 概念板块（THS，多归属，不可加总）；`GET /sectors/overview`（集中度 HHI/TopK/主动权重/概念暴露 + `caveat`）、`GET /sectors`（公共目录树）；Dashboard 子块 + `/sectors` 详情页（行业一级、概念警示）；公共缓存落 `market.sector*`，replay 夹具 `fixtures/market/sectors.json`。
- **用户偏好**：`/settings` 配置账单贴近阈值/追涨止损阈值/短线窗口、市场时段偏好与概念过滤；保存偏好**不会自动重算**历史账单旗标——新偏好写入独立 `flags_hash`，旧行由 `stale_months` 标为过期，需在设置页点「立即重算」（API-097）重建；API-111 提供「是否需要重建 + 未覆盖月份/原因」的状态查询；概念过滤在读路径生效（`off` 严格零变化，`hide/exclude` 只裁剪行/TopN 并显式披露 `filters`/`filtered_*`）；前端只渲染后端结论。
- **数据治理**：设置页支持重置本人账单数据（API-110，不可撤销、需二次确认），清空 `ledger`/`review` 业务数据（含导入批次/模板/列规则、回合/资产/指标/旗标等）以便从头重导；保留账号、用户偏好与审计。
- **本人审计日志**：`/audit` 页（API-065）只读展示本人登录、Token、导入/撤销、流水修改/删除等审计事件；支持 action/target_type/from/to 筛选与服务端游标分页，时间统一 UTC；本期不含 admin 聚合视图（API-066 仍为 API-only）、导出与图表。设计见 [审计读取设计](docs/architecture/2026-12-17-audit-log-read-design.md)，任务见 [实施任务](docs/tasks/2026-12-17-audit-log-read-tasks.md)。
- **智能分析助手**：单会话问答；智谱 / 小米多模型动态切换（GLM-4.7-Flash、GLM-4-Flash、mimo-v2.6-flash/pro）；LLM Planner（`chat.plan.v4`，报告类问题优先 `load_report`）+ 能力发现；**13 个启用中的只读工具（15 个内置）**，含资产快照 `portfolio_snapshot`、期间资产摘要 `period_summary`、基准摘要 `benchmark_summary` 与帮助文档检索 `docs_search`（RAG over pgvector，单轮最多 2 次）；`trades_query` 默认 `summary`、`rounds_query` 仅 7 个展示字段 + 顶层旗标聚合；归因/板块 2026-12-15 下线；10 轮窗口 + 800K 压缩；停止=可恢复暂停、断点续跑与澄清等待；工具/LLM 调用入库并可回放；前端悬浮窗「星星助手」、问答历史与能力介绍已接入 assistant-ui。帮助文档检索设计见 [RAG 设计](docs/architecture/2026-12-22-help-center-doc-rag-design.md)（需 `SILICONFLOW_API_KEY` + `make index-docs`，缺配时降级不阻断）。
- **质量与契约**：OpenAPI 快照 → `api-check` → 前端 SDK；标度整数零 float；RLS/越权/端点/租户/金标门禁；pytest/vitest。

## 技术栈

| 层 | 技术 |
|---|---|
| 后端 | Python ≥ 3.12 · uv workspace · FastAPI · SQLAlchemy 2.0 async · asyncpg · Alembic |
| 数据库 | PostgreSQL 16（多 schema + RLS）· pgvector（帮助文档检索，dev/prod 镜像 `pgvector/pgvector:pg16`） |
| 任务 | PG 队列 + 独立 worker（SKIP LOCKED / 租约 / 心跳 / 单飞；含报告自动调度协程） |
| AI / 检索 | LangGraph 编排 + 多供应商 LLM（智谱 GLM / 小米 MiMo）· 硅基流动 `bge-m3` embedding / `bge-reranker-v2-m3` rerank |
| 前端 | Vite · React 18 · TypeScript（strict）· React Router · TanStack Query · Tailwind 3.4（`tw-` 前缀 / `preflight:false`）· Radix 包装层 · Nivo 0.99（图表）· assistant-ui（星星助手）· Vitest/RTL |
| 明确未引入 | ECharts、Playwright（无直接依赖，不要假设已安装）；MSW 仅作为 assistant-ui 的可选 peer 出现在 lock，不用于本项目测试 |
| 质量 | ruff · mypy strict · import-linter · pytest · vitest · tsc |

## 目录结构

```
stock-analyze/
├── backend/
│   ├── packages/
│   │   ├── contracts/       # DTO/枚举/错误码/常量/Clock
│   │   ├── core/            # 纯计算：标度整数、FIFO、指标/回撤等
│   │   ├── platform/        # DB/配置/任务队列/幂等/限速/tenant
│   │   ├── ledger/          # 流水域：模型/解析/导入/仓储
│   │   ├── review/          # 回合/净值/资产/指标应用层
│   │   └── delivery/        # 交付域：星星助手 / chat 编排 / 语义契约
│   ├── services/
│   │   ├── api/             # FastAPI 应用 + `stock_api.cli`
│   │   └── worker/          # 任务消费者 `stock_worker`
│   ├── migrations/          # Alembic（schema + RLS）
│   └── tests/               # unit/api/integration/isolation/golden/oracle/contract...
├── frontend/
│   ├── apps/web/            # Vite + React（pages: Dashboard/Metrics/Nav/Assets/Rounds...）
│   └── packages/api-client/ # 手写传输层 + 生成 TS 类型
├── contracts/openapi.json   # 契约快照（make api-snapshot）
├── fixtures/market/         # 行情/板块/账单夹具（seed-demo 生成，确定性）
├── infra/                   # compose / PG init / env 模板
└── docs/                    # 架构 / PRD / 计划 / 验收 / 设计
```

## 快速开始

### 环境要求

- Python ≥ 3.12 与 [uv](https://docs.astral.sh/uv/)
- Node.js ≥ 20 与 [pnpm](https://pnpm.io/)
- PostgreSQL 16+（Docker 或本机安装，见 [docs/DATABASE.md](docs/DATABASE.md)）

### 启动

```bash
# 1) 环境变量（首次）
make env

# 2) 启动数据库并迁移（二选一）
make db-up && make migrate                 # Docker，端口 5433
# make db-bootstrap && make migrate        # 本机 PG，端口 5432（见 DATABASE.md 覆盖 DSN）

# 3) 安装依赖
uv sync
cd frontend && pnpm install && cd ..

# 4) 造演示数据（固定体验账号 + 行情回放 + 账单）
make seed-demo

# 4b) live 模式先同步行情到本地缓存（replay 模式可跳过）
make sync-market

# 4c) live 模式再同步板块公共数据（SECTOR_MODE=replay 默认可跳过）
make sync-sectors

# 4d) live 模式同步基准目录与基准行情（看板三线需要；replay 可跳过）
make sync-instruments
uv run python -m stock_api.cli sync-benchmark

# 4e) 帮助文档检索索引（可选；需 SILICONFLOW_API_KEY，缺配时助手自动降级）
make index-docs

# 5) 起服务（api + worker + web；不会自动起 DB）
make dev
```

启动后：

| 入口 | 地址 |
|---|---|
| **线上地址** | https://www.xingst.site |
| **Dashboard** | http://127.0.0.1:5173/dashboard |
| **归因** | http://127.0.0.1:5173/attribution |
| **报告** | http://127.0.0.1:5173/reports |
| **认知策略** | http://127.0.0.1:5173/strategies |
| **人物画像** | http://127.0.0.1:5173/persona |
| **审计** | http://127.0.0.1:5173/audit |
| Web | http://127.0.0.1:5173 |
| API | http://127.0.0.1:8000/api/v1 |
| OpenAPI | http://127.0.0.1:8000/api/v1/openapi.json |
| 健康检查 | `/healthz` · `/readyz` · `/version` · `/metrics` |

#### 启动前的数据库版本检查

`make dev` 会在起进程前自动校验 `.env` 中 `STOCK_DB_*` 指向的数据库（不是硬编码 5433）的 Alembic 版本是否等于代码 head（复用 `make migrate-check`）。检查失败会**立即中止**，避免 API 启动后才因 `SCHEMA_VERSION 不匹配` 崩溃：

- **版本落后**：提示「库 0011 / 代码 0012」→ 执行 `make migrate` 后重试 `make dev`。
- **连不上库**：提示目标 `host:port/name` 与底层错误 → 确认 PostgreSQL 已启动（`make db-up`）或修正 `.env` 的端口/账号；不会打印裸 traceback。
- **跳过检查**：只开发前端/API 时用 `SKIP_MIGRATE_CHECK=1 make dev`；默认严格检查，不默认放行。

`make api` / `make worker` / `make web` 是局部启动入口，不触发该检查。

启动链路未变化：`/attribution` 页随 web 一起启动；归因读的是已构建的资产/净值序列，首次使用仍需按下方「首次看板数据」构建（API-083）。live 板块同步不随 `make dev` 自动执行，首次需注入 THS 登录态后手动跑 `make sync-sector-*`。

### 固定本地测试 / 体验账号

> **仅限本地开发环境**；生产环境不执行 `seed-tenants` / `seed-demo`。

| 账号 | 密码 | 角色/用途 |
|---|---|---|
| **1234@dev.com** | **1234** | **固定测试/体验账号**（全新 seed 有业务数据；Dashboard/指标验收主账号） |
| a@demo.example.com | 1234 | 隔离对照 A（有业务数据） |
| b@demo.example.com | 1234 | 隔离对照 B（有业务数据） |
| admin@demo.example.com | 1234 | 运维管理员（不可读写业务明细） |

- `make seed-tenants` / `make seed-demo` 使用固定口令 `1234`；`backend/tests/conftest.py` 的 `DEV_EMAIL/DEV_PASSWORD` 与体验账号一致。
- 账号/口令仅用于本地测试，**禁止用于生产或对外环境**。
- 全新数据库（或 `make db-reset` 后）四个账号口令均为 `1234`；旧数据库里此前创建的账号 seed 会重置口令；已有有效流水会跳过导入，无流水账号会重新导入。需要完全重建数据时请 `make db-reset` 后重新 seed。

### Live 行情（收盘后同步，盘中不拉取）

`MARKET_MODE=live` 时，API/worker 的读路径**只读本地** `market.daily_bar`，不会在请求中访问第三方行情；
盘中也不会拉取当天行情。行情更新由显式命令完成（东八区 16:30 前自动截到昨天，留出收盘数据发布窗口）：

```bash
make sync-market          # 只补本地缺失区间；已有数据不重复请求
```

指标/看板页面会显示「行情来自本地缓存（仅收盘后同步，盘中不拉取实时行情）」。`MARKET_MODE=replay` 使用夹具，无需同步。

### Live 板块数据（`SECTOR_MODE=live`，显式同步）

`SECTOR_MODE=replay`（默认）读 `fixtures/market/sectors.json`，无需联网；`live` 时 API **读路径只读** `market.sector*` 缓存，不请求中访问第三方：

```bash
make sync-sectors                       # 行业 + 概念 + 基准成分权重（全部）
make sync-sector-industry               # 只同步行业板块（同花顺）
make sync-sector-concept                # 只同步概念板块（同花顺；板块多、耗时远长于行业）
make sync-sector-bars ARGS='--start 2026-04-01'  # 只回填行业指数日线（不重抓目录/成分）
make sync-sectors ARGS='--dry-run'      # 只做配置/DB 检查，不联网不写库
```

- **同花顺登录态**：THS 板块详情页需要登录态，通过环境变量注入（下面的 cookie 是**占位符**，勿提交真实值）：

  ```bash
  export SECTOR_MODE=live
  export SECTOR_THS_COOKIE='<从浏览器复制的完整 cookie 串>'   # 占位符
  export SECTOR_THS_UA='Mozilla/5.0 ...'                      # 可选，覆盖 User-Agent
  make sync-sector-industry
  ```
  cookie 缺失或失效时 **fail-closed**：整批同步放弃、不写 `market.*`（旧快照与 `sector_sync_state` 保留），CLI 给出明确修复提示。
- **命令前提**：`sync-sector-*` 仅在 `SECTOR_MODE=live` 下执行；`sync-sector-bars` 需先有行业目录缓存（先跑 `make sync-sector-industry`），缺省从 `bar_as_of` 次日续传；这些是运维命令，直接写 `market.*` 公共缓存（无 RLS）。
- **完整性闸门与重试**：成分按 `page_info` 页数逐页抓取，行数/去重不一致即整批失败（不落库）；传输层失败按 `SECTOR_SYNC_RETRY_ATTEMPTS` 退避重试，403/429 连续触发 WAF 熔断整批快速失败；板级并发 `SECTOR_LIVE_MAX_CONCURRENCY`（默认 6）、全局限速 `SECTOR_THS_RATE_LIMIT_PER_SECOND`（默认 8 req/s）。
- 行业与概念可**分开同步**（`sync-sector-industry` / `sync-sector-concept`），互不依赖：各自只抓自己的目录与成分，一个失败不影响另一个。
- 板块指数日线可**单独回填**（`sync-sector-bars`）：只 upsert `market.sector_bar` + `sector_pull_range` 并推进 `bar_as_of`，不重抓目录/成分；缺省从 `bar_as_of` 次日续传。

- 数据源与兜底链：
  - **行业目录/成分**：同花顺 THS 扁平一级行业（互斥，Σ权重=1）。目录走 akshare `stock_board_industry_name_ths`，成分股因 akshare 无 THS 成分接口，改为抓取同花顺板块详情页分页表格（`q.10jqka.com.cn/thshy/detail/...`）。
  - **概念板块**：同花顺 THS（`stock_board_concept_name_ths` 目录 + 详情页成分股抓取），不再走东财/新浪。
  - **基准成分权重**：中证指数 `csindex`，默认 `hs300`。
- 按板块独立超时+重试拉取成分；单板失败跳过并 `warning`，不拖垮整批同步。
- 行业/概念按分类版本 + 时点区间（SCD2）落库；同步失败保留旧快照，`sector_data_state=stale` + `data_as_of` 自愈。
- 未同步或覆盖不足时 API 返回 200 + `missing[]`（如 `SECTOR_DATA_MISSING` / `SECTOR_BENCHMARK_WEIGHTS_MISSING`），主动权重为 `null`，**不做等权近似**。

### 首次看板数据

`seed-demo` 导入账单后只会自动建立回合；资产/净值/指标需要构建：

```bash
# 方式 1：前端 /metrics 页面点「按月构建复盘数据」（API-083）
# 方式 2：直接调 API-083（write PAT，替换 period/token）
curl -X POST http://127.0.0.1:8000/api/v1/jobs/rebuild-period \
  -H "Authorization: Bearer $PAT" -H "Content-Type: application/json" \
  -H "Idempotency-Key: $(uuidgen)" -d '{"period":"2026-06"}'
# 轮询 GET /api/v1/jobs/{job_id}，succeeded 后打开 /dashboard
```

> 默认全新 seed 的演示流水为 2026-04~06（`DEMO_CLOCK=2026-10-01`，行情截至 2026-09-30）；**实际构建月以 `GET /api/v1/dashboard` 返回的 `legacy_period` 为准**。若资产未构建，Dashboard 会显示 `missing` +「去构建」入口。
>
> API-083 同时写入资产/持仓/暴露（`build_assets` 是唯一写入者）。看板三线中的基准线跟随用户设置（`PUT /settings/benchmark`，缺省默认基准）；live 模式需先 `make sync-instruments` + `uv run python -m stock_api.cli sync-benchmark`，缺行情时该线显式降级、不回退 `hs300_tr`。逐笔上下文用 `POST /trade-contexts/rebuild`（API-164）或人物画像页的空态入口重建。

## 常用命令

```bash
make help              # 全部目标

# 环境/运行
make env / db-up / db-bootstrap / migrate
make dev               # api(热重载) + worker + web（启动前校验库版本）
make api / worker / web

# 数据
make seed-tenants      # 固定体验账号 + A/B/admin + 账单
make seed-demo         # 演示数据 + 行情/板块回放（推荐首次使用）
make sync-market       # live：收盘后补行情缓存
make sync-sectors      # live：同步板块公共数据（ARGS='--dry-run' 只检查）
make sync-sector-industry  # live：只同步行业板块（THS）
make sync-sector-concept   # live：只同步概念板块（THS）
make sync-sector-bars  # live：只回填行业指数日线（ARGS='--start 2026-04-01'）
make sync-instruments  # live：同步基准目录 market.instrument（指数/ETF/个股）
# 基准行情：uv run python -m stock_api.cli sync-benchmark（当前无 make 目标）
make index-docs        # 帮助文档切片索引（ARGS='--dry-run' 只检查；正式跑需 SILICONFLOW_API_KEY）

# 质量
make lint              # ruff + eslint + 前端 tsc
make typecheck         # mypy + import-linter + tsc
make test              # 快速单测
make test-p2           # 二期主套餐（core/review/integration/API/隔离/契约）
make test-chat         # 智能分析助手单测 + API 验收
make test-metrics      # 指标 golden/oracle/契约 + 金标结构门禁
make test-isolation    # 越权矩阵
make test-perf         # core microbench
make gate-endpoint     # 端点覆盖
make gate-tenant       # 租户越权覆盖
make gate-rls          # RLS 覆盖
make gate-golden-structure  # 金标结构门禁（PR 用）
make gate-golden       # 金标人工审批门禁（当前仍需人工收尾）

# 契约
make api-snapshot / api-check / sdk / api-coverage
```

> `make verify-p2` 尚未提供（Period2-14 暂停）；请使用 `test-p2` + `test-metrics` + 各 gate，并在验收记录中标注 SKIP。`make rebuild`/`make demo-broken` 同样未提供，构建用 API-083 或 `/metrics` 页面。

## 调试指引

### 后端

- 日志级别：`.env` 中 `STOCK_LOG_LEVEL=DEBUG`；compose 已开慢查询。
- 单测/标记：

```bash
uv run pytest backend/tests/api/test_dashboard.py -q
uv run pytest backend/tests/unit/review -q
uv run pytest -m isolation -q
```

- **错误排查**：RFC 7807 错误体带 `code/user_message/what_to_do/request_id`；`GET /api/v1/errors` 列出错误码。
- **任务/队列**：`SELECT id, kind, status, attempt, progress FROM platform.job ...`；任务详情 `GET /api/v1/jobs/{id}`。
- **CLI**：`uv run python -m stock_api.cli <cmd> --help`；`seed-*` 使用 FrozenClock（2026-10-01），数据可复放。

### 前端

```bash
cd frontend
pnpm --filter web dev        # Vite（/api 代理到 8000）
pnpm -r typecheck
pnpm -r test                 # vitest
```

- API client：`packages/api-client/src/http.ts`（手写传输层）+ `packages/api-client/src/api/generated/schema.d.ts`（契约生成，勿手改）；改接口后 `make api-snapshot && make sdk`。
- 页面：登录/注册/找回密码、**Dashboard**（含三线图）、交易流水、回合/详情、**回合洞察**、净值、资产、指标/详情/目录、**板块（`/sectors`）**、**归因（`/attribution`）**、**报告（`/reports`）**、匿名分享页（`/s/<token>`）、**认知策略（`/strategies` 中心/模板/画像/对比/详情/规则/版本/评估）**、**审计（`/audit`）**、**问答历史**、导入/导入记录、设置；`/exports` 为未完成功能占位页（可见、不返回假数据）。

## 测试说明

| 套件 | 命令 | 依赖 |
|---|---|---|
| 快速单测 | `make test` | PostgreSQL（Docker 5433） |
| core 覆盖门禁 | `make test-core`（100%） | PostgreSQL（Docker 5433） |
| API 验收 | `make test-api` | PostgreSQL（Docker 5433） |
| 二期主套餐 | `make test-p2` | PostgreSQL（Docker 5433） |
| review/rebuild/资产增量 | `make test-review` | PostgreSQL（Docker 5433） |
| 指标 golden/oracle/契约 | `make test-metrics` | 部分真库（Docker 5433） |
| 板块 golden/oracle | `make test-p2`（`unit/core/test_sector_*`、`unit/review/test_sector_*`） | PostgreSQL（Docker 5433） |
| RLS/越权 | `make test-rls` / `make test-isolation` | PostgreSQL（Docker 5433） |
| 前端 | `cd frontend && pnpm -r test` | Node |

硬约束：不 mock 数据库（RLS 必须真连库）；测试读根 `.env`；跨租户/401/403/404 由隔离矩阵强制。

**清库守卫（防误清本机 5432 开发库）**：自动化测试的 TRUNCATE 只许打到 Docker 开发库
（`127.0.0.1:5433`）；`.env` 指向本机 5432 时 `make test-*` 直接拒绝。本机开发跑测试：

```bash
make db-up                          # 起 Docker 开发库（5433，首启自动建角色/库）+ make migrate
STOCK_DB_PORT=5433 make test-p2     # 显式指向 Docker 库（不改 .env 的 5432 开发配置）
```

本机 5432 的清库只走人工入口 `make db-reset`（双模式：5433 销毁卷重建；5432 TRUNCATE
全部数据表+迁移，见 [DATABASE.md §6](docs/DATABASE.md)）。

## 已知未完成（二期暂停项）

- Period2-10 导出（API-059/060）、Period2-11 剩余的隐私 API-057 与行为规则 API-058、Period2-13 导出页、Period2-14 `verify-p2` 与越权全量、Period2-15 前端零口径完整规则——共 5 项，约 5 人日。其中 2-15 已有 `parseFloat/parseInt/Number/toFixed` 基础规则与全 src 扫描，尚缺禁算术/禁结论拼接/禁裸 fetch/禁裸术语与 AST 断言。
- **生产 pgvector（H-3）**：帮助文档检索依赖 `vector` 扩展，dev 镜像已内置；生产库安装属 DBA 批准项，未获批不得部署 prod。
- G8 金标结构门禁（`make gate-golden-structure`）已绿；审批门禁（`make gate-golden`）仍需人工收尾（COVERAGE 夹具缺失与 `perf.fee_breakeven.blocked` 状态不符）。
- 三期（12 项、约 23 人日）未开始；其中 Period3-07 后端已落地，前端 P3 与完整验收待做。交付阶段进行中：Docker + nginx/Caddy 编排与部署准入清单已落地（8 项完成、9 项待运行验收），进度见 [部署准入清单](docs/DEPLOYMENT.md)。
- 具体缺失/占位/验收 SKIP 见 [Dashboard 设计 §7](docs/architecture/2026-10-28-dashboard.md) 与 [DEV-PLAN 进度快照](docs/DEV-PLAN-v2.md#06-2026-12-13-进度快照)。

## 开发约定

- 入口：[AGENTS.md](AGENTS.md)（跨子系统强制约定；仓库无 `AGENT.md`）。
- 架构：[Architecture-v2](docs/Architecture-v2.md) · 计划：[DEV-PLAN-v2](docs/DEV-PLAN-v2.md) · 契约：[API-Catalog](docs/architecture/v2/API-Catalog.md)
- 数据库：[docs/DATABASE.md](docs/DATABASE.md) · 部署：[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) · 测试：[Testing](docs/architecture/v2/Testing.md) · 可靠性/扩展：[Reliability](docs/architecture/v2/Reliability.md) / [Extensibility](docs/architecture/v2/Extensibility.md)
- 关键约定：禁 float、Clock 注入、仓储显式 `user_id`、契约先行、`ApiError(ErrorCode.*)`、跨账号 404、长任务 202 + JobQueue。

## 文档索引

- 架构图：[运行时架构（交互版）](.archify/architecture-stock-analyze-runtime-20261201-215905/stock-analyze-runtime.html) · [图规格 JSON](.archify/architecture-stock-analyze-runtime-20261201-215905/candidate.json) · [生成回执](.archify/architecture-stock-analyze-runtime-20261201-215905/stock-analyze-runtime.finalize-summary.json)
- [智能分析助手完整开发设计（2026-11-20，已落地）](docs/architecture/2026-11-20-intelligent-assistant-design.md) · [调研稿（已被取代）](docs/architecture/2026-11-19-intelligent-assistant-research.md)
- [模型供应商切换（2026-11-22）](docs/architecture/2026-11-22-llm-provider-switching.md) · [LLM Planner（2026-11-25）](docs/architecture/2026-11-25-llm-planner-design.md) · [对话停止与在途闸门（2026-12-06）](docs/architecture/2026-12-06-chat-stop-and-inflight.md) · [暂停/恢复与澄清等待（2026-12-07）](docs/architecture/2026-12-07-chat-pause-resume-checkpointer-design.md)
- [Dashboard 设计（Period2-12）](docs/architecture/2026-10-28-dashboard.md)
- [五因子归因设计（Period2-08，已交付）](docs/architecture/2026-11-02-five-factor-attribution.md) · [交叉评审](docs/reviews/2026-11-02-DevDesign-Review-five-factor-attribution.md)
- [板块数据接入设计（2026-10-31，API-087/088）](docs/architecture/2026-10-31-sector-data.md)
- [用户偏好配置设计（Period2-19，已交付）](docs/architecture/2026-11-11-user-preferences.md)
- [导入映射重构（Period2-20，已交付）](docs/architecture/2026-11-13-import-mapping-refactor.md) · [交叉评审](docs/reviews/2026-11-13-DevDesign-Review-import-mapping-refactor.md)
- [前端 UI 全局化决议（2026-11-19，已实施）](docs/architecture/2026-11-19-frontend-ui-globalization.md)
- [账单导入用户指南（2026-11-18，现行口径）](docs/user-guide/2026-11-18-bill-import-guide.md)
- [LLM 可定制报告设计（Period2-09/13，已交付 2026-12-13）](docs/architecture/2026-12-13-llm-skill-md-reports.md) · [旧月度报告设计（superseded）](docs/architecture/2026-10-28-monthly-report.md)
- [审计读取设计（API-065/066）](docs/architecture/2026-12-17-audit-log-read-design.md) · [实施任务拆分](docs/tasks/2026-12-17-audit-log-read-tasks.md)
- [报告分享设计（API-043~045/130，2026-12-18）](docs/architecture/2026-12-18-report-share.md)
- [人物画像分享设计（API-168~171，2026-12-28）](docs/architecture/2026-12-28-persona-share-design.md)
- [认知策略 P0 数据设计（持仓/暴露/逐笔上下文，2026-12-18）](docs/architecture/2026-12-18-cognitive-strategy-data-design.md) · [P1 设计 v1.5（策略文档/规则评估/画像）](docs/architecture/2026-12-18-cognitive-strategy-p1-design.md) · [实施任务](docs/tasks/2026-12-18-cognitive-strategy-tasks.md) · [用户指南](docs/user-guide/cognitive-strategy.md)
- [基准目录与三线基期=100 设计（2026-12-20）](docs/architecture/2026-12-20-benchmark-instrument-and-base100-chart-v1.3.md)
- [帮助中心文档检索设计（RAG over pgvector，2026-12-22）](docs/architecture/2026-12-22-help-center-doc-rag-design.md) · [实施任务](docs/tasks/2026-12-22-help-center-doc-rag-tasks.md)
- [S10 验收记录](docs/reviews/2026-10-27-p207-S10-acceptance.md)
- [Period2-01/02 实施日志](docs/reviews/Period2-01-02-Implementation-Log.md)
- [开发计划与进度快照](docs/DEV-PLAN-v2.md) · [PRD](docs/prd/PRD-v2.md)

## 许可协议

本项目采用 [PolyForm Noncommercial License 1.0.0](LICENSE)（SPDX：`PolyForm-Noncommercial-1.0.0`）发布：

- **允许**：个人学习、研究、实验、自用，以及慈善/教育/公共研究/政府等非商业机构的非商业用途；可修改、可分发（须随附许可证与版权声明）。
- **禁止**：任何商业用途（含企业内部商业经营、付费服务、SaaS 对外收费、商业产品集成等）。
- 软件按“现状”提供，不附带任何担保；专利与责任条款见 [LICENSE](LICENSE)。
- **商业授权**：如需商用（闭源集成、内部经营、SaaS 收费等），请联系 **714080803@qq.com** 获取书面商业许可。
