# 认知策略 P0：每日持仓/组合暴露与入场/退出上下文 技术设计（v1.3）

> 状态：v1.3，技术负责人复审中（2026-12-18）。范围已确认：**P0 = 每日持仓/组合暴露 + 入场/退出上下文**。
>
> 本版为 v1.3 复审修订：关闭 3 个 B、5 个 M、6 个 minor；P0 撤回行业 lookahead。文中不含实现代码。
>
> 相关事实：[资产日表设计](2026-10-25-asset-daily-table.md)、[18 指标口径](2026-10-26-metrics-three-domain.md)、[回合洞察](2026-11-04-fifo-round-insights.md)、[板块数据](2026-10-31-sector-data.md)、[账单旗标定义](../../backend/packages/core/src/stock_core/trade_flags/definitions.py)。

## 0. 评审修订记录

### 0.1 v1.1 评审修订记录

| 编号 | 结论 | 关闭位置 |
|---|---|---|
| BLK-1 | `trade_context` **明确依赖**资产重放副产物 `trade_position_snapshot` + `holding_daily/exposure`，失效键加持仓维度；blocked 日权重 null | §3.6/§3.7/§3.10/§4.2 |
| BLK-2 | 单笔持仓快照由资产重放副产物产生；holdings/成本域统一 `stable_order`、`avg_cost_units`、`PositionReplay`；FIFO 回合域保留独立顺序且不用于持仓；09/10 只消费不重放 | §3.2/§4.3/附录 A/§10 H9 |
| BLK-3 | 冻结四表完整列清单（列名/scale/nullable/来源公式），补齐 post_*、max_close_20、entry_net、avg_cost_before、equity_ratio、non_stock、成本/总资产 | §5.1/附录 A/附录 B |
| BLK-4 | 复用 `coverage_status`（0.95/0.90）与既有缺失码；删除 0.50 新分界；不新增行业低覆盖码 | §3.5/§3.9 |
| BLK-5 | 裸 close 特征窗口内出现公司行动 → null + `CORPORATE_ACTION`；异常跳跃 → `PRICE_JUMP_REVIEW` | §3.6/§3.7 |
| BLK-6 | 重写 G1/G4/G5：明确 scale、逐日 close、bar 窗口、`up_streak` 期望、`days_to_target` 独立计算 | §8 |
| BLK-7 | 唯一持仓/金额事实写入者=`build_assets`（含 API-083）；单飞键 `{user}:assets`；取消 `build_holdings`，仅保留 `refresh_holdings_sector(scope=sector)` UPDATE 行业列；回填走 API-082 `mode=full`；API-134 仅 sector 刷新 | §4.1/§4.2/§5.2 |
| BLK-8 | `exposure` 镜像资产日期集合（含 blocked）；`holding_daily` 只写非 blocked 非零持仓；DB blocked 存 0+status、API 转 null；`weight_before` 取 ≤T-1 最近 exposure，blocked→null，stale 可用+`HOLDINGS_STALE` | §3.1/§3.4/§3.8 |
| MAJ-1 | 行业 PIT：新增 `industry_status`、`industry_effective_from`；未覆盖 → null + `SECTOR_HISTORY_NOT_COVERED`；默认 fail-closed | §3.5/§10 H8 |
| MAJ-2 | `equity` 只含 `classify_symbol==stock`；ETF/基金/债券进 `non_stock_market_value`；行业只映射股票 | §3.4 |
| MAJ-3 | 声明新 exposure 为 P1 权威；`/sectors/overview` 保持只读现状；同日权益回归差异用 `SECTOR_ASSET_MISMATCH` 披露 | §2.2/§7 |
| MAJ-4 | `trade_context` 逐特征状态 + `missing[{field,code}]`；整体 status 仅作优先级摘要 | §3.9/附录 A |
| MAJ-5 | `FeatureSpec` 增 `lookahead`、`available_at`；P1 默认只消费 `lookahead=false` | §4.3/附录 B |
| MAJ-6 | `post_*` 按 horizon 独立留值；`forward_status` 逐 horizon；horizon 20 缺失不置空 horizon 5/10 | §3.7/附录 A |
| MAJ-7 | streak 由重放逐笔记录 `streak_start/streak_first_buy_net/avg_cost_before`；不调用当前态函数 | §3.2/§3.7/§10 H4 |
| MAJ-8 | T-CS-12 拆 12a（Catalog/错误码/快照）与 12b（api-check/sdk/矩阵） | 任务表 |
| MAJ-9 | 02/08/09/10 各自带单测；T-CS-13 只做集成/RLS/金标/性能 | 任务表 |
| MAJ-10 | API-083 纳入 T-CS-04；同事务写持仓/暴露；`job.result` 增摘要键 | §4.1/§5.2/任务表 |
| MAJ-11 | 删除第二水位线；合并进 `asset_build_state`（H7 字段与顺序） | §4.1/§5.1/§10 H7 |
| MAJ-12 | `INVALID_CURSOR` 实际为 400，设计同步 | §5.2 |
| MAJ-13 | 列表不返回 count，`has_more` 用 limit+1；单页 ≤2 SQL（v1.3 B-3 改 ≤3） | §1.3 A11/§5.5 |
| MAJ-14 | API-134 仅 `scope=sector`；回填走 API-082；单飞共用 `{user}:assets` | §5.2 |
| MAJ-15 | `asset_daily` 为金额主数据；`exposure` 金额为同事务副本 + `asset_daily_id`；A1 全量逐日相等 | §3.4/§1.3 A1/§10 H5 |
| H1 | 默认市值/总资产；补成本/总资产列；四个权重列名可区分、不可跨口径相加 | §3.3/附录 A |
| H2 | `sector_as_of` 取 `sector_sync_state.as_of`；PIT 依据存 `industry_effective_from` | §3.5 |
| H3 | `-5%/+10%/60` 改名 `reference_v1`，`scenario_source=default`；P1 仅用户显式场景参与规则 | §3.7/§3.10 |
| H4 | 卖出侧从 streak 首买起算；`entry_net`=streak 首买净价；`avg_cost_before` 另存；部分卖出覆盖整段 streak | §3.7 |
| H5 | 独立 exposure 表可接受；声明 asset 主数据；状态并入 asset_build_state；A1 全量 | §3.4/§4.1/§10 H5 |
| H6 | 未构建读 200 + `build.state=missing`；409 只给 POST 前置/同 kind 入队冲突/083 入队前检测；跨 kind 运行期不伪装 409；API-132 默认近 1 年 | §5.2/§5.3 |
| H7 | `asset_build_state` 增持仓/暴露/行业状态列；顺序与 CAS 写入规则固定 | §5.1/§10 H7 |
| H8 | 历史行业 lookahead（v1.3 撤回）：P0 只保留 fail-closed，无配置键/码 | §3.5/§10 H8 |

### 0.2 v1.2 修订记录（残余项）

| 编号 | 结论 | 关闭位置 |
|---|---|---|
| RB-1 | 公司行动/异常跳跃规则覆盖 `days_to_stop/days_to_target/first_hit`；G6 改为 `up_streak/mfe/mae/days/first_hit` 全 null+码 | §3.6/§3.7/§8 G6/§1.3 A6/A7 |
| RB-2 | 与 `/sectors` 对齐：`E_map>0` 即输出行业权重，`coverage_status=insufficient` 不抑制权重；不新增低覆盖码；G2a 改为 insufficient+权重 | §3.4/§3.5/§8 G2a/§1.3 A3 |
| RB-3 | 单飞改为 PG advisory xact lock（`{user}:assets`）或 state 行锁，不能用 job 唯一索引嵌套；API-134=`kind=build_assets`+`params={scope:sector}`+202+Location；API-083 assets 阶段取同一锁 | §4.1/§5.2/§6/任务 T-CS-04/06 |
| RB-4 | 补 `weight_cost_equity_*`、context 权益权重与 `industry_status`；snapshot 行域写死；补 `holdings_status`/`orphan` 枚举 | §3.2/§3.8/§5.1/附录 A.3/A.4/附录 B |
| RB-5 | H8 已由 v1.3 撤回；P0 只保留 fail-closed，无配置键/码 | §3.5/§10 H8/附录 C |
| M1 | 区分 stale 与未构建：stale 仍用旧行+`HOLDINGS_STALE`；无行才 `HOLDINGS_NOT_BUILT`；blocked 才 null | §3.8/§3.9/§4.2/§5.3 |
| M2 | 失效键与状态补 `asset_definition_version`；`holdings_definition_version` 为持仓+资产会计版本组合 | §3.10/§5.1/附录 A.4/任务 T-CS-11 |
| M3 | `avg_cost=0` 除零：`ret_vs_cost=null+ZERO_COST_BASIS`；未知成本用 `NO_COST_BASIS`；与旗标 v1.4 的 0 成本有效语义分开 | §3.7/§3.9/附录 B |
| M4 | snapshot/context 只对 `side in (buy,sell)`、qty>0、非公司行动流水生成 | §3.2/§5.1/附录 A.3 |
| M5 | `available_at`/scale 修正：exit.mfe/mae 用 `measure_end`；entry.after 用 T 收盘；`holding_trading_days` scale=0 | 附录 B |
| M6 | API-134 明确 202+Location；同日 exposure 状态并入 build 块（v1.3 B-3 改 exposure 驱动、≤3 SQL） | §5.2/§5.3/§1.3 A11 |
| M7 | 合并两份 `_position_states`；NAV helper 委托共享实现；T-CS-02 范围补全 | §3.2/§4.3/任务 T-CS-02 |
| minor 1~12 | G4 streak=9；G1 补成本权重；G2a 码写死；G5 卖出净价=10.80；A4 排除易变字段；A12 补门禁；`horizon_bars`；forward_status 字符串键；context 补权益权重/行业状态；holding missing 来源；orphan 入枚举；F5/F6 行号与码边界 | §1.3/§2.1/§3.5/§3.9/§5.1/§5.2/§5.3/§8/附录 A/B/C |

### 0.3 v1.3 修订记录（复审残余）

| 编号 | 结论 | 关闭位置 |
|---|---|---|
| B-1 | 删除 `asset_build_state.asset_definition_version` 新列，复用既有 `definition_version`；snapshot/context 自身 `asset_definition_version` 保留 | §3.10/§5.1/附录 A.3/A.4/任务 T-CS-01 |
| B-2 | P0 撤回行业 lookahead：删除 `lookahead` 状态、`SECTOR_CLASSIFICATION_LOOKAHEAD` 码、H8 配置键；默认 fail-closed | §3.5/§7/§10 H8/附录 C/任务 T-CS-03 |
| B-3 | API-131 改为 exposure 驱动 LEFT JOIN holding，按日返回 `exposure_status`；A11 改 ≤3 SQL；build 块只保留全局 state | §1.3 A11/§5.2/§5.3/§5.5/任务 T-CS-05 |
| M-1 | `exposure.status` 收窄为 `ok/degraded/blocked`；stale 只在 build/读路径派生，不落库；`holdings_status` 不含 stale | §3.8/§3.9/§5.1/附录 A.2 |
| M-2 | `SECTOR_MEMBERSHIP_MISSING` 保留组合级；行级改用 `SECTOR_SYMBOL_NOT_MAPPED`；G2a 固定码 | §3.5/§3.9/§8 G2a |
| M-3 | 同 kind 冲突由 job 部分唯一索引 409；跨 kind 运行期冲突为可重试任务失败（`JOB_ALREADY_RUNNING`），083 入队前检查持久状态 | §4.1/§6/任务 T-CS-04 |
| M-4 | `trade_context.status` 补 `orphan` 最高优先级；软删置 orphan，恢复重算 | §3.9/§9/附录 A.4 |
| M-5 | G2a 固定夹具/码；删除附录 C 重复 >200 bullet | §8 G2a/附录 C |
| minor 1~6 | G1 补 `weight_cost_equity`；`holding_definition_version` 格式 `1.0\|2.9`；context 限定 stock/fund；after 权重统一 snapshot 由 exposure 回填；industry_status_after=T close；Location 补 `/api/v1` | §3.2/§3.8/§3.10/§5.2/§8/附录 B |

## 1. 需求来源与验收标准

### 1.1 需求

1. **逐日持仓与组合暴露**：某日持仓、数量/成本/市值、单票权重（市值/成本、总资产/权益）、现金/仓位、行业暴露。
2. **入场/退出上下文**：买入前涨幅/连涨/距高点、买后 MFE/MAE、到止损/目标天数、卖出后 5/10/20 日表现。

### 1.2 非目标

- 不做策略文档/规则 CRUD、规则抽取、评估引擎、人物画像（P1/P2）。
- 不做成交量/市值/龙头/分钟线/盘口；不做盘前计划。
- 不改 `review.round` FIFO 口径；不改 `asset_daily` 会计口径。
- P0 不做前端页面。

### 1.3 可失败验收标准

| ID | 验收标准 |
|---|---|
| A1 | 逐日全量：`exposure.cash/holding_market_value/total_assets/holding_cost/unrealized_pnl` 与同日 `asset_daily` 逐分相等；`exposure.asset_daily_id` 指向该行 |
| A2 | `Σ weight_mv_total + cash_ratio = 1`（≤1bp）；股票 `Σ weight_mv_equity = 1`、`Σ weight_cost_equity = 1`（对应分母>0）；`weight_mv_total/weight_cost_total` 不要求加总为 1；四个权重列不可跨口径相加 |
| A3 | 行业权重分母恒为 `E_map`；组合级覆盖率复用 `coverage_status`（≥0.95 ok、≥0.90 degraded、否则 insufficient），行级 `industry_status` 按 §3.5；`E_map>0` 即使 insufficient 也输出权重，仅 `E_map=0` 时行业字段 null；禁止等权/总资产分母 |
| A4 | 同一输入重复构建，四表行数/主键/数值逐位一致（排除 `rebuilt_at/updated_at/state.version`）；流水修正后只改脏窗口；`holdings_built_through/data_as_of` 前进 |
| A5 | blocked 日：`exposure` 写行且 DB 数值 0+`status=blocked`（API 转 null）；`holding_daily` 不写行；禁止 0 冒充 |
| A6 | 入场窗口特征（含 `mfe/mae/days/first_hit`）历史不足/无 bar/公司行动 → null + 对应码；不输出 0；`up_streak` 与 bar 窗口一致 |
| A7 | 退出特征按收盘口径；`mfe/mae/days_to_stop/days_to_target/first_hit` 窗口含公司行动 → null + `CORPORATE_ACTION`；同日双触发 `both_same_day`；`days_to_stop/target` 独立计算 |
| A8 | `post_buy/post_sell` 按 horizon 独立留值；非 `ok` 的 horizon 为 null 并单独标状态，不整行置空 |
| A9 | 证据可追溯到 `holding_daily.id`/`exposure.id`/`trade_position_snapshot.id`/`trade_context.id`/`trade_id`/`round_id`，并带展示值快照 |
| A10 | 跨账号读/写 404；RLS 覆盖四表；admin 读业务 403 |
| A11 | 列表 `has_more` 用 `limit+1`，不返回 count；单页 ≤3 条 SQL（exposure 驱动 LEFT JOIN holding + build 全局 state + 必要汇总）；blocked 日由 `exposure_status` 区分 |
| A12 | `api-check`、`sdk`、`test-p2`、`test-isolation`、`gate_rls_coverage`、`gate_tenant_coverage`、`test_openapi_contract`、金标结构门禁全绿；SKIP 显式 |

## 2. 当前实现事实与文档冲突

### 2.1 事实

| # | 事实 | 依据 |
|---|---|---|
| F1 | 资产逐日重放维护 `holdings/cost_basis/cash`，处理货基、转债别名、配股、超卖、缺行情 blocked | [assets.py:344-627](../../backend/packages/review/src/stock_review/application/assets.py#L344-L627) |
| F2 | 仓库存在 4 处加权成本重放：资产、NAV、回合洞察、`portfolio.holdings_at`；两套稳定序：`assets._stable_order` 与 `insights._trade_order_key`；均价一处 floor、一处无统一 helper | [assets.py:405-466](../../backend/packages/review/src/stock_review/application/assets.py#L405-L466)、[nav.py:390-490](../../backend/packages/review/src/stock_review/application/nav.py#L390-L490)、[insights/service.py:595-636](../../backend/packages/review/src/stock_review/insights/service.py#L595-L636)、[portfolio.py:146-238](../../backend/packages/review/src/stock_review/application/portfolio.py#L146-L238) |
| F3 | 单标的估值原语：行情按收盘、债券/伪代码按成本、待上市新股按认购成本 | [valuation.py:156-224](../../backend/packages/review/src/stock_review/application/valuation.py#L156-L224) |
| F4 | 行情只有收盘与日收益，无 high/low/volume | [market_models.py:41-64](../../backend/packages/platform/src/stock_platform/market_models.py#L41-L64) |
| F5 | 行业成分 SCD2；同步状态表 `market.sector_sync_state.as_of` | [sectors.py:74-100](../../backend/packages/platform/src/stock_platform/repositories/sectors.py#L74-L100)、[market_models.py:267-280](../../backend/packages/platform/src/stock_platform/market_models.py#L267-L280) |
| F6 | 覆盖率状态 `coverage_status`：≥0.95 ok、≥0.90 degraded、否则 insufficient；既有码含 `SECTOR_MEMBERSHIP_MISSING/SECTOR_HISTORY_NOT_COVERED/SECTOR_ASSET_MISMATCH/SECTOR_HOLDING_TRUNCATED` | [status.py:1-40](../../backend/packages/core/src/stock_core/sector/status.py#L1-L40)、[sectors.py:91-101](../../backend/packages/review/src/stock_review/application/sectors.py#L91-L101) |
| F7 | 真实交易日历来自基准 bar；`round.holding_days` 仍是工作日近似 | [insights/calendar.py:1-70](../../backend/packages/core/src/stock_core/insights/calendar.py#L1-L70) |
| F8 | 前瞻收益 5/10/20、B0~B3、`max/min_close`、公司行动 fail-closed | [models.py:495-555](../../backend/packages/review/src/stock_review/models.py#L495-L555)、[forward.py](../../backend/packages/core/src/stock_core/insights/forward.py) |
| F9 | `/sectors/overview` 用 FIFO open rounds + `HOLDINGS_MAX=200`，只算单日；新 exposure 用资产重放 | [sectors.py:558-611](../../backend/packages/review/src/stock_review/application/sectors.py#L558-L611)、[portfolio.py:258-304](../../backend/packages/review/src/stock_review/application/portfolio.py#L258-L304) |
| F10 | 公司行动判定 `is_corporate_action` 与日期聚合 `_corporate_action_dates` 已存在 | [corporate_actions.py:16-32](../../backend/packages/ledger/src/stock_ledger/corporate_actions.py#L16-L32)、[insights/service.py:550-566](../../backend/packages/review/src/stock_review/insights/service.py#L550-L566) |
| F11 | 旗标阈值共享；`reduce_loss` 与回本/加仓共用 `near_equal_tolerance_bps` | [engine.py:193-220](../../backend/packages/core/src/stock_core/trade_flags/engine.py#L193-L220) |
| F12 | 资产构建状态已有 `current/stale/blocked/missing` 判定链 | [assets.py:1569-1660](../../backend/packages/review/src/stock_review/application/assets.py#L1569-L1660) |
| F13 | API-083 `rebuild_period` 内顺序执行 rounds→assets→nav→metrics，单飞键为 `{user}:period:{period}` | [API-Catalog API-083](v2/API-Catalog.md#L420) |
| F14 | 全仓无 strategy 表/端点；报告模板仅 monthly/annual | [models.py:690-703](../../backend/packages/review/src/stock_review/models.py#L690-L703) |

### 2.2 冲突与处置

| # | 冲突 | 处置 |
|---|---|---|
| C1 | `perf.concentration` 是盈利集中度，不是仓位集中度 | 新增 `weight_mv_*`，不改指标 |
| C2 | `portfolio.holdings_at` 请求时单日重建、cached_only、上限 200 | 只作当前快照；历史序列落 `holding_daily` |
| C3 | holdings/成本域 3 处重放 + 回合洞察 1 处，2 套稳定序，均价 rounding 不一 | 统一 `PositionReplay + stable_order + avg_cost_units`；holdings 域迁移，FIFO 回合域保留独立顺序（H9），见 §3.2 |
| C4 | 资产周末不写行，节假日按工作日写 | `exposure` 日期集合**镜像** `asset_daily`；`holding_daily` 只写非 blocked 日 |
| C5 | FIFO lot 成本与资产移动加权成本不同 | 持仓权重统一资产移动加权；FIFO 仅回合页 |
| C6 | 板块 `active_*` 缺基准必须 null | P0 只输出 `weight`（分母 `E_map`），不输出 active |
| C7 | 无 high/low | MFE/MAE 为收盘口径，文案写「区间最高/最低收盘」 |
| C8 | `/sectors/overview` 与资产重放来源不同 | 新 exposure 为 P1 权威；同日权益回归差异用 `SECTOR_ASSET_MISMATCH` 披露，不静默 |

## 3. 业务口径、公式、状态与边界

### 3.1 行粒度、日期集合与唯一键

| 表 | 粒度 | 唯一键 | 日期集合 |
|---|---|---|---|
| `review.holding_daily` | 用户 × 交易日 × 非零持仓 | `(user_id, trade_date, security_code)` | 仅 `asset_daily.status != 'blocked'` 的日期 |
| `review.portfolio_exposure_daily` | 用户 × 交易日 | `(user_id, trade_date)` | **镜像** `asset_daily` 全部日期（含 blocked） |
| `review.trade_position_snapshot` | 用户 × 交易 × 持仓口径版本 | `(user_id, trade_dedupe_key, holding_definition_version)` | 每笔交易，含 blocked 日（权重 null） |
| `review.trade_context` | 用户 × 交易 × 口径版本 × 场景 | `(user_id, trade_dedupe_key, definition_version, scenario_hash)` | 每笔交易 × 场景 |

约定：数量 s4、价格 s6、金额 s2、比率 s8，全 `BIGINT`；标的经 `canonical_code`；货基并入现金；零持仓不写 `holding_daily` 行。

### 3.2 唯一重放、稳定序与均价 helper（BLK-2）

- 新增 `stock_review/application/replay.py`：
  - `stable_order(trades) -> list[Trade]`：以资产 `_stable_order` 为 **holdings/成本域**唯一口径（`trade_date, line_no NULLS FIRST, side=missing 优先, 买类优先于卖, id`），资产/NAV/`holdings_at` 迁移到该函数。
  - `avg_cost_units(cost_units, qty_units) -> int | None`：`cost_units * 1e8 // qty_units`（与回合洞察 `avg_cost_before` 同口径，floor），全仓唯一。
  - `PositionReplay`：逐笔推演 `qty_before/after`、`cost_before/after`、`avg_cost_before/after`、`streak_start_date`、`streak_first_buy_net`；公司行动按数量事件处理。
- **域边界（H9）**：FIFO 回合/回合旗标仍用 `insights._trade_order_key`（同日按 `line_no`），只服务回合语义，**不得**用于持仓/成本/上下文；holdings/成本域只认 `stable_order`。不新增第三套顺序。
- **资产重放是唯一持仓事实源**：`build_assets` 的 `compute_daily_valuations` 在一次循环内同时产出：
  1. `asset_daily` 行；
  2. `holding_daily`（非 blocked 日）；
  3. `exposure`（镜像日期）；
  4. `trade_position_snapshot`（逐笔 before/after）。
- `trade_context` 构建只消费上述快照，**禁止**再写一套持仓/成本重放。
- `trade_position_snapshot` 行域写死：`side in (buy,sell)` 且 `quantity_units>0` 且 `is_corporate_action=false` 且 `classify_symbol in (stock,fund)`；`trade_context` 只对这些行生成（M4/minor 3）；bond/other 不生成上下文，读取时特征全 null 且不产生证据。
- `nav.py`、`portfolio.holdings_at` 迁移到 `stable_order/avg_cost_units`；`insights._position_states` 与 `trade_flags` 的 `_position_states` 合并为一份共享实现（回合域顺序），仅服务回合旗标，禁止用于持仓/上下文；NAV `_holding_delta/_is_cash_anchor/_valued_position_units/_total_market_value` 委托共享实现（M7）。

### 3.3 持仓公式（H1）

| 字段 | 公式/来源 |
|---|---|
| `quantity_units` | `PositionReplay` 当日收盘后数量（超卖截断 0） |
| `cost_units` | 移动加权剩余成本；`buy/rights/new_stock` 加 `-amount`，`sell` 按比例结转 |
| `avg_cost_units` | `avg_cost_units(cost, qty)`（s6，floor） |
| `market_value_units` | `valued_position_units`（行情/成本/新股兜底） |
| `unrealized_pnl_units` | `mv - cost` |
| `weight_mv_total_units` | `mv / total_assets`（s8） |
| `weight_cost_total_units` | `cost / total_assets`（s8，H1 补列） |
| `weight_mv_equity_units` | 仅 stock：`mv / E_mv`；非 stock/`E_mv=0` → null |
| `weight_cost_equity_units` | 仅 stock：`cost / E_cost`；非 stock/`E_cost=0` → null |
| `weight_industry_units` | 仅已映射 stock：`mv / E_map`；否则 null |

四个权重列口径不同：`*_total` 分母总资产、`*_equity` 分母股票市值/成本；**不可相加**，API 字段名与文案必须区分。

### 3.4 组合暴露公式（MAJ-2/MAJ-15）

- `asset_daily` 是金额**主数据**；`exposure` 的 5 个金额列 `cash_units/holding_market_value_units/total_assets_units/holding_cost_units/unrealized_pnl_units` 是同事务副本，并写 `asset_daily_id`；`equity_market_value_units/equity_cost_units/non_stock_market_value_units/mapped_market_value_units/unclassified_market_value_units` 是派生列，不声明为副本。A1 逐日全量断言 5 个副本。
- `holding_market_value` = 全部持仓市值；`equity_market_value` = `classify_symbol==stock` 的市值；`non_stock_market_value` = `holding - equity`（ETF/LOF/REITs/债券/其他）。
- `equity_cost` = stock 成本；`mapped_market_value` = 有 `industry_code` 的 stock 市值；`unclassified = equity - mapped`。
- `coverage_units = mapped / equity`（equity=0 → null）；状态直接 `coverage_status(coverage)`；`insufficient` 不抑制已有 `E_map` 的行业权重（与 `/sectors` 对齐）。
- `equity_ratio = equity / total_assets`；`position_ratio = holding_mv / total_assets`；`cash_ratio = cash / total_assets`。
- `hhi_total` 权重含现金（与 `behavior.hhi` 同义）；`hhi_equity` 仅 stock、分母 `E_mv`；`top1/top3` 同时给 `_total` 与 `_equity`。
- `holding_count`（全部非零）、`equity_holding_count`、`classified_holding_count`。
- **`E_mv/equity` 只含 stock**；ETF 是否计入的答案固定为「不计入」，进 `non_stock`，行业不映射。

### 3.5 行业口径、PIT 与缺失码（BLK-4/MAJ-1/H2）

- 只用 `taxonomy='industry'`；概念 P0 不落库。
- `sector_as_of` = `market.sector_sync_state.as_of`；PIT 依据另存 `industry_effective_from`（命中区间的 `effective_from`）。
- `industry_status`：
  - `pit`：`effective_from <= trade_date < effective_to`，正常；
  - `not_covered`：无命中且历史下界晚于交易日 → null + `SECTOR_HISTORY_NOT_COVERED`；
  - `missing`：目录/数据集存在但该证券无行业行 → `SECTOR_SYMBOL_NOT_MAPPED`；数据集整体缺失 → `SECTOR_DATA_MISSING`；
  - `not_applicable`：非 stock（ETF/基金/债券）。
- 默认 **fail-closed**：历史未覆盖不给行业，禁止用同步日快照回填历史；P0 不提供行业 lookahead。
- 覆盖率状态复用 `coverage_status`（0.95/0.90），**不新增 0.50 分界**；`E_map>0` 时即使 `insufficient` 也输出行业权重（与 `/sectors` 对齐），**不抑制权重**；仅 `E_map=0` 时行业字段 null。
- `coverage_status` 是**组合级**覆盖率状态；`industry_status` 是**持仓行级** PIT 状态，二者不可混用。
- 码边界：`SECTOR_DATA_MISSING`=目录/成分数据集整体缺失；`SECTOR_MEMBERSHIP_MISSING`=组合级存在未映射（`/sectors` 语义）；`SECTOR_SYMBOL_NOT_MAPPED`=行级该证券无行业行；`SECTOR_HISTORY_NOT_COVERED`=交易日早于最早快照。
- 行业相关新增码仅：`SECTOR_SYMBOL_NOT_MAPPED`、`HOLDINGS_NOT_BUILT`、`HOLDINGS_STALE`、`HOLDINGS_BASE_NOT_READY`；其余复用既有码。
- 行业只做 fail-closed，不新增配置键、不新增对外板块读路径。

### 3.6 入场特征（side=buy）

统一规则：窗口是「该股前 N 个 bar」，不是日历 N 日；窗口内任一 `is_corporate_action` → **所有窗口特征** null + `CORPORATE_ACTION`；单日绝对收益 >25% 且无已知 action → null + `PRICE_JUMP_REVIEW`。`days_to_stop/days_to_target/first_hit` 与 `mfe/mae` 同受此规则约束，不得在除权窗口内计算触发日。

| 特征 | 公式 | 缺失/边界 |
|---|---|---|
| `ret_5d_pre` | `close(T-1)/close(T-6)-1` | bar 不足 → `INSUFFICIENT_HISTORY`；公司行动 → `CORPORATE_ACTION` |
| `ret_20d_pre` | `close(T-1)/close(T-21)-1` | 同上 |
| `up_streak_pre` | 从 T-1 往前连续 `daily_return>0` 的 bar 数，上限 20 | 无日历/bar → null + `NO_CALENDAR/NO_BAR` |
| `dist_high_20` | `entry_net / max(close[T-20..T-1]) - 1` | 正=高于前 20 bar 最高收盘；不足 → null |
| `dist_high_60` | 同上，窗口 60 | 不足 → null |
| `position_before/after` | 快照逐笔 qty | 无快照 → null + `HOLDINGS_NOT_BUILT` |
| `weight_*_before` | 见 §3.8 | blocked → null；无行 → `HOLDINGS_NOT_BUILT`；stale 可用+code |
| `weight_*_after` | T 日 exposure 回填的 snapshot；T blocked → null | 清仓后无 holding 行 → 0 |
| `industry_weight_before/after` | 同上，行业口径 | 未映射 → null |
| `fee_bps` | `(commission+stamp+other)/amount × 10000` | 费用全 0 按 0（与 `perf.fee` 一致） |
| `mfe_pct`/`mae_pct` | 买入侧：`(trade_date, min(平仓日, trade_date+horizon)]` 收盘极值 / `entry_net - 1` | 与退出侧同列；公司行动 → `CORPORATE_ACTION` |
| `mfe_day_index`/`mae_day_index` | 相对 `measure_start` 的 bar 序号 | 与退出侧同列 |
| `days_to_stop`/`days_to_target` | 买入侧从交易日按场景阈值起算 | 与退出侧同列；`days_to_target` 独立 |
| `post_buy_5/10/20` | 对应 horizon=5/10/20 行的 `ret_b2_units`（含费净收益） | 按 horizon 独立留值；基准超额另取 `ret_b3_units` |

### 3.7 入场/退出共用特征与前瞻留值

- `measure_start`：买入侧=交易日；卖出侧=当前持仓 streak 首买日（由 `PositionReplay` 逐笔记录，不调用 `current_streak_first_buys`）。
- `measure_end`：买入侧=`min(平仓日, 买入日+horizon)`；卖出侧=卖出日；未结束按 `data_as_of` 截断并标 `pending`。
- `entry_net_price`：买入侧=该笔买入含费净价；卖出侧=**streak 首笔买入**含费净价。
- `avg_cost_before`：交易前移动加权均价，另存；多笔加仓与部分卖出均覆盖整段 streak，规则可自选 entry_net 或 avg_cost。
- 买入/卖出共用 `mfe/mae`、`days_to_stop/target`、`first_hit` 列；按 `side` 区分口径，不新增第二套列。

| 特征 | 公式 | 缺失/边界 |
|---|---|---|
| `ret_vs_cost` | `net_sell/avg_cost_before - 1` | 无成本/未知 → `NO_COST_BASIS`；`avg_cost=0` → `ZERO_COST_BASIS`（与旗标 v1.4 的「0 成本有效」是不同语义） |
| `holding_trading_days` | streak_start → 卖出日的真实交易日数 | 无日历 → null |
| `mfe_pct`/`mae_pct` | `(max/min close in (start,end]) / entry_net - 1` | 公司行动 → `CORPORATE_ACTION`；异常跳跃 → `PRICE_JUMP_REVIEW` |
| `mfe_day_index`/`mae_day_index` | 极值日相对 start 的 bar 序号 | 同上 |
| `days_to_stop` | 首个 `close <= entry_net*(1-stop)` 的 bar 序号 | 未触发 → null；视界未走完 → `PENDING`；公司行动/异常跳跃 → null + 码 |
| `days_to_target` | 首个 `close >= entry_net*(1+target)` 的 bar 序号 | **独立计算，不受 first_hit 影响**；公司行动/异常跳跃 → null + 码 |
| `first_hit` | `stop/target/both_same_day/neither/pending/no_bar` | 同日双触发保守 `both_same_day`；公司行动/异常跳跃 → null + 码 |
| `post_sell_5/10/20` | 对应 horizon 行的 `ret_b2_units` | 按 horizon 独立；horizon 5/10 可用即留值 |
| `max_close_20` | horizon=20 行的 `max_close_units` | 不重复计算 |

`forward_status` JSONB 逐 horizon 记 `ok/pending/corporate_action/no_bar/...`，键为字符串 `"5"/"10"/"20"`；某 horizon 非 ok 只置该 horizon 为 null，**不整行置空**（MAJ-6）。

### 3.8 `weight_before/after` 语义（BLK-8）

| 场景 | `weight_before` | `weight_after` |
|---|---|---|
| 当日 T，T-1 及之前有 exposure 且最近一条 `status in (ok,degraded)`；build.state=stale 时仍用旧行 | 用该行权重；stale → 附 `HOLDINGS_STALE` | 用 T 日 exposure 回填的 snapshot 权重；build stale 同理 |
| 最近一条 exposure `status=blocked` | **null** | T 日 blocked → null |
| 无任何 exposure 行 | null + `HOLDINGS_NOT_BUILT` | 同左 |
| exposure `status in (ok,degraded)`（或 build stale 但旧行存在）且该标的无 holding 行 | 0（无持仓） | 0（已清仓） |
| 非 stock | 权益/行业权重 null | 同左 |
| stock 未映射行业 | 权益权重可用，行业权重 null | 同左 |

- `weight_before` 取「≤T-1 最近一条 exposure 行」，不跳过 blocked 去找更早 ok 行。
- 同一天多笔交易共享同一 `weight_before`（T-1 收盘）；`weight_after` 用该笔成交后数量 × T 日收盘统一估值；最后一笔后仍有持仓时等于 `holding_daily` 行，清仓则为 0。
- 交易日 T 的 exposure 行存在但 `status=blocked`：所有金额/权重 API 输出 null；`trade_position_snapshot` 仍保留 qty/cost。

### 3.9 状态优先级与 `missing[]`（MAJ-4/M1）

- `holding_daily.status`：`ok/degraded`（blocked 日不写行）。
- `exposure.status`：`ok/degraded/blocked`；DB blocked 数值列 0，API 转 null；stale 不落库，由 build 块/读路径派生。
- `trade_position_snapshot.status`：`ok/blocked/orphan`；blocked 日 qty/cost 可用，权重 null；orphan 为软删/撤销。
- `holdings_status`（build state）：`missing/ok/degraded/blocked`；stale 只在读路径派生，不落库。
- `trade_context.status` 优先级：`orphan`（软删/撤销）> `blocked`（快照缺失/blocked）> `insufficient`（核心字段缺失）> `degraded`（辅助字段缺失或 stale，含 `HOLDINGS_STALE`）> `ok`；软删置 `orphan`，恢复时重算并翻转回 `ok/degraded`。
- 每个特征在 `feature_status` 有独立状态；`missing` 统一为 `{field, code}` 数组，不使用单字符串。
- 缺失码：`HOLDINGS_NOT_BUILT`、`HOLDINGS_STALE`、`HOLDING_VALUATION_BLOCKED`、`SECTOR_MEMBERSHIP_MISSING`、`SECTOR_SYMBOL_NOT_MAPPED`、`SECTOR_HISTORY_NOT_COVERED`、`SECTOR_DATA_MISSING`、`SECTOR_ASSET_MISMATCH`、`STALE_QUOTE`、`INSUFFICIENT_HISTORY`、`NO_CALENDAR`、`NO_BAR`、`CORPORATE_ACTION`、`PRICE_JUMP_REVIEW`、`FORWARD_PENDING`、`NO_COST_BASIS`、`ZERO_COST_BASIS`。

### 3.10 版本、`data_as_of` 与场景（H3）

- `definition_version="1.0"`；分母/方向/样本变化 MAJOR，窗口/精度 MINOR。
- `holding_daily/exposure`：`data_as_of` = 行情覆盖日；`sector_as_of` 单独；`holdings_built_through` 来自 `asset_build_state`。
- `holdings_definition_version` = 持仓/上下文公式版本 + 资产会计版本（格式 `1.1|2.9`，前为 holding 公式、后为 `asset_build_state.definition_version`）；资产版本变更必须 bump。清仓卖出行保留本段 streak 首买日/首买净价（2026-12-22 修复前为 null）。
- `asset_definition_version` 不新增 state 列：读取既有 `asset_build_state.definition_version`，写入 snapshot/context。
- `trade_context` 失效键：`trade_version + holding_definition_version + asset_definition_version + holdings_built_through + data_as_of + sector_as_of + bars_fingerprint + forward_definition_version + scenario_hash`。
- 场景：`scenario_code=reference_v1`、`scenario_source=default`、`stop=-5%`、`target=+10%`、`horizon_bars=60`；P1 仅 `scenario_source=user` 的显式场景参与规则。

## 4. 架构边界与数据流

### 4.1 唯一写入者与单飞（BLK-7/MAJ-10/MAJ-11）

- **唯一持仓/金额事实写入者 = `build_assets`**（API-082）及其内部调用（API-083 `rebuild_period` 的 assets 阶段）。四表同事务写入；`refresh_holdings_sector` 只更新行业派生列，不写持仓/金额。
- 单飞不使用 job 部分唯一索引嵌套；API-082、API-083 的 assets 阶段、API-134 统一使用 PostgreSQL 事务级 advisory lock：`pg_try_advisory_xact_lock(hashtextextended(:user_id::text || ':assets', 0))`。
- 同 kind（build_assets）冲突由 job 部分唯一索引在入队时返回 409；跨 kind（083 `rebuild_period` vs 082/134 `build_assets`）运行期拿不到 advisory lock 时，**不能让 HTTP 409**，任务以可重试错误失败并暴露 `JOB_ALREADY_RUNNING` 原因；083 入队前检查持久 build state/活跃 build_assets job，命中则直接 409。
- 回填：`POST /assets/build` `mode=full`（API-082）；不新增 full 回填接口。
- 取消 `build_holdings` 独立写入者，仅保留 `refresh_holdings_sector(scope=sector)`：做行业列与行业聚合 UPDATE，共用 `{user}:assets` 锁，不重放交易；只更新 `sector_as_of/holdings_status`，不改 `holdings_built_through` 与行数。
- 状态合并进 `review.asset_build_state`，删除第二水位线（H7）。

### 4.2 数据流

```
ledger.trade ─┐
market.daily_bar ─┼─> build_assets 唯一重放 ─> asset_daily
                  │        ├─> holding_daily（非 blocked 非零）
                  │        ├─> portfolio_exposure_daily（镜像日期，含 blocked）
                  │        └─> trade_position_snapshot（逐笔 before/after）
market.sector_sync_state/sector_member ──> 行业时间轴（预加载、内存 bisect）─┘
trade_position_snapshot + market.daily_bar + trade_forward_return
    ─> build_trade_context ─> trade_context
holding_daily + exposure + trade_context + 规则（P1）─> strategy_eval_result（P1）
```

- `trade_context` **依赖** `trade_position_snapshot`（含 blocked 日的 qty/cost、权重 null）与 `trade_forward_return`；不自行重放持仓。这样 BLK-1 的依赖矛盾关闭。
- `trade_context` 独立单飞 `{user}:trade_context`；不阻塞资产读；资产快照 stale 时仍用旧 exposure/holding 行并附 `HOLDINGS_STALE`，**无行**才 null + `HOLDINGS_NOT_BUILT`。

### 4.3 分层与模块

| 层 | 内容 | 约束 |
|---|---|---|
| `stock_contracts` | `features.py`：`FeatureSpec` + `FEATURES`（含 `lookahead/available_at`） | 无 I/O；语义单一来源 |
| `stock_core` | `holdings/weights.py`、`features/context.py` | 纯公式；零 wall-clock；无 float |
| `stock_review.application` | `replay.py`（唯一重放/均价/稳定序/合并后的 `position_states`/NAV helper）、`valuation.position_values`、`holdings.py`、`trade_context.py` | 事务由调用方持有 |
| `stock_review.repositories` | `holdings.py`、`trade_context.py` | 显式 `user_id`；区间删除/批量插入 |
| `stock_api` | API-131~136 | 只读 + 触发；边界定点串 |
| `stock_worker` | `build_assets` 扩展、`build_trade_context`、`refresh_holdings_sector` | 单飞/租户事务 |

`build_assets` 的 `compute_daily_valuations` 只增加纯计算输出（持仓/暴露/快照），不新增 I/O；行业映射在调用方预加载。

## 5. API / DB / 前端契约差异

### 5.1 迁移与状态

| 迁移 | 内容 |
|---|---|
| `0033_holding_daily` | 新建 `holding_daily`、`portfolio_exposure_daily`、`trade_position_snapshot`；`asset_build_state` 增 H7 列；三表 RLS；`schema_version=0033`；downgrade 恢复 `schema_version=0032` |
| `0034_trade_context` | 新建 `trade_context`；RLS；`schema_version=0034` |

`asset_build_state` 新增（H7）：

`holdings_definition_version TEXT`、`holdings_built_through DATE`、`holdings_status TEXT`、`holdings_status_reason TEXT`、`sector_as_of DATE`、`holding_rows_count INTEGER`、`exposure_rows_count INTEGER`、`snapshot_rows_count INTEGER`。

> 资产会计版本复用既有 `asset_build_state.definition_version`，不新增 `asset_definition_version` 列；snapshot/context 自己保存复制值。

`holdings_status` 枚举：`missing/ok/degraded/blocked`（stale 不落库，由读路径派生）；`holding_daily.status` 为 `ok/degraded`（blocked 日无行）；`trade_position_snapshot.status`/`trade_context.status` 另含 `orphan`（软删/撤销）。

写入顺序固定：`asset_daily → holding_daily → exposure → snapshot → state`，全部同一事务；state CAS 使用原 `version`。

完整列清单见附录 A。

### 5.2 API

| ID | 方法与路径 | operationId | 说明 |
|---|---|---|---|
| API-131 | `GET /holdings/daily` | `listHoldingDaily` | 日期闭区间/证券/行业/状态；**exposure 驱动 LEFT JOIN holding**，按日返回 `exposure_status`；游标；`items/build/missing`；不返回 count |
| API-132 | `GET /portfolio/exposure` | `listPortfolioExposure` | `from/to` 默认最近 1 年；1 行/日；金额为 asset 副本 |
| API-133 | `GET /holdings/build-state` | `getHoldingBuildState` | 读 `asset_build_state` H7 列；`state/holdings_status/exposure_status/last_*/sector_as_of/rows_count` |
| API-134 | `POST /holdings/rebuild` | `rebuildHoldings` | **仅 `scope=sector`**；创建 job `kind=build_assets`、`scope_key={user}:assets`、`params={scope:sector}`；**202 + `Location: /api/v1/jobs/{id}`**；`Idempotency-Key`；advisory lock |
| API-135 | `GET /trades/{trade_id}/context` | `getTradeContext` | 单笔上下文 + 场景 + `feature_status/missing` |
| API-136 | `GET /trade-contexts` | `listTradeContexts` | 期间/证券/方向过滤 |
| API-137 | `GET /features` | `listFeatures` | P1 特征目录（含 lookahead） |

- 回填统一走 API-082 `mode=full`；API-134 不再接受 `mode`/全量。
- API-083 `rebuild_period` 的 assets 阶段获取同一 advisory lock（`{user}:assets`），job `kind=rebuild_period` 不变；`job.result` 增 `holdings/exposure/snapshot` 摘要；不创建第二个 `build_assets` job。
- API-131 的 `missing[]` 来自 `build` 块（`asset_build_state`），不从 `holding_daily` 行推断；`holding_daily` 无 `missing` 列。
- 未构建读：200 + `build.state=missing` + `missing[]=HOLDINGS_NOT_BUILT`；409 仅用于 POST 前置不满足（`HOLDINGS_BASE_NOT_READY`）、同 kind 入队冲突或 083 入队前检测到活跃 build_assets；跨 kind 运行期冲突为可重试任务失败，不伪装 409。
- 游标损坏 → **400 `INVALID_CURSOR`**（不是 422）。
- 其他：VM 非法 → 422 `VALIDATION_ERROR`；跨账号/不存在 404 `NOT_FOUND`；admin → 403 `ADMIN_CANNOT_READ_TRADES`。
- 契约先行动作：Catalog §1/§3/§6 → `api-snapshot` → `api-check` → `sdk`。

### 5.3 响应约定

- 金额 2 位、价格 6 位、比率 8 位、百分比 2 位、天数 2 位；blocked/不足 null。
- 读取语义：以 `portfolio_exposure_daily` 为日期驱动，LEFT JOIN `holding_daily`；无 holding 行且 `exposure_status in (ok,degraded)` → 当日无持仓；`exposure_status=blocked` → 金额 null；build 全局 state=stale → 旧行 + `HOLDINGS_STALE`；无 exposure 行 → 未构建 + `HOLDINGS_NOT_BUILT`。
- `build` 块只保留全局 `state/holdings_status/sector_as_of/last_*`；逐日状态只放 item 的 `exposure_status`，避免区间内 blocked 日被误判为无持仓。
- 区间内资产日历无行视为非交易日，不生成 item；资产日历有行但 exposure 缺失才判未构建。
- 列表 `has_more` 用 `limit+1`；不返回 count；单页 ≤3 SQL（exposure 驱动 LEFT JOIN + build 全局 state + 汇总）。
- API-132 默认近 1 年（H6），上限 5 年，超限 422。

### 5.4 证据链契约（P0 提供，P1 消费）

| 证据类型 | 稳定键 | 可引用字段 | 深链 |
|---|---|---|---|
| `holding` | `holding_daily.id` | 日期、证券、qty/cost/mv/weight_mv_*/weight_cost_*/industry | `GET /holdings/daily?date=&security=` |
| `exposure` | `portfolio_exposure_daily.id` | 现金/仓位、HHI、行业覆盖、status | `GET /portfolio/exposure?from=&to=` |
| `position_snapshot` | `trade_position_snapshot.id` | 逐笔 before/after、streak | `GET /trades/{trade_id}/context` |
| `trade_context` | `trade_context.id` | 入场/退出特征、场景、feature_status | `GET /trades/{trade_id}/context` |
| `trade`/`round`/`flag`/`forward`/`metric` | 既有主键 | 既有字段 | 既有端点 |

单条证据 JSON：`type, id, date, label, value_units, unit, value_display, status, api_path, definition_version, data_as_of`。

约束：

1. 存快照值，不只外键；源行重建后历史评估仍可解释。
2. `evidence_summary` 存 `count/first/last/min/max`；`evidence_items[]` 最多 20；全量走 P1 证据端点。
3. `inputs_hash = hash(strategy_version_hash, rules_hash, holding_definition_version, holdings_built_through, data_as_of, sector_as_of, context_definition_version, context_bars_fingerprint, metric_definition_versions)`；同 hash 重跑同 verdict/证据键。
4. 任一证据缺失/非 ok → 该规则 `insufficient`，不补 0。
5. P1 表草图（不在 P0 迁移）：`strategy_eval_run(id,user_id,strategy_version_id,period,status,engine_version,rules_hash,inputs_hash,data_as_of,summary,started_at,finished_at)`；`strategy_eval_result(id,user_id,run_id,rule_id,verdict,measured_units,threshold_units,sample_n,evidence_summary,evidence_items,explanation_md,citations,computed_at)`。

### 5.5 性能与容量（MAJ-13）

- 构建 `O(交易日 × 平均持仓数)`；行业时间轴一次预加载，内存二分，禁止逐日查库。
- 写入批 2k~5k/批；四表同事务；失败整体回滚。
- 读：holding 单页 50 行；exposure 1 行/日；不返回 count；单页 ≤3 SQL（exposure 驱动 + build + 汇总）。
- 单用户 5 年 × 20 持仓约 2.5 万 holding + 1.25 千 exposure + 交易数 snapshot；P0 不分区；超过约 5,000 万行再按年分区（P2）。
- context 按失效键增量，不全量重算；读路径不联网/不补拉/不写库。

### 5.6 前端

P0 无前端改动；P1 暴露页只渲染后端 `*_pct/_display`，宽度用后端百分比串，不 `Number()/parseFloat`。

## 6. 权限、隔离、幂等、并发与审计

- **RLS**：四表全部 `tenant_isolation`（谓词同 `0029_report`）；无 allowlist；`gate_rls_coverage` 自动纳入。
- **隔离**：仓储显式 `user_id`；跨账号 404；`market.*` 公共缓存只读例外写 docstring。
- **幂等**：确定性主键；`delete_range + insert` 同事务；状态 CAS；重复构建 no-op 只更新 `last_*`。
- **并发**：唯一写入者 `build_assets`；API-082/083 assets 阶段/API-134 共用事务级 advisory lock `{user}:assets`；同 kind 冲突 409，跨 kind 运行期冲突为可重试任务失败（`JOB_ALREADY_RUNNING`）；083 入队前检查持久状态；context 单飞独立。
- **审计**：`holdings.sector_refresh`、`trade_context.rebuild`；不写金额明细。
- **读路径**：不写库、不联网、不补拉。

## 7. 测试用例设计

| 层 | 用例 | 期望 |
|---|---|---|
| core 单测（T-CS-02） | 权重/HHI/均价/稳定序；全现金/单票/多票/零市值 | 手算 1bp；core 100% 覆盖 |
| 特征单测（T-CS-08/09/10） | 前涨幅、连涨、距高点、MFE/MAE、stop/target、公司行动、异常跳跃 | null+码；G4/G5 通过 |
| application | 全量/重复/增量/版本升级；货基/转债/配股/超卖/缺行情 | A4/A5；逐位幂等 |
| PIT 行业 | 历史未覆盖、同步日回填 | 默认 null+`SECTOR_HISTORY_NOT_COVERED`；禁止回填；无 lookahead |
| 来源回归（MAJ-3） | 同日 `/sectors/overview` equity vs exposure equity；>200 持仓 | 差异时 `SECTOR_ASSET_MISMATCH` + `SECTOR_HOLDING_TRUNCATED`，不静默 |
| API | happy/空态/未构建/blocked/非法游标/跨账号/admin/PAT | 400/404/403/422 正确；无 count；≤3 SQL |
| 上下文 | 重导换 trade_id；bar/版本/场景变化；blocked 日权重 | 不丢上下文；失效重算；权重 null |
| 隔离 | A 读 B 四表 | 404 + RLS |
| 契约 | 131~136、错误码、OpenAPI、SDK | 12a/12b 门禁 |
| 金标 | G1~G6 | 1bp/0.01 元/0.01 天 |

## 8. 金标/手算向量（BLK-6）

金额单位=分（s2），比率 s8；权重期望值均为 s8 整数。

| 向量 | 数据 | 期望 |
|---|---|---|
| G1 权重 | 股票 A/B mv 600000/300000 分、成本 500000/200000 分，现金 100000 分 | `weight_mv_total=60000000/30000000`、`weight_cost_total=50000000/20000000`、`cash_ratio=10000000`、`weight_mv_equity=66666667/33333333`、`weight_cost_equity=71428571/28571429`、`hhi_total=46000000`、`hhi_equity=55555556`、`top1_mv_total=60000000` |
| G2a 行业不足 | A 映射 I1（mv 600000）、B 未映射（mv 300000）；`E_mv=900000`、`E_map=600000`；夹具=目录存在、B 无行业行 | `coverage=66666667`（insufficient）；I1 `weight=100000000`（分母 `E_map`）；`unclassified=300000`；B 行 `industry_status=missing` + `SECTOR_SYMBOL_NOT_MAPPED`；组合级不新增码 |
| G2b 行业降级 | A 映射 I1（mv 920000）、B 未映射（mv 80000）；`E_mv=1000000`、`E_map=920000` | `coverage=92000000`（degraded）；I1 `weight=100000000`（分母 `E_map`）；`unclassified=80000` |
| G3 blocked | A 有收盘、B 无收盘且非兜底 | exposure 行 `status=blocked`、DB 数值 0/API null；无 holding 行；`missing={field:"holding",code:"HOLDING_VALUATION_BLOCKED"}` |
| G4 入场 | 21 个 bar 的 close（T-21→T-1）：10.00, 12.50, 11.80, 11.60, 11.40, 11.20, 11.00, 10.80, 10.60, 10.40, 10.20, 10.00, 10.10, 10.20, 10.30, 11.40, 11.50, 11.60, 11.70, 11.80, 12.00；买入净价 12.20 | `ret_20d=+20000000`（12/10-1）、`ret_5d=+5263158`（12/11.4-1）、`up_streak_pre=9`（T-10→T-1 连续 9 个正 bar）、`dist_high_20=-2400000`（12.2/12.5-1）、`dist_high_60=null+INSUFFICIENT_HISTORY`；窗口定义=该股前 N 个 bar |
| G5 退出 | 买入净价 10.00；卖出前 avg_cost 9.80；卖出净价 10.80；持有期收盘 day1=9.40、day2=11.20、day3=10.80；stop=-5%（9.50）、target=+10%（11.00） | `ret_vs_cost=+10204082`（10.80/9.80-1）、`mae=-6000000`、`mfe=+12000000`、`days_to_stop=1`、`days_to_target=2`、`first_hit=stop`、`days_to_target` 不受 first_hit 影响 |
| G6 公司行动 | G4 窗口内某日 `bonus` | `ret_5d/20d_pre/dist_high_*/up_streak_pre/mfe/mae/days_to_stop/days_to_target/first_hit` 均 null + `CORPORATE_ACTION`；非窗口字段不受影响 |

独立 oracle：`backend/tests/golden/naive_holdings.py` 只 import 标准库，自然单位直算；禁止 import `stock_core/stock_review/stock_ledger`；期望值人工签署，不由生产回填。

## 9. 灰度、迁移、兼容、回滚与旧版本退出

- 迁移纯新增四表（0033 三表 + 0034 `trade_context`）并给 `asset_build_state` 加列；`asset_daily`/`round`/`nav` 不改。
- 回填：API-082 `mode=full` 一次；`trade_context` 全量一次。
- 兼容：四表写入失败只影响新功能，资产表仍可读；读端点返回 `build.state` + `missing[]`。
- 回滚：downgrade 删三表/`trade_context`、删 `asset_build_state` 新列、恢复 `schema_version=0032`；移除路由与 handler。
- 旧版本退出：`definition_version` 升级全量重建并清理旧行；不双写/双读。
- 软删/撤销：`trade_position_snapshot`/`trade_context` 置 `orphan`；恢复时按 `trade_dedupe_key` 重算并翻转回 `ok/degraded`，避免污染证据与统计。
- P1 依赖 P0 的稳定 ID 与 `inputs_hash`；P0 不建评估表。

## 10. 文档同步、HITL 决策、明确 SKIP

### 10.1 文档同步

根 `AGENTS.md`、`API-Catalog`、`DATABASE`、`DEV-PLAN`、`README`；P1 前端文档后置。

### 10.2 HITL 决策

| ID | 决策 | 结论 |
|---|---|---|
| H1 | 单票权重主口径 | 默认市值/总资产；补成本/总资产；四个权重列可区分、不可相加 |
| H2 | `sector_as_of` | `sector_sync_state.as_of`；PIT 依据 `industry_effective_from` |
| H3 | 止损/目标场景 | `reference_v1`，`scenario_source=default`；P1 仅 user 场景参与规则 |
| H4 | 卖出侧起点 | streak 首买日；`entry_net`=首买净价；`avg_cost_before` 另存；部分卖出覆盖整段 streak |
| H5 | 暴露表形态 | 独立表；asset 主数据；exposure 金额副本 + `asset_daily_id`；A1 全量；状态并入 asset_build_state |
| H6 | 未构建读 | 200 + `build.state=missing`；409 仅 POST 前置/同 kind 冲突/083 入队前检测；API-132 默认近 1 年 |
| H7 | 第二水位线 | 删除；`asset_build_state` 增 H7 列，固定写入顺序与 CAS |
| H8 | 历史行业 lookahead | **v1.3 撤回**：P0 不提供 lookahead/配置键/码；只保留 fail-closed |
| H9 | 两套顺序 | holdings/成本域统一 `stable_order`；FIFO 回合域保留独立顺序，只服务回合旗标，不用于持仓/上下文 |

### 10.3 明确 SKIP

- 盘中 MFE/MAE、分钟线、盘口、成交量/市值/龙头：无数据源，不做近似。
- 概念暴露加总、Brinson、跨用户对比、盘前计划、自动买卖建议：P2/不做。
- Live 板块历史覆盖不足/演示行情稀疏：按缺失码降级，不伪造。

## 附录 A：完整列清单（列名 / scale / nullable / 来源公式）

> 表中 `/` 表示**多个独立列**，斜杠两侧即完整列名（如 `side` 与 `trade_date`），不是单列；实现时逐列建表。

### A.1 `review.holding_daily`

| 列 | 类型/scale | nullable | 来源/公式 |
|---|---|---|---|
| `id` | text PK | no | `hld_`+sha256(user\|date\|code)[:32] |
| `user_id` | uuid | no | 租户 |
| `trade_date` | date | no | 资产重放日 |
| `security_code` | text | no | canonical code |
| `security_name` | text | no | 最近名称 |
| `asset_class` | text | no | `classify_symbol`：stock/fund/bond/other |
| `quantity_units` | bigint s4 | no | PositionReplay 收盘后 |
| `cost_units` | bigint s2 | no | 移动加权剩余成本 |
| `avg_cost_units` | bigint s6 | no | `avg_cost_units(cost,qty)` floor |
| `close_price_units` | bigint s6 | yes | 收盘；成本兜底为 null |
| `market_value_units` | bigint s2 | no | `valued_position_units` |
| `unrealized_pnl_units` | bigint s2 | no | `mv-cost` |
| `weight_mv_total_units` | bigint s8 | yes | `mv/total_assets` |
| `weight_cost_total_units` | bigint s8 | yes | `cost/total_assets` |
| `weight_mv_equity_units` | bigint s8 | yes | stock：`mv/E_mv` |
| `weight_cost_equity_units` | bigint s8 | yes | stock：`cost/E_cost` |
| `weight_industry_units` | bigint s8 | yes | 已映射 stock：`mv/E_map` |
| `industry_code` | text | yes | PIT 行业代码 |
| `industry_name` | text | yes | 行业名 |
| `industry_status` | text | no | pit/not_covered/missing/not_applicable |
| `industry_effective_from` | date | yes | 命中区间起日 |
| `classification_version` | text | yes | THS 等 |
| `sector_as_of` | date | yes | `sector_sync_state.as_of` |
| `valuation_basis` | text | no | market/cost/new_stock_cost |
| `status` | text | no | ok/degraded |
| `status_reason` | text | yes | 降级原因 |
| `definition_version` | text | no | 1.0 |
| `rebuilt_at` | timestamptz | no | clock.now |
| `created_at/updated_at` | timestamptz | no | DB 默认 |

`holding_daily` 无 `missing` 列；API-131 的 `missing[]` 来自 `asset_build_state` 的 `build` 块，不从持仓行推断。

### A.2 `review.portfolio_exposure_daily`

| 列 | 类型/scale | nullable | 来源/公式 |
|---|---|---|---|
| `id` | text PK | no | `pex_`+sha256(user\|date)[:32] |
| `user_id` | uuid | no | 租户 |
| `trade_date` | date | no | 镜像 asset 日期 |
| `asset_daily_id` | text | no | 同日 `asset_daily.id` |
| `cash_units` | bigint s2 | no | asset 副本（含货基） |
| `holding_market_value_units` | bigint s2 | no | asset 副本 |
| `total_assets_units` | bigint s2 | no | asset 副本 |
| `holding_cost_units` | bigint s2 | no | asset 副本 |
| `unrealized_pnl_units` | bigint s2 | no | asset 副本 |
| `equity_market_value_units` | bigint s2 | no | stock 市值 |
| `equity_cost_units` | bigint s2 | no | stock 成本 |
| `non_stock_market_value_units` | bigint s2 | no | holding-equity |
| `mapped_market_value_units` | bigint s2 | no | 已映射 stock 市值 |
| `unclassified_market_value_units` | bigint s2 | no | equity-mapped |
| `coverage_units` | bigint s8 | yes | mapped/equity；equity=0 null |
| `equity_ratio_units` | bigint s8 | yes | equity/total |
| `position_ratio_units` | bigint s8 | yes | holding/total |
| `cash_ratio_units` | bigint s8 | yes | cash/total |
| `holding_count` | int | no | 非零持仓数 |
| `equity_holding_count` | int | no | stock 数 |
| `classified_holding_count` | int | no | 有行业 stock 数 |
| `top1_mv_total_units` | bigint s8 | yes | 最大单票/总资产 |
| `top3_mv_total_units` | bigint s8 | yes | 前三/总资产 |
| `top1_mv_equity_units` | bigint s8 | yes | 最大单票/E_mv |
| `top3_mv_equity_units` | bigint s8 | yes | 前三/E_mv |
| `hhi_total_units` | bigint s8 | yes | Σ(w含现金)² |
| `hhi_equity_units` | bigint s8 | yes | Σ(w_stock)² |
| `industry_count` | int | no | 行业数 |
| `industry_top1_units` | bigint s8 | yes | 最大行业/E_map |
| `industry_hhi_units` | bigint s8 | yes | Σ(行业权重)² |
| `status` | text | no | ok/degraded/blocked |
| `status_reason` | text | yes | 原因 |
| `missing` | jsonb | no | `[{field,code}]` |
| `data_as_of` | date | yes | 行情覆盖日 |
| `sector_as_of` | date | yes | 同步状态 |
| `definition_version` | text | no | 1.0 |
| `rebuilt_at` | timestamptz | no | clock.now |
| `created_at/updated_at` | timestamptz | no | DB 默认 |

### A.3 `review.trade_position_snapshot`

> 行域：仅 `side in (buy,sell)`、成交数量>0、非公司行动、`classify_symbol in (stock,fund)`；bond/other 不生成快照/上下文。

| 列 | 类型/scale | nullable | 来源/公式 |
|---|---|---|---|
| `id` | text PK | no | `tps_`+sha256(user\|dedupe\|holding_ver)[:32] |
| `user_id` | uuid | no | 租户 |
| `trade_dedupe_key` | text | no | 稳定逻辑键 |
| `trade_id` | text | no | 当前 trade id |
| `trade_version` | int | no | trade.version |
| `trade_date` | date | no | 流水日 |
| `side` | text | no | buy/sell |
| `security_code` | text | no | canonical |
| `quantity_before_units` | bigint s4 | no | 成交前 |
| `quantity_after_units` | bigint s4 | no | 成交后 |
| `cost_before_units` | bigint s2 | no | 成交前成本 |
| `cost_after_units` | bigint s2 | no | 成交后成本 |
| `avg_cost_before_units` | bigint s6 | yes | helper floor |
| `avg_cost_after_units` | bigint s6 | yes | helper floor |
| `weight_mv_total_before_units` | bigint s8 | yes | §3.8 |
| `weight_mv_total_after_units` | bigint s8 | yes | §3.8 |
| `weight_cost_total_before_units` | bigint s8 | yes | §3.8 |
| `weight_cost_total_after_units` | bigint s8 | yes | §3.8 |
| `weight_mv_equity_before_units` | bigint s8 | yes | §3.8 |
| `weight_mv_equity_after_units` | bigint s8 | yes | §3.8 |
| `weight_cost_equity_before_units` | bigint s8 | yes | §3.8 |
| `weight_cost_equity_after_units` | bigint s8 | yes | §3.8 |
| `industry_weight_before_units` | bigint s8 | yes | §3.8 |
| `industry_weight_after_units` | bigint s8 | yes | §3.8 |
| `industry_status_before` | text | no | §3.5 |
| `industry_status_after` | text | no | §3.5 |
| `streak_start_date` | date | yes | 持仓 0→正 |
| `streak_first_buy_net_units` | bigint s6 | yes | 首买净价 |
| `status` | text | no | ok/blocked/orphan |
| `missing` | jsonb | no | `[{field,code}]` |
| `holding_definition_version` | text | no | `1.0\|2.9`（holding\|asset） |
| `asset_definition_version` | text | no | 复制 `asset_build_state.definition_version` |
| `holdings_built_through` | date | no | 状态快照 |
| `data_as_of` | date | yes | 行情覆盖 |
| `sector_as_of` | date | yes | 同步状态 |
| `rebuilt_at` | timestamptz | no | clock.now |
| `created_at/updated_at` | timestamptz | no | DB 默认 |

### A.4 `review.trade_context`

> 行域：只对上述 snapshot 的 stock/fund 行生成；bond/other 不生成上下文，读取特征全 null 且不产生证据。

| 列 | 类型/scale | nullable | 来源/公式 |
|---|---|---|---|
| `id` | text PK | no | `tcx_`+sha256(...)[:32] |
| `user_id` | uuid | no | 租户 |
| `trade_dedupe_key` | text | no | 稳定键 |
| `trade_id` | text | no | 当前 id |
| `trade_version` | int | no | snapshot |
| `side` / `trade_date` / `security_code` / `security_name` | text/date | no | 流水 |
| `definition_version` | text | no | 1.0 |
| `asset_definition_version` | text | no | 资产会计版本 |
| `scenario_code` | text | no | `reference_v1` |
| `scenario_source` | text | no | default/user |
| `scenario_hash` | text | no | 规范化 JSON hash |
| `stop_pct_bps` / `target_pct_bps` / `horizon_bars` | int | no | 500/1000/60 |
| `measure_start_date` / `measure_end_date` | date | yes | §3.7 |
| `entry_net_price_units` | bigint s6 | yes | 买/streak 首买净价 |
| `avg_cost_before_units` | bigint s6 | yes | snapshot |
| `position_before_units` / `position_after_units` | bigint s4 | yes | snapshot |
| `weight_mv_total_before_units` | bigint s8 | yes | snapshot |
| `weight_mv_total_after_units` | bigint s8 | yes | snapshot |
| `weight_cost_total_before_units` | bigint s8 | yes | snapshot |
| `weight_cost_total_after_units` | bigint s8 | yes | snapshot |
| `weight_mv_equity_before_units` | bigint s8 | yes | snapshot |
| `weight_mv_equity_after_units` | bigint s8 | yes | snapshot |
| `weight_cost_equity_before_units` | bigint s8 | yes | snapshot |
| `weight_cost_equity_after_units` | bigint s8 | yes | snapshot |
| `industry_weight_before_units` | bigint s8 | yes | snapshot |
| `industry_weight_after_units` | bigint s8 | yes | snapshot |
| `industry_status_before` / `industry_status_after` | text | no | §3.5 |
| `ret_5d_pre_units` / `ret_20d_pre_units` | bigint s8 | yes | §3.6 |
| `up_streak_pre` | int | yes | §3.6 |
| `dist_high_20_units` / `dist_high_60_units` | bigint s8 | yes | §3.6 |
| `fee_bps_units` | bigint s8 | yes | §3.6 |
| `ret_vs_cost_units` | bigint s8 | yes | §3.7 |
| `holding_trading_days` | int | yes | §3.7 |
| `mfe_pct_units` / `mae_pct_units` | bigint s8 | yes | §3.7 |
| `mfe_day_index` / `mae_day_index` | int | yes | §3.7 |
| `days_to_stop` / `days_to_target` | int | yes | §3.7 |
| `first_hit` | text | yes | §3.7 |
| `post_buy_5_units` / `post_buy_10_units` / `post_buy_20_units` | bigint s8 | yes | forward 对应 horizon 的 `ret_b2_units` |
| `post_sell_5_units` / `post_sell_10_units` / `post_sell_20_units` | bigint s8 | yes | forward 对应 horizon 的 `ret_b2_units` |
| `max_close_20_units` | bigint s6 | yes | forward horizon=20 |
| `forward_status` | jsonb | no | `{"5":...,"10":...,"20":...}` |
| `feature_status` | jsonb | no | `{field:status}` |
| `missing` | jsonb | no | `[{field,code}]` |
| `status` | text | no | ok/degraded/insufficient/blocked/orphan |
| `bars_fingerprint` | text | no | 窗口 bar hash |
| `holding_definition_version` / `holdings_built_through` | text/date | no | snapshot |
| `data_as_of` / `sector_as_of` | date | yes | 状态 |
| `computed_at` | timestamptz | no | clock.now |
| `created_at/updated_at` | timestamptz | no | DB 默认 |

`ret_vs_cost` 缺失口径：`avg_cost` 未知/无成本 → `NO_COST_BASIS`；`avg_cost=0` → `ZERO_COST_BASIS`。

## 附录 B：特征注册表（P0）

`FeatureSpec` 字段：`key/version/label/unit/scale/scope/window/source/deterministic/lookahead/available_at/status/description/missing_codes`。

> 表中 `/` 表示**多个独立 key/列**（如 `entry.ret_5d_pre` 与 `entry.ret_20d_pre`），不是单个 key；实现时逐项注册。

| key | unit | scale | 来源 | lookahead | available_at | 列 |
|---|---|---|---|---|---|---|
| `entry.ret_5d_pre` | ratio | 8 | bars | false | trade_date | `ret_5d_pre_units` |
| `entry.ret_20d_pre` | ratio | 8 | bars | false | trade_date | `ret_20d_pre_units` |
| `entry.up_streak_pre` | count | 0 | bars | false | trade_date | `up_streak_pre` |
| `entry.dist_high_20` | ratio | 8 | bars | false | trade_date | `dist_high_20_units` |
| `entry.dist_high_60` | ratio | 8 | bars | false | trade_date | `dist_high_60_units` |
| `entry.position_before` | qty | 4 | snapshot | false | trade_date | `position_before_units` |
| `entry.position_after` | qty | 4 | snapshot | false | trade_date_close | `position_after_units` |
| `entry.weight_mv_total_before` | ratio | 8 | snapshot | false | trade_date | `weight_mv_total_before_units` |
| `entry.weight_mv_total_after` | ratio | 8 | snapshot | false | trade_date_close | `weight_mv_total_after_units` |
| `entry.weight_cost_total_before` | ratio | 8 | snapshot | false | trade_date | `weight_cost_total_before_units` |
| `entry.weight_cost_total_after` | ratio | 8 | snapshot | false | trade_date_close | `weight_cost_total_after_units` |
| `entry.weight_mv_equity_before` | ratio | 8 | snapshot | false | trade_date | `weight_mv_equity_before_units` |
| `entry.weight_mv_equity_after` | ratio | 8 | snapshot | false | trade_date_close | `weight_mv_equity_after_units` |
| `entry.weight_cost_equity_before` | ratio | 8 | snapshot | false | trade_date | `weight_cost_equity_before_units` |
| `entry.weight_cost_equity_after` | ratio | 8 | snapshot | false | trade_date_close | `weight_cost_equity_after_units` |
| `entry.industry_weight_before` | ratio | 8 | snapshot | false | trade_date | `industry_weight_before_units` |
| `entry.industry_weight_after` | ratio | 8 | snapshot | false | trade_date_close | `industry_weight_after_units` |
| `entry.industry_status_before` | text | 0 | snapshot | false | trade_date | `industry_status_before` |
| `entry.industry_status_after` | text | 0 | snapshot | false | trade_date_close | `industry_status_after` |
| `entry.fee_bps` | ratio | 8 | trades | false | trade_date | `fee_bps_units` |
| `entry.post_buy_5/10/20` | ratio | 8 | forward | true | trade_date+5/10/20 | `post_buy_*_units` |
| `entry.mfe_pct` / `entry.mae_pct` | ratio | 8 | bars | true | measure_end | `mfe/mae_pct_units` |
| `entry.mfe_day_index` / `mae_day_index` | count | 0 | bars | true | measure_end | 同名列 |
| `entry.days_to_stop` / `days_to_target` | days | 0 | bars | true | measure_end | 同名列 |
| `entry.first_hit` | text | 0 | bars | true | measure_end | `first_hit` |
| `entry.max_close_20` | price | 6 | forward | true | trade_date+20 | `max_close_20_units` |
| `exit.ret_vs_cost` | ratio | 8 | snapshot | false | measure_end | `ret_vs_cost_units` |
| `exit.holding_trading_days` | days | 0 | calendar | false | measure_end | `holding_trading_days` |
| `exit.mfe_pct` / `exit.mae_pct` | ratio | 8 | bars | true | measure_end | `mfe/mae_pct_units` |
| `exit.mfe_day_index` / `mae_day_index` | count | 0 | bars | true | measure_end | 同名列 |
| `exit.days_to_stop` / `days_to_target` | days | 0 | bars | true | measure_end | 同名列 |
| `exit.first_hit` | text | 0 | bars | true | measure_end | `first_hit` |
| `exit.post_sell_5/10/20` | ratio | 8 | forward | true | trade_date+5/10/20 | `post_sell_*_units` |
| `exit.max_close_20` | price | 6 | forward | true | trade_date+20 | `max_close_20_units` |

P1 默认只消费 `lookahead=false`；需要未来数据的规则必须显式声明，并在证据里标 `lookahead=true`。

## 附录 C：待复审项

- H1 成本/总资产列是否同时进入前端暴露页（P1）。
- >200 持仓时 `/sectors/overview` 的 `SECTOR_HOLDING_TRUNCATED` 与新 exposure 的差异展示文案（P1）。
