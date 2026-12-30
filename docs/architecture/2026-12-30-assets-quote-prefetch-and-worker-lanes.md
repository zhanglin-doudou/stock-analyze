# 资产构建链路重构：行情补拉独立 job + Worker 车道隔离与统一超时

> 状态：**已实施（人工决策已确认并落地）** ｜ 日期：2026-12-30
> 关联：[资产表设计 §6.5](2026-10-25-asset-daily-table.md#65-缺行情自愈构建内单次补拉2026-11-15)、[认知策略数据设计](2026-12-18-cognitive-strategy-data-design.md)、[API-Catalog](../v2/API-Catalog.md)

## 0. 人工决策（已确认，实施不得偏离）

| # | 决策点 | 决定 |
|---|---|---|
| 1 | API-082 202 响应 | 响应体 `type` **保持 `"build_assets"`**（`AssetBuildAccepted.type` 不改） |
| 2 | 统一超时 | **所有 job kind** 统一最大执行时长 300s；超时**终态 `failed`、不重试** |
| 3 | 行情补拉归属 | API-083 的行情补拉**同样走独立 job**；`report_generate` **不拉取行情**，去掉补拉逻辑 |
| 4 | 失败/取消语义 | 补拉 job 取消时不投递后续 job；补拉报错/超时仍继续投递后续 job；后续入队本身失败按前置 job 失败重试 |
| 5 | 重计算车道 | `assets` worker 车道内 `build_assets` 与 `rebuild_period` 各自独立并发配额（默认每进程 **2+2** 协程，互不占槽）；多进程仍由 compose 编排管理（跨进程总并发 = 副本数 × 每进程配额）；其它通用任务由**协程 worker** 执行（单进程内 2 个协程） |
| 6 | `sync_asset_quotes` 检测方式 | **不做 `compute_daily_valuations` 纯内存推演**；按买卖数量经 `PositionReplay` 推演每只证券的持仓区间（清仓后不再计入），再查行情缓存覆盖求补拉区间并触发补拉（2026-12-30 增补：按持仓区间替代原「证券 × 全区间」保守并集） |
| 7 | `report_generate` 范围 | 本次去掉行情补拉；**2026-12-30 增补**：报告链统一改为 `sync_asset_quotes → rebuild_period → report_generate` 并统一三层单飞语义（见 §2.3），`report_generate` 不再内嵌 `build_period`，仍留在通用协程 worker |

## 1. 目标与非目标

**目标**

1. 把 `build_assets` 内的行情补拉（网络 I/O）从长事务中拆出，改为独立前置 job `sync_asset_quotes`：按买卖数量推演持仓区间并与行情缓存覆盖检测缺口、生成补拉列表（不跑估值推演；清仓后不再计入区间），补拉完成后（无论成功/失败/超时）再进入 `build_assets_job`。
2. `build_assets_job` 不再检测/补拉行情，只做纯计算与落库；成功后仍触发 `build_trade_context`。
3. 按 job kind 隔离并发：`assets` 车道内 `build_assets` 与 `rebuild_period` 各自独立并发配额（默认每进程 2+2，互不占槽），其他任务额外 2 个协程并发；worker 统一 300s 超时。
4. 保持外部 API 契约稳定（API-082 202 `type:"build_assets"`）。

**非目标**

- 不改资产估值口径、增量/全量判定、blocked/degraded 语义（仅来源时机变化）。
- 不把 `rebuild_period` 拆成多 job 或拆事务（API-083 仍单 job 单事务；仅行情补拉前置为独立 job）。
- 不引入外部 broker。

## 2. 任务链

### 2.1 API-082（`POST /assets/build`）

```
POST /assets/build
  └─ enqueue  sync_asset_quotes   scope={user}:assets   params={mode, follow_up:"build_assets"}
        ├─ 阶段 detecting [短只读事务] 目标日期区间 → 买卖数量推演持仓区间（清仓后不计）→ 行情缓存覆盖求缺口
        ├─ 取消检查点（取消 → finish CANCELLED，不投递后续）
        ├─ 阶段 pulling   [无 DB 事务]   整批补拉一次（单次、不递归；内部预算 240s）
        ├─ 取消检查点
        └─ 阶段 chaining  [短事务]       enqueue build_assets(mode, quotes_pull_attempted)
                                          + finish 本 job（result_ref=/api/v1/jobs/{build_job_id}）
            └─ build_assets_job（assets 车道；build_assets 独立配额，默认每进程 2）
                 ├─ progress 10 → 取消检查
                 ├─ progress 80 → build_assets()（纯计算 + 四表/state 落库，无网络）
                 ├─ progress 100 → finish
                 └─ 成功且未取消 → enqueue build_trade_context（保持现状）
```

### 2.2 API-083（`POST /jobs/rebuild-period`）

```
POST /jobs/rebuild-period
  └─ enqueue  sync_asset_quotes   scope={user}:assets
              params={mode:"auto", follow_up:"rebuild_period",
                      period, include_exploratory, rf_annual}
        ├─ detecting / pulling / chaining 同上
        └─ chaining: enqueue rebuild_period(scope={user}:period:{period},
                                           params={period, include_exploratory, rf_annual,
                                                   quotes_pull_attempted})
            └─ rebuild_period_job（单事务：rounds → assets → nav → metrics）
                 └─ assets 阶段：build_assets(quotes_pull_attempted=params)（不再补拉）
```

- 入口 job 统一 `sync_asset_quotes`（单飞 scope `{user}:assets`，保证同一用户同一时刻只有一次行情补拉；跨 period 并发 083/082/报告链并发由单飞挡下，返回既有 409 `JOB_ALREADY_RUNNING`）。
- 后续 job 由补拉 job 在**同一短事务**里入队并 `finish`，提交后 `GET /jobs/{id}` 可见 `result_ref`，前端按 `result_ref` 续订。

### 2.3 `report_generate`（2026-12-30 增补：前置链 `sync_asset_quotes → rebuild_period → report_generate`）

```
POST /reports (API-039) / 自动报告调度
  └─ enqueue sync_asset_quotes  scope={user}:assets
              params={mode:"auto", follow_up:"rebuild_period",
                      period, include_exploratory:false, rf_annual:"0.015",
                      report_id, report_type, trigger}
        ├─ detecting / pulling / chaining（复用于 API-082/083 的行情补拉）
        └─ chaining: enqueue rebuild_period  scope={user}:period:{period}
                         params={period, include_exploratory, rf_annual,
                                 quotes_pull_attempted,
                                 follow_up:"report_generate", report_id, report_type, trigger}
              └─ rebuild_period_job（单事务 rounds → assets → nav → metrics）
                    ├─ 成功：同事务 enqueue report_generate（exclude_job_id=当前 rebuild job）
                    │        + finish 本 job（result_ref=/api/v1/jobs/{report_job_id}）
                    └─ 取消/失败：不投递 report_generate
                  └─ report_generate_job（只读工具取数 + LLM 生成，不再调用 build_period）
```

- 报告前置链改为三段：`sync_asset_quotes` 先按持仓区间补拉行情（失败/超时仍继续，取消不投递），`rebuild_period` 构建数据（与 `/nav`/`/metrics` 同口径），`report_generate` 只读工具取数 + LLM 生成；`report_generate` 仍不内嵌 `build_period`、不拉行情。
- API-039 202 `type` 保持 `"report_generate"`，`job_id` 指向入口 `sync_asset_quotes` job；后续 job id 逐段通过 `result_ref=/api/v1/jobs/{id}` 暴露，末段 `report_generate` 终态 `result_ref=report_id`。
- **统一单飞语义**：`sync_asset_quotes`（`{user}:assets`，同参复用/异参 409）、`rebuild_period`（`{user}:period:{period}`，同参复用/异参 409）、`report_generate`（`{user}:report:{type}:{period}:{trigger}`）三层 scope 由 API-082/083/039 与自动调度共享；API-039/调度器入队前预检活跃 `report_generate`（同 report scope）与活跃 `rebuild_period`（同 period scope），命中即 409，入口 sync 的异参冲突由队列单飞挡下。
- `get_latest_for_report` 按 `params.report_id` 不限 kind 取最新 job（入口 sync / rebuild 前置均带 `report_id`）；API-129 SSE 在每段前置 job 成功且 `result_ref` 指向后续时**同流切换**，切换时重置事件游标，直至 `report_generate` 终态。
- 前置重建在重计算车道执行，`sync_asset_quotes` 与 `report_generate` 仍在通用协程 worker 车道。
- `build_assets` 函数本身移除所有补拉分支（不再调用 `_pull_missing_quotes` / `_pull_stale_quotes`，不再二次 `load_prices` / 重算）。

## 3. 缺口检测（`sync_asset_quotes` 的 detecting 阶段）

### 3.1 目标日期区间（full / auto）

只做窗口与账单级查询，**不调用 `compute_daily_valuations` / `load_prices`，不做逐日估值/行情推演**（仅用 `PositionReplay` 逐笔买卖数量推演持仓区间，与估值持仓重放同源）：

- `mode="full"`：目标区间 `[start, end]`，`start = min(live trade.trade_date)`，`end = valuation_end(clock, 用户偏好 data_ready_after)`。
- `mode="auto"`：复用构建的水位线/指纹判定确定目标区间：
  - 可安全增量 → `[rebuild_from, end]`（`rebuild_from = max(start, min(last_built_through+1, end-(SAFETY_DAYS-1)))`，脏行最小日期可前移）；
  - 无 state / 定义版本变化 / `start` 变化 / `last_built_through IS NULL` / `end < last_built_through` / 存在 blocked 行 / 指纹变化但脏行查询不可定位 → 回退为全量区间 `[start, end]`；
  - 无有效流水或 `end < start` → 空计划（直接链式进入后续 job，不补拉）。
- 区间判定仅依赖 `trade` 明细与 `asset_build_state`（及 blocked 行存在性），均为轻量 DB 读；不涉及估值计算。

### 3.2 账单证券代码与需要行情的日期

1. **持仓区间（按买卖数量推演，口径与估值同源）**：
   - 全部 live 流水经 `PositionReplay(alias=bond_alias, rights=rights_resolution(...), fund_codes=money_fund_codes(...))` 逐笔推演 `quantity_after_units`（买入/送转/配股/新股中签加数量、卖出减数量、超卖截断到 0）；按 `needs_quote` 跳过债券/伪代码/货基（可转债归并 canonical 上市代码）。
   - 证券数量从 0 → 正数的交易日开一段持仓区间，从正数 → 0（清仓）时区间止于**清仓前最后一个工作日**（清仓当日资产表按 qty=0 跳过估值，之后不再计入需求）；再次买入另起一段区间。
   - 每段区间按目标窗口 `[window_from, end]` 裁剪，再收敛到周一~周五（资产表周末不写行）；`auto` 增量窗口起点已持仓的标的自然从 `window_from` 起算，不再依赖持仓表回退。
2. **需要行情的日期区间**：
   - 每只证券的需求区间 = 上述持仓区间列表（可能多段）；用于补拉的窗口 = 各段 `[start − PRICE_LOOKBACK(45d), end]`（向前多留回溯窗以找停牌/长假后的前收盘）；
   - 若需求起点前回溯窗内已有收盘价，则该段只对 `[start, end]` 内缺失的交易日求缺口；否则整段补拉。
   - 末日 stale 检查只对区间覆盖到 `end` 的证券要求 `end` 当日行情；已清仓证券不再要求 `end` 行情。

### 3.3 查询需要补拉的日期区间并触发拉取

1. **查缓存覆盖**：在短读事务内按证券批量查询 `market.daily_bar` 在 `[min_start − 45d, end]` 内的已有交易日（`SELECT symbol, trade_date ...`），按各持仓区间求缺口：
   - 区间内缺失的工作日段（可用交易日历/已有缓存最大最小值求补集）；
   - 区间最后一日（仅持有到 `end` 的标的会落到 `end`）最新缓存 bar 日期 `< last_needed` 的 → 缺口 `[last_bar+1, last_needed]`（对应 stale 队列）。
2. **生成补拉计划**：`QuoteGapPlan{by_symbol: {symbol: [(from, to), ...]}, attempted}`；`attempted = 缺口非空`。
3. **触发拉取（pulling 阶段）**：按标的缺口调用 `market_data.sync_daily_bars(targets, from, to)`（仅 `SyncableMarketSource`；replay/无缓存端口跳过）；整批/单标的失败只记录 failed 列表与日志，不抛错。
4. 补拉完成后即进入链式交付：`build_assets` 自己再用 `load_prices` + `compute_daily_valuations` 重算并判定 blocked/degraded；检测阶段不产出 `missing_quotes`/`stale_quotes` 文案。

> 设计取舍：检测阶段不做估值/行情纯内存推演（不调 `compute_daily_valuations` / `load_prices`），但按买卖数量复用 `PositionReplay` 推演持仓区间：清仓后不再浪费拉取，避免原「证券 × 全区间至 end」对已清仓标的的多余补拉；缺口仍由交易日历/缓存覆盖求得，保守留有 45d 回溯窗，`sync_daily_bars` 内部按真实缺口/负缓存过滤。

### 3.4 补拉阶段约束

- 阶段内超时预算 `PULL_TIMEOUT_SECONDS=240`（`< 300s` 总超时），超时按「attempted、补拉失败」处理并继续链式交付；
- 该阶段**不持有业务数据库事务**：`market_live` 自身用独立短事务/跨进程 advisory lock 写缓存；handler 不借用租户长事务；
- 沿用 `_pull_missing_quotes` / `_pull_stale_quotes` 的日志事件与 failed 汇总字段（`assets.quotes_pull` / `assets.stale_quotes_pull` 可合并为 `assets.quotes_pull` 带 from/to 缺口列表）。

### 3.5 链式交付与失败矩阵

| 情况 | 行为 |
|---|---|
| 无缺口（缓存已覆盖 / 无流水 / 回拨 / 无持仓证券） | 直接入队后续 job，`quotes_pull_attempted=false` |
| 补拉成功 | 入队后续 job，`quotes_pull_attempted=true` |
| 补拉整批异常 / 单标的失败 / 阶段超时 | 记录 `log.warning` 与 job.result，**仍入队后续 job**，`quotes_pull_attempted=true`（行级/state 呈现最终提示） |
| 运行中取消 | `finish(CANCELLED)`，**不投递后续 job**，不补拉后续步骤 |
| 入队后续 job 失败（异参冲突 409 / 配额等） | 本 job 抛错走 runner `_mark_failed`（可重试失败，`attempt<3` 回 `pending` 退避重试） |
| 超时（300s 总超时） | runner 终止任务，终态 `failed` + `JOB_TIMEOUT`，不重试 |

- **配额**：链式入队后续 job 时，`JobQueue.enqueue(..., exclude_job_id=当前补拉 job)` 的并发计数排除自身，避免 `USER_CONCURRENT_LIMIT=4` 因“补拉 job 仍 running”误触 `QUOTA_EXCEEDED`。
- **取消检查点**：detecting 后、pulling 后（入队前）各一次。

### 3.6 事务与执行模式

- 新增无状态 handler 注册表 `STATELESS_HANDLERS`（签名 `(queue, db, job, clock, services)`），`sync_asset_quotes` 属于此类；`WorkerRunner._execute` 对其**不开启外层 `tenant_tx`**。
- handler 内三段事务边界：
  1. `db.tenant_tx(user_id)` 短读事务：检测 → 立即提交释放连接；
  2. 无事务：网络补拉；
  3. `db.tenant_tx(user_id)` 短事务：取消检查 + 入队后续 job + `finish` 本 job（`emit` 先 flush 再取 seq）。
- 进度通过 `queue.progress_committed`（独立短事务）上报，SSE 阶段边界立即可见。
- 其余 handler 仍沿用现有 `tenant_tx` 长事务模型。

## 4. `build_assets_job` 改造

- `build_assets(session, *, ..., mode, quotes_pull_attempted: bool = False)`：
  - 删除 `isinstance(market_data, SyncableMarketSource)` 下的 `_pull_missing_quotes` / `_pull_stale_quotes` / 重读 `load_prices` / `_valuate()` 分支；
  - `quotes_pull_attempted` 仅用于缺行情最终提示（行级 `请联系技术支持解决` 与 `state.status_reason`）。
- `build_assets_job`：
  - 从 job params 读取 `quotes_pull_attempted`（布尔，默认 `false`）；
  - 阶段、`job.result` 键、单飞语义保持不变；`quotes_pull_attempted` 加入 `_INTERNAL_PARAMS`（不参与单飞/幂等 digest）；
  - 成功且未取消后仍由 `handlers._build_assets` 投递 `build_trade_context`（不变）；
  - `params.scope == "sector"` 分支（API-134）保持在最前，逻辑不变。
- 其余调用方：
  - `rebuild_period_job`：从 params 读取 `quotes_pull_attempted` 并透传 `build_period(..., quotes_pull_attempted=...)`；
  - `report_generate`：数据由前置 `rebuild_period` 构建（不拉行情）；handler 本身不再调用 `build_period`（见 §2.3）；
  - `handlers._sync_asset_quotes` 链式投递时按 §2 写入参数。

## 5. 队列与同飞

- 新增 job kind：`sync_asset_quotes`；scope `{user_id}:assets`。
- 单飞索引 `(kind, scope_key) WHERE status IN (pending,running)` 对两类 job 分别生效；链式交接在同一事务中“先入队后续 job、再 finish 前置 job”，不存在双活跃窗口。
- API-082 复用逻辑：
  - 幂等 begin 后，先查同 scope 活跃 `build_assets`（前置已完成）：`semantic_params` 对比 `{"mode"}`，同参复用该 `job_id`（`X-Job-Reused`），异参 409 `JOB_ALREADY_RUNNING`；
  - 否则 `enqueue(kind="sync_asset_quotes", params={"mode", "follow_up":"build_assets"})`（同参复用 / 异参 409 / 唯一索引竞态复用沿用现状）。
- API-083：入队前活跃检查扩展为 `sync_asset_quotes` + `build_assets`（沿用对 `rebuild_period` 已有检查）；`sync_asset_quotes` 异参（不同 period）并发 → 409 `JOB_ALREADY_RUNNING`。
- API-134（`scope=sector` 的 `build_assets`）：可选前置检查 `sync_asset_quotes` 活跃则 409；运行期锁冲突仍按可重试失败 `JOB_ALREADY_RUNNING`。

## 6. API 契约（对外保持稳定）

- **API-082 202**：`{job_id, type:"build_assets", status:"pending", links{self,events}}` **不变**（决策 1）；`job_id` 指向入口 `sync_asset_quotes` job；后续构建 job id 通过 `result_ref=/api/v1/jobs/{build_job_id}` 暴露，客户端（`useStaleAssetBuild`）收到终态后按 `result_ref` 续订 build job。
- **API-083 202**：`JobAcceptedOut.type` 保持 `"rebuild_period"`；`job_id` 同样指向入口 `sync_asset_quotes`，链尾为 `rebuild_period`，`result_ref` 同机制。
- `GET /jobs/{id}` 的 `type` 返回实际 kind；`sync_asset_quotes` 终态 `result_ref` 指向后续 job 的 `/api/v1/jobs/{id}`。
- 错误码新增：`JOB_TIMEOUT`（超时终态失败；需同步 `stock_contracts/errors.py`、API-Catalog §3、`make api-check`）。
- 文档同步：API-Catalog §4 API-082/083 说明、§5.1 任务表（新增 `sync_asset_quotes` 行、修订 `build_assets` 行“不再补拉”）、§2/§3 错误码表；`make api-snapshot && make api-check && make sdk`。

## 7. Worker 并发车道与超时

### 7.1 按 kind 隔离：`assets` 车道内 2+2 独立配额 + 协程通用 worker（决策 5/7）

| 角色 | 消费 kind | 并发模型 | 进程模型 |
|---|---|---|---|
| `assets` worker（重计算车道） | `build_assets` 与 `rebuild_period` 各自独立循环 | 每进程 `build_assets` **2 协程** + `rebuild_period` **2 协程**（独立配额、互不占槽）；跨进程总并发 = 副本数 × 每进程配额 | 多进程由 **compose 编排**管理（应用内不起子进程） |
| `general` 通用 worker | `exclude_kinds=("build_assets","rebuild_period")` | 单进程内 **2 个协程**（额外新增，含前置 `sync_asset_quotes`、`rebuild_rounds`、`build_trade_context`、`report_generate` 等其余任务） | 协程 worker（单进程，可横向扩展） |

- 两者共享事务级 advisory lock 语义：`rebuild_period_job` 的 assets 阶段也取 `{user}:assets`；`assets` 车道内两类重计算各自独立配额（先 `priority, available_at, created_at` 先到先得），`build_assets` 与 `rebuild_period` 互不占槽，避免在通用协程 worker 内阻塞事件循环/心跳。
- `JobQueue.claim` 增加 `exclude_kinds` 参数（`kind NOT IN (...)`）；默认无参行为不变。多进程 worker 仍依赖 `FOR UPDATE SKIP LOCKED` 保证各进程领到不同 job。
- `WorkerRunner` 新增 `build_assets_concurrency`（每进程 `build_assets` 协程配额，默认 2）、`rebuild_period_concurrency`（每进程 `rebuild_period` 协程配额，默认 2）、`general_concurrency`（`general` 角色协程数，默认 2）；旧 `concurrency` 参数保留（映射 `general`，兼容测试）。对应环境变量 `WORKER_BUILD_ASSETS_CONCURRENCY` / `WORKER_REBUILD_PERIOD_CONCURRENCY` / `WORKER_GENERAL_CONCURRENCY`。跨进程总并发由 **compose 副本数 × 每进程配额** 决定。
- 进程角色（目标部署）：`WORKER_LANE=assets`（多进程实例由 compose 编排，默认每进程 `build_assets` 2 + `rebuild_period` 2 独立配额）/ `general`（单进程 2 协程，消费其余 kind，含 `sync_asset_quotes`，可按需扩展副本）；单机开发/测试允许 `WORKER_LANE=all`（单进程内同时起 2+2 重计算协程 + 2 协程通用车道）。**配额口径：`build_assets` 与 `rebuild_period` 各自跨进程同时执行数 = `assets` 副本数 × 对应每进程配额（默认 1 副本 = 2+2）**。
- 进程入口：`python -m stock_worker` 按 `WORKER_LANE` 选择角色；多进程由编排（compose 副本/进程守护）拉起，每进程独立 `Database` 连接池 —— 需按角色配置 `STOCK_DB_POOL_SIZE / STOCK_DB_MAX_OVERFLOW`（assets 进程仅需少量连接），保证 `所有 worker 进程池 + api 池 + PG 保留 ≤ max_connections`。
- `_reaper` 由 `general` 进程运行（本身 `SKIP LOCKED` 并发安全，且只需一个实例）；自动报告调度仅在一个 `general` 进程启用，避免多进程重复入队；`assets` 进程不启动 `_reaper`/`_scheduler`。
- 链式衔接：`sync_asset_quotes` 在 `general` 协程车道执行（检测已不做 CPU 重的推演）；`build_assets` / `rebuild_period` 由任一个 `assets` 进程领取执行（进程间通过 PG 队列解耦，不依赖同进程内传递）。
- `report_generate` 本次不迁入重计算车道（仍在 `general` 协程 worker），后续单独立项分析（决策 7）。

### 7.2 统一 300s 超时（决策 2）

- 配置：`WORKER_JOB_TIMEOUT_SECONDS`（默认 300，`gt=0`），`WorkerRunner` 可构造覆盖（测试用）。
- `runner._execute`：以 `asyncio.timeout(job_timeout_seconds)` 包住 handler 执行（含长事务/无状态 handler）：
  - 超时 → 退出 `tenant_tx` 自动回滚（写入全部丢弃）；捕获 `TimeoutError` → 独立事务 `_mark_failed(retryable=False, error_code=JOB_TIMEOUT)`，终态 `failed`、emit `failed` 事件；
  - `finally` 取消心跳协程；外部取消仍抛 `CancelledError` 不落失败，由 90s 租约/reaper 回收；
  - 需核对现有 handler 不外吞 `CancelledError`（吞取消会使超时失效）。
- 影响：`rebuild_period`（已进入重计算车道）、`strategy_eval`、大用户全量 `build_assets`、`report_generate` 等超过 300s 将被终止为 `failed`（人工已确认）。

## 8. 测试与门禁要点

- 单测（platform）：`claim(exclude_kinds)`；链式 `enqueue(exclude_job_id)` 配额；`quotes_pull_attempted` 不入 digest。
- 单测/集成（review/worker）：`sync_asset_quotes` 检测不调用 `compute_daily_valuations`/`load_prices`（spy 断言）；full/auto 目标区间；证券集合含增量窗口起点持仓与保守回退；`market.daily_bar` 覆盖缺口（含 `end` 当日 stale 缺口）计算；周末/停牌/新股/可转债别名；无流水/时钟回拨空计划。补拉成功/异常/超时均继续后续 job；取消不投递；build 无网络调用（spy）；`build_assets` 成功后仍入队 `build_trade_context`；API-083 链式与 `report_generate` 不拉行情。
- worker：车道隔离（`assets` 车道内 `build_assets` 2 + `rebuild_period` 2 独立配额、互不占槽，占满时通用车道仍能消费）；超时终态 failed + `JOB_TIMEOUT` + 回滚 + 循环继续；stateless handler 无外层长事务。
- API：`test_api_082_assets_build.py`（202 `type=build_assets` 不变、drain 链式两 job、活跃复用/异参 409）；`test_api_083_rebuild_period.py` 链式回归；隔离矩阵无新端点应保持通过。
- 前端：`useStaleAssetBuild` 按 `result_ref` 跟随链、takeover 匹配两类 kind、相关 mock/断言更新。
- 门禁：`make lint`、`make typecheck`、`make api-snapshot && make api-check && make sdk`、`make test-p2`、`make test-metrics`、`make test-isolation`。

## 9. 风险与后续

1. 300s 超时可能截断重任务（`rebuild_period`/`strategy_eval`/大用户全量），需上线后观测，必要时另立设计讨论按 kind 预算（本期按决策统一 300s）。
2. 缺口检测按 `PositionReplay` 买卖数量推演的持仓区间（多段、清仓后不计、周一~周五、窗口裁剪）与行情缓存覆盖求缺口：需用交易日历、周末、停牌、新股、可转债别名、清仓/部分卖出/再次买入等用例防止漏拉或多拉；已清仓后不再要求 `end` 行情。
3. 补拉 job 与 API-134 共享 kind 不同但 scope 相同，仍存在一次无效补拉的窄竞态，由前置检查 + 失败重试兜底。
4. `build_assets` 与 `rebuild_period` 各自跨进程并发上限依赖 compose 编排配置（`WORKER_LANE=assets` 副本数 × 对应每进程配额；默认每进程 2+2），且多进程各自持有独立连接池，上线前须核对编排副本数与连接池预算（`max_connections`）；两类 kind 配额独立，长时间 `rebuild_period` 不再占用 `build_assets` 槽位（反之亦然）。
5. 报告链为 `sync_asset_quotes → rebuild_period → report_generate` 并统一三层单飞：同用户共享入口 `{user}:assets`（与 API-082/083/调度器并发异参 → 409）、同 period 共享 `{user}:period:{period}`（含报告与 API-083 互斥）、`report_generate` 按 report scope 单飞；API-039/调度器预检活跃 report/rebuild 后入队。任一段前置取消/失败不投递后续（报告按最新 job 终态映射 failed）；SSE 同流逐段切换并重置事件游标（断线重连跨 job 时可能少收部分中间进度帧，终态仍补发）。行情补拉失败/超时仍继续重建，缺行情按 blocked/degraded 语义表达。
