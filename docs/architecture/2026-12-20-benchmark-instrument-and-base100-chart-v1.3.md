# 开发设计：用户基准（可搜索/可校验）与看板三线基期=100（v1.3）

> 状态：**v1.3，High 已全部关闭，待技术负责人 High 专项复核后进入开发/测试**（2026-12-20）。本轮只交付设计稿，**不修改 `backend/`、`frontend/`，不 commit / push**。
>
> 产品文档本身**不修改**。D-1 明确建议产品把 §4.2.2 的 `V_{t−1}` 由“上一有效交易日”改为**“上一个资产行（含节假日行）的总资产，即后端 `prev_total_assets_units`”**，并在 AC-02 旁注明以 `daily_return`（scale=8）为准；该建议只写入设计，不改产品稿。D-1~D-18 的签字状态见 §13。

## 0. 结论与修订摘要

### 0.1 一句话结论

看板三线改为 **总资产 / 累积收益 / 基准**：`GET /assets/chart`（API-085）单接口返回三线、原始值与指数值、资金划转点、blocked 行与缺失原因；主轴改为**交易日**；累积收益用 `asset_daily` 的日收益链式复利（不读 `nav_daily`）；基准使用类型化目录 `market.instrument` + 搜索 API-163 + 设置 API-056，任何失效都显式降级、绝不回退 `hs300_tr`。

**v1.2 起硬约定（用户决策，v1.3 延续）**：blocked 资产行与基准行情缺失**保留可见**（原始表行 + `blocked`/`missing` 字段），但 API-085 顶层 `status` 必须为 `degraded`，前端据此展示提示；HTTP 仍为 200。

### 0.2 v1.1 → v1.2 主要变更（历史，已被 §0.5 覆盖）

| # | 变更 | 关闭项 |
|---|---|---|
| 1 | API-085 顶层新增 `status=ok/degraded/empty`、`degraded_reasons[]`、`blocked[]`、`missing[]`、`warnings[]`；blocked 行保留在 `points[]` 与原始表 | High-r2-02、用户决策 |
| 2 | `AssetChartPointOut` 增加 `blocked/status`，`amount_label/cashflow` 允许 null，`cashflow_direction` 增 `blocked`；blocked 行显示「—（阻断日）」 | High-r2-02 |
| 3 | `limit` 统一为“**可绘制交易日点数**”（默认 200，最大 500），blocked/节假日不占名额；L3 `window` 与性能预算同单位 | High-r2-03 |
| 4 | L3 覆盖分母绑定**用户实际资产窗口**：从窗口首日起算，不从基准首根 bar 起算；另报含 blocked 的透明度指标 | High-r2-01、H-04 |
| 5 | 目录 tombstone 增加**与上一快照比较**的完整性守卫（80% 阈值 + 连续 2 次缺席） | H-05、M-r2-02 |
| 6 | 累积收益锚点明确为“上一资产行（含节假日行）”；产品 `V_{t−1}` 表述冲突只记录待产品修订 | M-r2-06、D-1 |
| 7 | 缓存指纹改**标的级**（`bar_symbol/last_bar_date/return_basis/price_precision`；**不含 `updated_at`**），不再用全局目录版本 | M-r2-03/M-r3-01 |
| 8 | 同步 cap 优先级：用户当前基准永不裁剪；cap 只约束 eligible；eligible 规则冻结 | M-r2-04/M-r2-12 |
| 9 | 日历滞后：主轴至少延伸到最新资产日；`BENCHMARK_CALENDAR_STALE` 在看板同样触发 | M-r2-05 |
| 10 | `/nav` `not_found` 明确回显存储 id + `benchmark_status`，不回退；对账步骤可执行化 | M-r2-09/M-r2-10 |
| 11 | 性能预算计入 `build_state` 查询；补 200/500 点、10 年历史压测 | M-r2-11/M-18 |

### 0.3 首次评审（r1）关闭核验

| 级别 | 状态 | 说明 |
|---|---|---|
| High（7） | **7/7 关闭** | H-01/02/03/06/07 维持 v1.1；H-04 由 §4.4 新口径关闭；H-05 由 §4.2 完整性守卫关闭 |
| Medium（18） | **18/18 关闭** | M-04 由 §7.1 点单位关闭；M-14 由 §9.4 cap/eligible 关闭；M-15 由 §4.7 价格口径关闭；M-16 由 §3.5/§6 部分可用矩阵关闭；M-18 由 §11.3 性能预算关闭 |
| Low（12） | **12/12 关闭** | L-01~L-12 维持；L-01/L-11 残余风险由 §7.2/附录 A 的检查项承接 |

### 0.4 第二次评审（r2）处置表

**High（3/3 关闭）**

| ID | 处置 | 落点 |
|---|---|---|
| **High-r2-01** L3 覆盖分母/窗口 | `expected` = 用户当前资产窗口内、**可绘制交易日**（非 blocked、非节假日）；从窗口首日起算，基准首根之前的日期计入缺失；另报 `coverage_incl_blocked_pct` 作透明度指标、不参与 `can_set`；新账户无资产表 → `can_set=false` | §4.4、§12.1 反例 |
| **High-r2-02** blocked 行可见性/契约矛盾 | `points[]` 保留 blocked 行（`blocked=true`、`status="blocked"`）；`amount_label/cashflow/v` 可 null；原始表显示「—（阻断日）」；顶层 `blocked[]` + `status=degraded`；新增“累积收益部分可用”矩阵行 | §3.5、§6、§7.2/§7.4 |
| **High-r2-03** `limit` 单位 | `limit` = 可绘制交易日点数（200/500）；blocked/节假日不占名额；L3 `window` 与性能预算同单位；`v` 兼容口径独立 | §7.1、§4.4、§11.3 |

**Medium（12/12 关闭）**

| ID | 处置 | 落点 |
|---|---|---|
| M-r2-01 价格 vs 全收益 | 本期只支持 `price/price_proxy`；`total_return` 仅保留枚举、不可达；徽标显著；D-5/D-6 待签 | §4.7、D-5/D-6 |
| M-r2-02 tombstone 完整性 | 新目录数量 < 上一快照 80% → 整批失败；仅非 legacy 行连续 2 次缺席才置墓碑，legacy 永不墓碑；记录前后数量/墓碑数/告警 | §4.2、§10.1 |
| M-r2-03 目录版本缓存 | 指标用标的级 fingerprint（`bar_symbol/last_bar_date/return_basis/price_precision`，无 `updated_at`）；归因 `inputs_hash` 不含全局目录版本 | §8.2/§8.3 |
| M-r2-04 cap 优先级 | 用户当前基准永不裁剪；cap 只约束 eligible；输出被裁剪清单与告警 | §9.4 |
| M-r2-05 日历滞后 | 主轴至少延伸到最新资产日；陈旧锚“最近已完成交易日”，阈值 10TD（H-r3-02 覆盖 1TD 旧口径） | §3.4、§4.4 |
| M-r2-06 `V_{t−1}` 表述 | 设计固定“上一资产行（含节假日行）”；产品表述记入 D-1 待修订；补节假日划转反例 | §3.3.1、§12.2 |
| M-r2-07 blocked 整段 null | 维持 fail-closed；图注/`degraded_reasons`/“修复 blocked”入口明确；D-1 一并签 | §3.3.5、§6 |
| M-r2-08 `index_v1` 覆盖查询 | 独立 `_load_ranges_index`（`adjust_version="index_v1"`）+ `plan_fetch`；不复用 `""` 的 `_load_ranges`/`_store` | §9.3 |
| M-r2-09 `/nav` not_found | 回显存储 id + `benchmark_status=not_found/unavailable/ok`；不计算对比、不回退、不 500 | §8.4 |
| M-r2-10 对账步骤 | 固定 `/nav` 参数、D0 对齐、nav 归一、blocked 排除、差异清单格式 | §3.3.6 |
| M-r2-11 build_state 性能 | 预算计入 `build_state`/prefs/as_of 查询；轻量实现或拆接口；压测含该查询 | §11.3 |
| M-r2-12 eligible 规则 | 冻结为“全部在市指数 + 持仓 ETF/个股 + 人工白名单 + 用户基准”；ETF/个股 eligible cap 100；指数不设 100 cap 但设总量告警 | §9.4 |

**Low（11/11 关闭）**

| ID | 处置 | 落点 |
|---|---|---|
| L-r2-01 D 编号重排 | §13 增加“编号以 v0.2 为准”说明；首次 D-9 复权 = 本版 D-5 | §13 |
| L-r2-02 n_points 语义 | 明确 `n_points`=可画点数、`table_row_count`=`points.length`，不再保留两个“点数”语义 | §7.2 |
| L-r2-03 B_D0<=0 | `B_D0<=0` → 基准线不可用 + `BENCHMARK_DATA_UNAVAILABLE`，补坏数据测试 | §3.6 |
| L-r2-04 benchmark 对象 | 始终返回对象（`status=not_found` 时 `name=null`），不返回 null | §7.2 |
| L-r2-05 AC-02 字段 | 明确用 `daily_return`（scale=8），`daily_return_pct` 只展示 | §12.2 |
| L-r2-06 akshare 核对 | 真实调用核对列为 T-04 硬进入条件；未核对前写“待核对” | 附录 A |
| L-r2-07 文档清单 AC 范围 | 改为“AC-01~AC-25 + D-AC-10~D-AC-14” | §15 |
| L-r2-08 图例语义 | 图例/图注写“窗口内累积收益（基期起算）” | §7.4/§7.6 |
| L-r2-09 `v` 使用检查 | 加前端 grep/测试门禁 + 发布清单删除项 | §7.2 |
| L-r2-10 测试替身 | 列出并更新 Stub/Failing/Flaky 实现 `get_benchmark_bars` | §9.2/§12.1 |
| L-r2-11 D0 与节假日 | D0 只取首个正资产**交易日**；节假日行不进原始表，首笔入金在节假日的显示单独说明 | §3.3.3 |

### 0.5 第三次评审（r3）处置与 High 关闭清单

**High（2/2 关闭，另有 2 个 High 残余一并关闭）**

| r3 ID | 关闭结论 | 落点 |
|---|---|---|
| **H-r3-01** 默认别名被墓碑 | `source=legacy`/seed 行**永不参与**缺席计数与 tombstone；缺席计数只作用于同一 `dataset_key` 且同一 `source='akshare'` 的本次快照；补“两次完整同步后 3 条别名仍 `is_active=true`、`miss_count=0`”反例 | §4.1/§4.2/§12.1 |
| **H-r3-02** 日历 1TD 误降级 | 陈旧锚改为“按 `data_ready_after`/`sync_pull_end` 计算的**最近已完成交易日**”：16:30 前=上一交易日，16:30 后=当天；阈值与产品对齐为 **10 个交易日**；补 10:00/17:00/周末/长假/落后 1TD/落后 10TD 六个测试 | §4.4/§12.1 |
| **High-r2-01 残余** 短账户绕过 | `expected = min(window, 可用可绘制点)`，并设 `MIN_L3_DAYS=20`（建议值，D-3 待签）；`<20` → `can_set=false` + `BENCHMARK_L3_INSUFFICIENT_HISTORY`；账户 ≥20 时按**实际窗口**判，不强行补 200 | §4.4/§12.1 |
| **High-r2-02 残余** blocked 节假日冲突 | `points[]` 返回窗口内全部资产行（含 blocked/节假日/零资产），新增 `on_axis`；`on_axis=false` 的行只进原始表/`blocked[]`，不进图轴；D-AC-11 改为“blocked **资产行**（含节假日）必须可见” | §3.4/§7.2/§7.4 |
| **H-04/H-05 残余** | L3 窗口单位、新鲜锚、日历锚统一；tombstone 增加 `first_miss_at`、`guard_override`、legacy 豁免；AC-17 对默认别名豁免 | §4.2/§4.4/§13 |

**Medium（12/12 关闭）**

| ID | 关闭结论 | 落点 |
|---|---|---|
| M-r3-01 `updated_at` 全量失效 | 指纹改为 `hash(instrument_id, bar_symbol, return_basis, price_precision, last_bar_date)`；**删除 `instrument.updated_at`**；补“只改 last_seen_at/name → 指纹不变”测试 | §8.2/§8.9/§12.1 |
| M-r3-02 AC-17 单次 vs 2 次 | 默认别名豁免；普通标的连续 2 次缺席或上游显式退市信号才墓碑；产品 AC-17 措辞列为 D-18 待签 | §4.2/§13 |
| M-r3-03 短账户 | `MIN_L3_DAYS=20`，3 天账户 + 3 天 ETF → `can_set=false` | §4.4 |
| M-r3-04 状态/ DTO | `CUM_RETURN_UNAVAILABLE`、`BENCHMARK_NO_OVERLAP` 纳入 `degraded`；`RETURN_BASE_ZERO` 统一为 `degraded`；新增 `AssetChartOut/AssetChartPointOut/BenchmarkRef` 字段冻结表（含点级 `missing[]`、`on_axis`） | §6.1/§7.2 |
| M-r3-05 日历内部缺口 | 资产有行、日历缺该日 → 该行进 `points[]`，点级 `BENCHMARK_CALENDAR_DAY_GAP` + 顶层 `degraded`，不得静默丢非 blocked 行 | §3.4/§7.1 |
| M-r3-06 产品矩阵措辞 | 用户已接受“断链前保留”；产品矩阵第 3 行建议改为“断链前保留、断链后 null”；列为 D-18 待产品书面确认 | §3.5/§13 |
| M-r3-07 同步漏 legacy 别名 | 分区改按 `bar_symbol`/`vendor_api`，不按 `kind`；6 位数字 → ETF/stock 路径；`idx:` → 指数路径；所有用户当前基准（含别名）无条件入集合 | §9.4 |
| M-r3-08 admin 无资产窗口 | admin 写本人设置时 L3 使用“目录 + 默认 200 点日历窗口”例外；补 admin happy/越权测试 | §4.4/§10.3 |
| M-r3-09 同步失败语义 | `instrument_sync_state` 状态机 `ok/stale/failed/catalog_missing`；`failed` 且有旧快照 → 旧目录 + `BENCHMARK_CATALOG_STALE`；无旧快照 → 空 + `BENCHMARK_CATALOG_MISSING` | §4.2/§4.3/§6.1 |
| M-r3-10 `n_points` 谓词 | 回溯与 `n_points` 使用同一“可绘制点”谓词（含零资产但 C carry 有值的点）；`n_points=min(limit, count)` | §7.1/§7.2 |
| M-r3-11 `/nav` 对账参数 | 改为 `GET /nav?from=D0&to=窗口末&benchmark=<id>`；明确 GET 写 `nav_daily` 的副作用；优先比 `twr_daily`，nav 归一为第二证据 | §3.3.6/D-11 |
| M-r3-12 D-AC-05 断言过强 | 改为条件断言：新基准首日晚于旧基准 → `base_date` 后移，否则不变；始终断言指数与 `inputs_hash` 变化 | §1.4/§12.3 |

**Low（10/10 关闭）**：L-r3-01 blocked 节假日（`on_axis`）、L-r3-02 码表唯一化（§6.1 三张表）、L-r3-03 “不可得”→“本期不复算 ledger”、L-r3-04 `first_miss_at`/`delisted_on`、L-r3-05 sync_state 主键 + `guard_override`、L-r3-06 搜索候选 ≤200、L-r3-07 `BenchmarkRef.status` 增 `catalog_missing`、L-r3-08 D-AC-13 增加“账户历史不足”例外、L-r3-09 `coverage_pct` 统一含 `%` 的 2 位串、L-r3-10 `v` 删除版本/责任人/CI 证据。

## 1. 需求、范围与术语

### 1.1 本期范围

| # | 内容 | 设计落点 |
|---|---|---|
| A | 总资产 / 累积收益 / 基准三线，基期=100 | §3、§7 |
| B | 资金划转点（仅总资产）、原始值 + 指数值原始表 | §3.7、§7.4 |
| C | 设置页“行情时段与基准”：搜索、L1/L2/L3、设置/修改/恢复默认 | §4、§5 |
| D | 未设置/查不到/无行情/退市/停发的降级 | §6 |
| E | 指标、归因、净值回显、回合洞察、报告、助手 metrics 跟随用户基准 | §8 |

### 1.2 非目标

- 不做“累积收益金额”曲线；不做自账户首日累计口径；不做基准历史分段、多基准同图、累计超额数值列。
- 不改 `/nav` 的“区间单位净值”口径；不改板块权重基准、交易日历来源。
- 不改 `frontend/`；不做导出、报告正文基准模板、ECharts。
- 不接 Wind“万得全A”；不做 API 内按需拉取第三方（见 D-4）。

### 1.3 术语

| 术语 | 定义 |
|---|---|
| 累积收益 `C_t` | 窗口内、以共同基期 D0 为 0 的链式 TWR 累积**收益率**；剔除外部资金流与超卖净卖款，含分红/费用/利息 |
| 累积收益指数 | `100 × (1 + C_t)`，2 位定点串 |
| 基期 D0 | 展示窗口内、三条可用线共同的首个有效交易日；D0 三线均为 100 |
| 收益基准 | 用户设置或系统默认的指数/ETF/个股行情序列 |
| 日历基准 | 固定用于交易日历的宽基（现 `hs300_tr`），不跟用户设置 |
| 板块权重基准 | `sector_benchmark_id`（默认 `hs300`），与收益基准无关 |
| 类型化 id | `idx:000300` / `etf:510300` / `stock:600519`；历史别名 `hs300_tr` 等保留 |

### 1.4 设计级可失败断言（补充 AC）

| ID | 断言 |
|---|---|
| D-AC-01 | 用户设置不可解析时，看板 200、基准线 null、`missing` 指明原因；响应中**不得**出现 `hs300_tr` 的替代数值 |
| D-AC-02 | `idx:000300` 与 `stock:000300` 的 `bar_symbol` 分别为 `idx:000300` 与 `000300`，互不覆盖 |
| D-AC-03 | 显式把默认 id 设为我的基准 → `benchmark.source="user"` 且 version bump；恢复默认 → `source="default"` |
| D-AC-04 | 目录未同步 → 搜索 200 空 + `BENCHMARK_CATALOG_MISSING`；写入 422 `BENCHMARK_DATA_UNAVAILABLE`，不 500 |
| D-AC-05 | 换基准后三线指数与指标 `inputs_hash` 必变；`base_date` 仅在新基准首个有效日更晚时后移，否则保持不变；旧基准数值不再出现 |
| D-AC-06 | 换基准不改 Dashboard `observed_trading_days`、报告触发日、板块 `benchmark_id` |
| D-AC-07 | 目录重同步不含已退市标的 → 状态 `delisted` 而非 `not_found`，历史段保留 |
| D-AC-08 | blocked 后累积收益保持 null 至窗口末，不出现入金/超卖导致的虚假跳升 |
| D-AC-09 | 国庆/春节长假主轴不含节假日，基准线无断点；500 点窗口同样成立 |
| D-AC-10 | 指数基准 replay e2e：`idx:` 目录/日线/看板/指标全链路跑通，且不经过 `validate_symbols` |
| D-AC-11 | 窗口内存在 blocked **资产行**（含节假日）→ 该行出现在 `points[]`/原始表（`blocked=true`、`on_axis` 标明是否进图轴、金额/划转为 null），顶层 `status="degraded"`、`blocked[]` 非空；不得静默丢弃 |
| D-AC-12 | 基准某交易日无行情 → 该点 `benchmark_value_label/index=null`、点级 `BENCHMARK_BAR_MISSING`，其他两线继续；顶层 `status="degraded"` |
| D-AC-13 | `limit=200/500` 指可绘制点数；窗口内 20 个 blocked + 10 个节假日时，服务端回溯补足可画点（资产行可能 >N）；例外：账户历史可绘制点 < `limit`、D0 后移；零资产但 C carry 有值计入可绘制点；`n_points<=limit` |

## 2. 现状与关键发现

### 2.1 现状（复核成立）

| 面 | 现状 | 证据 |
|---|---|---|
| 看板 | API-085 单线，`v` 为窗口 min-max `[0,1]`；blocked 行不进入；`limit` 1~500 | [assets.py L165-230](../../backend/services/api/src/stock_api/routers/assets.py#L165-L230) |
| 设置 | `benchmark_id` 只读回显，默认 `hs300_tr`；无写入口/消费方 | [settings.py L242](../../backend/services/api/src/stock_api/routers/settings.py#L242)、[preferences.py L209-211](../../backend/packages/contracts/src/stock_contracts/preferences.py#L209-L211) |
| 指标 | 默认 `hs300_tr` + 三值白名单 + ETF 价格代理 | [datasets.py L45](../../backend/packages/review/src/stock_review/metrics/datasets.py#L45)、[datasets.py L91-97](../../backend/packages/review/src/stock_review/metrics/datasets.py#L91-L97)、[metrics.py L60/L135-144](../../backend/packages/review/src/stock_review/application/metrics.py#L135-L144) |
| 归因 | `benchmark or "hs300_tr"`，基准不参与因子数值 | [attribution.py L937](../../backend/packages/review/src/stock_review/application/attribution.py#L937) |
| `/nav` | 只回显，`NavOut.benchmark_id` 有默认 `hs300_tr`；期间相对单位净值 | [nav.py L104-113/L245](../../backend/services/api/src/stock_api/routers/nav.py#L104-L113)、[schemas.py L892-900](../../backend/services/api/src/stock_api/schemas.py#L892-L900)、[core/nav.py L113-200](../../backend/packages/core/src/stock_core/nav.py#L113-L200) |
| 洞察 | 同一 `hs300_tr` 日线承担日历与相对收益 | [insights/service.py L500-531](../../backend/packages/review/src/stock_review/insights/service.py#L500-L531) |
| 日历/调度/旗标 | `hs300_tr` 日期集合 | [dashboard.py L333-344](../../backend/packages/review/src/stock_review/application/dashboard.py#L333-L344)、[report_scheduler.py L193-194](../../backend/packages/review/src/stock_review/application/report_scheduler.py#L193-L194)、[trade_flags/service.py L213/L500](../../backend/packages/review/src/stock_review/trade_flags/service.py#L213) |
| 板块 | `sector_benchmark_id` 权重基准 | [sectors.py L402-423](../../backend/services/api/src/stock_api/routers/sectors.py#L402-L423) |
| 品种 | `classify_symbol("000300")=stock`、`399300` 不支持 | [symbols.py L57-75](../../backend/packages/platform/src/stock_platform/symbols.py#L57-L75) |
| 同步 | 只拉持仓 + 3 个 ETF 代理；`idx:` 会被 `validate_symbols` 拒绝 | [cli.py L1657/L1695](../../backend/services/api/src/stock_api/cli.py#L1657)、[market_live.py L208-233](../../backend/packages/platform/src/stock_platform/market_live.py#L208-L233) |
| 读缓存 | `MARKET_LIVE_CACHE_READ_ONLY=true` 只读，但 `get_cached_bars` 仍先 `validate_symbols` | [market_live.py L789-798/L1107-1115](../../backend/packages/platform/src/stock_platform/market_live.py#L789-L798) |

### 2.2 关键事实（决定设计）

| # | 事实 | 影响 |
|---|---|---|
| F1 | `asset_daily` 只跳过周末，**不跳过法定节假日**（10-01 仍写行） | 主轴必须过滤交易日（High-01） |
| F2 | blocked 行 `cashflow_units=0`、`prev_total/daily_pnl/daily_return=NULL`；构建器遇 blocked 清零 `pending_cashflow/pending_oversell` | **不能可靠 carry**；累积收益必须 fail-closed（High-02） |
| F3 | `daily_pnl = V − CF − OS − prev_total`，已剔除超卖 | 可直接用 `daily_return_units`，无需新列（M-01） |
| F4 | 资产首行是首个工作日，期初总资产可能为 0 | D0 必须取首个正资产交易日（High-03） |
| F5 | `nav_daily` 期间相对、按月稀疏、由 `GET /nav` 隐式写入 | 看板不用它；两处不再同名（High-07） |
| F6 | 个股/ETF 行情不复权（`adjust=none`） | 必须用 `return_basis` 徽标披露（M-15） |
| F7 | `NavOut.benchmark_id` 默认 `hs300_tr`；errors/openapi/platform 仍写字面量 | 必须全部收敛，否则仍有隐式回退（M-09） |
| F8 | `AssetChartPointOut.amount_label/cashflow` 必填；blocked 输出 `"0.00"/none` | 必须允许 null + `blocked/status`，否则无法保留可见性（High-r2-02） |
| F9 | `list_assets(limit=N)` 先取 N 个资产行（含 blocked），路由再过滤 | `limit` 不能继续按“行”；v1.2 改为“可绘制点”（High-r2-03） |

## 3. 口径与核心算法

### 3.1 基准标识

| 形态 | 示例 | 说明 |
|---|---|---|
| 类型化 id | `idx:000300`、`etf:510300`、`stock:600519` | `instrument_id`；`user_setting.benchmark_id` 与 API 全用它 |
| 历史别名 | `hs300_tr`、`zz500_tr`、`csi1000_tr` | 目录行 `kind=index`、`return_basis=price_proxy`、`bar_symbol=510300/510500/512100`、`is_searchable=false` |
| 行情键 | `bar_symbol` | 指数 `idx:<code>`；ETF/个股原 6 位代码（复用现有缓存） |

规则：基准永不按 6 位代码自动判类型；`classify_symbol` 只服务持仓/估值；历史别名只用于解析存量设置/旧参数。

### 3.2 总资产（不变）

`total_assets_units = cash_units + market_value_units`；现金 = 券商现金 + 货基余额。blocked 行**不画线但保留在 `points[]` 与原始表**（`blocked=true`、金额/划转为 null、显示「—（阻断日）」），并触发顶层 `status="degraded"`；不得静默丢弃。

### 3.3 累积收益曲线

#### 3.3.1 定义

窗口内、以共同基期 D0 为 0 的链式 TWR 累积收益率：

```
V_t  = asset_daily.total_assets_units
CF_t = asset_daily.cashflow_units（transfer + broker_action，正=净转入）
OS_t = 当日超卖净卖款剔除额（已含在 daily_pnl）
P_t  = V_t − CF_t − OS_t
r_t  = P_t / V_{t−1} − 1          # V_{t−1} = 上一个“资产行”（含节假日行）的总资产
C_t  = Π_{i=D0+1..t} (1 + r_i) − 1
C_D0 = 0
```

> **锚点口径（M-r2-06 / D-1）**：实现固定用“上一资产行（含节假日行）”。产品 v0.2 §4.2.2 把 `V_{t−1}` 写成“上一有效交易日”，与 §4.2.5“节假日行参与复利”冲突；若按“上一交易日”实现，节假日发生划转会把它算成收益（反例见 §12.2）。本设计**不修改产品稿**，建议产品将 §4.2.2 替换为：
>
> > `V_{t−1}` = 上一个**资产行**（含节假日行）的总资产，即后端 `prev_total_assets_units`；AC-02 以 `daily_return`（scale=8）为准。
>
> 该替换文本列为 D-1 待产品修订。blocked 行采用“行可见 + 断链后整段 null”的取舍（见 §3.3.5），产品矩阵接受“断链前保留”。

展示：

- 原始值 `cum_return_label`：百分比 2 位（正数带 `+`；0 为 `0.00%`；负数 `-x.xx%`）。
- 指数 `cum_return_index = 100 × (1 + C_t)`，2 位定点。
- 含股息/红利/利息/费用（投资收益），不含 transfer/broker_action 与超卖款。

#### 3.3.2 实现口径（优先复用，不新造份额法）

- **主路径**：直接使用 `asset_daily.daily_return_units` 链式复利；它已等于 `daily_pnl / prev_total`，而 `daily_pnl = V − CF − OS − prev_total`（[assets.py L641-680](../../backend/packages/review/src/stock_review/application/assets.py#L641-L680)）。新增 core 纯函数 `compound_returns(returns, start_index)`，只做几何累乘，不复制 `build_nav_series` 的 shares 算法；补“无流量同锚点下与 `build_nav_series` 逐点 ≤1e-8”的对拍单测（M-02）。
- **对账**：当 `prev_total_assets_units`、`daily_pnl_units` 均非空时，推导 `OS = V − CF − prev_total − daily_pnl`，并与 `daily_return_units` 比对；逐日差 ≤1bp 作为验收（AC-02）。任一为 null 不推导、不补 0（L-07）。
- **验收字段（L-r2-05）**：AC-02 复算必须用 `GET /assets` 的 `daily_return`（scale=8 字符串），**不得**用 2 位 `daily_return_pct`；后者只用于展示。
- **不新增** `asset_daily.oversell_units` 列，避免增量构建漏写、回填与 `alembic check` 风险（M-01）。
- blocked 行不参与复利；其后的恢复日 **不尝试用资产表反推**。`asset_daily` blocked 行不保留 `CF/OS` 是存储事实；系统理论上可从 `ledger.trade` 复算，但**本期不复算 ledger**，按 fail-closed 处理（L-r3-03）。

#### 3.3.3 D0 与零期初（High-03）

1. 候选集 = 展示窗口内的**交易日**（§3.4），升序；`limit` 指“可绘制点数”，窗口首由用户资产行回溯确定（§7.1）。
2. `D0` = 第一个满足：`status != blocked`、`total_assets_units > 0`、且（基准可用时）基准当日有值 的**交易日**。若首个正资产落在节假日，该行不是 D0，也不进原始表；D0 取其后首个正资产交易日（L-r2-11）。
3. D0 之前：累积收益/指数为 null，原始表列出并标 `pre_base=true`、指数列「—（基期前）」；不进入图。
4. 全窗口无正资产交易日 → 累积收益线整条不可用（`CUM_RETURN_UNAVAILABLE`），总资产/基准仍按降级矩阵绘制。
5. 切换 `limit` 重新选 D0，图注同步。

#### 3.3.4 资金流与超卖（不得计收益）

- 外部资金流按 `CF_t` 在分子剔除；内部交易、申赎、送转、分红再投不剔除。
- 划转当日总资产指数跳变、累积收益指数不跳变（除 ≤1bp 舍入差）。
- 超卖款由 `daily_return_units` 天然剔除；不得再用总资产差补算收益。

#### 3.3.5 异常日（硬规则，High-02）

| 场景 | 规则 |
|---|---|
| D0 后出现 blocked | 当日 `C=null`；**恢复日起 `C` 保持 null 至窗口末**，标 `RETURN_CHAIN_BROKEN`；`points[]` 保留该 blocked 行、`status="blocked"`，顶层 `status="degraded"`。blocked **前**的有效累积收益段保留（产品矩阵已接受“断链前保留”，D-18 书面确认）。原因：`asset_daily` blocked 行不保留现金流/超卖，本期不复算 ledger，无法可靠 carry（D-1） |
| blocked 期入金/出金 | 绝不进入收益；由于 carry 不可得，输出 null（AC-07：不得出现虚假跳升） |
| blocked 期超卖 | 同上（AC-08） |
| `V_{t−1} ≤ 0` 或 `daily_return` 缺失（非 blocked） | 该日 `C` 沿用上一有效值，标 `RETURN_BASE_ZERO`；不除零、不输出 0/∞ |
| 当日仅基准无行情 | 只影响基准点，不影响累积收益 |
| 法定节假日 | 不入主轴/原始表，但资产行参与复利（通常 `r≈0`）；不丢收益、不产生断点 |
| 基准退市/停发 | 只影响基准线，不影响累积收益 |

> 设计明确**不采用**“blocked 期间累计现金流后恢复”的方案：`asset_daily` blocked 行的 `cashflow_units=0` 且 `pending_*` 被清零（评审证据），该方案必然把入金算成收益。失败关闭是唯一诚实实现。

#### 3.3.6 与 `/nav` 的关系

- 本期 `/nav` 仍是“区间单位净值（区间首点=1）”，**不改**；看板不再出现“净资产/单位净值”字样，同名冲突消解（High-07）。
- **对账步骤（M-r2-10/D-11）**：
  1. 请求 `GET /nav?from=D0&to=窗口末&benchmark=<用户基准>`，拿到区间 `unit_nav` 与 `twr_daily`；**注意 GET 会 `compute_and_store_nav` 并 commit（写 `nav_daily`）**，只在实验环境执行并记录副作用；
  2. 归一为日收益：`r_nav_t = nav_t / nav_{t-1} − 1`（区间首点只作锚）；
  3. 与 `asset_daily.daily_return_units` 在**同日期集合**逐日比对，排除 blocked 日；
  4. 差异 >1bp 输出 `{date, r_nav, r_asset, diff_bp, reason}`；锚点不同、节假日行、nav 期间重锚必须单独归类；
  5. 先跑一次实验并归档差异清单，再决定是否升级为门禁；**不**把全链硬门禁作为上线条件。
- 中期建议（不在本期）：把 `/nav` 统一到 `asset_daily` 估值源；本期只记录。

#### 3.3.7 精度

- `r` 内部 scale=8（Decimal），`C` 输出 2 位百分比；指数 2 位。
- 指数与原始值都从同一 `close_units/total_assets_units` 计算；不允许“原始值先舍入再算指数”（L-05）。
- 所有计算标度整数/Decimal，禁止 float。

### 3.4 日期主轴（High-01）

- **`points[]` = 窗口内全部资产行**（交易日、blocked、节假日、零资产），每条带 `on_axis`；`table_row_count = points.length`，保证 blocked/节假日行不被静默丢弃（用户决策、L-r3-01）。
- **图轴 = `on_axis=true` 的交易日**：`asset_daily` 日期 ∩ `CALENDAR_BENCHMARK_ID` 交易日集合；若某资产行是工作日但日历缺该日（同步缺口/停牌/上游漏行），仍置 `on_axis=true`，点级 `BENCHMARK_CALENDAR_DAY_GAP` + 顶层 `status=degraded`，不得静默丢掉非 blocked 行（M-r3-05）。
- **节假日**（如 2026-10-01）资产行参与复利计算，但 `on_axis=false`；仍保留在 `points[]`/原始表，指数列「—（非交易日）」。blocked 落在节假日时同样 `on_axis=false`、`blocked=true`，同时进 `blocked[]`（L-r3-01）。
- **日历滞后（H-r3-02）**：若日历最后交易日 < 最新资产日，主轴至少延伸到最新资产日（这些点基准为 null，点级 `BENCHMARK_CALENDAR_DAY_GAP`），并按“最近已完成交易日”锚判断是否 `BENCHMARK_CALENDAR_STALE`；不得静默丢掉最近 1~3 个资产日。
- 日历整体不可用：主轴退化为 `asset_daily` 日期（排除周末），标 `BENCHMARK_CALENDAR_STALE` + 逐点 gap。
- L3 覆盖、D0、图轴、原始表使用**同一交易日全集**；L3 分母只取其中“有效可绘制点”（见 §4.4），blocked/节假日单列并在 `degraded` 中体现。

### 3.5 基期选择与降级矩阵

| 可用线 | 绘制 | D0 | 提示 |
|---|---|---|---|
| 总资产+累积收益+基准 | 三线 | 三者共同首个有效交易日 | 无 |
| 总资产+累积收益 | 两线 | 两者共同首个有效日 | 基准不可用原因 |
| 总资产+基准 | 两线 | 两者共同首个有效日 | 累积收益不可用原因 |
| 仅总资产 | 单线（现状体验） | 总资产首个有效日 | 两条缺失原因并列 |
| 总资产 + 基准 + 累积收益前半段 | **部分可用**：画到 blocked 断点，之后累积收益无点 | blocked 前共同首个有效日 | `status=degraded` + `RETURN_CHAIN_BROKEN` |
| 总资产也没有 | 空态 | null | 先构建资产表 |
| 无 D0 | 空态 | null | 区间无有效对比起点 |

- “部分可用”不是两线，也不是三线：前端必须保留 blocked 前的累积收益段，不能因 `RETURN_CHAIN_BROKEN` 整条隐藏（High-r2-02）。产品矩阵已接受“断链前保留、断链后 null”，措辞修订见 D-18（M-r3-06）。
- `base_date/base_label` 无基期时为 null；前端必须按空态处理（M-16）。
- 任一线整条不可用时，`benchmark` 对象仍返回（`status/name` 可为 null），不得返回 `benchmark=null`（L-r2-04）。

### 3.6 基期=100 归一

1. 三线共用 D0，D0 当日均 `100.00`。
2. 总资产：`100 × V_t / V_D0`；累积收益：`100 × (1+C_t)`；基准：`100 × B_t / B_D0`。
3. 整数实现（仅正数）：

```
bp = (value * 10000 + base // 2) // base
label = f"{bp // 100}.{bp % 100:02d}"
```

   **坏数据防御（L-r2-03）**：`B_D0 <= 0` 或基准 `close_units` 为空 → 基准线整条不可用 + `BENCHMARK_DATA_UNAVAILABLE`，不得除零或输出 0；补坏收盘测试。

4. 展示区间 `[D0, 窗口末]`；D0 前原始表列出、指数「—（基期前）」。
5. 有效绘图点 <2 → “区间数据不足，无法对比”。
6. 图注「基期 = {base_label} = 100」「切换窗口会重新锚定基期」。

### 3.7 原始值精度

| 序列 | 字段 | 格式 |
|---|---|---|
| 总资产 | `amount_label` | 2 位金额定点，现状不变 |
| 累积收益 | `cum_return_label` | 2 位百分比串 |
| 基准 | `benchmark_value_label` | 按目录 `price_precision`（指数 2、ETF/个股 3） |
| 总资产指数 | `total_index` | 2 位 |
| 累积收益指数 | `cum_return_index` | 2 位 |
| 基准指数 | `benchmark_index` | 2 位 |

### 3.8 资金划转点

- 只画总资产线；累积收益/基准无圆环。
- 方向后端给 `in/out/none/blocked`；blocked 行 `cashflow=null`、`cashflow_direction="blocked"`，不画 0 元圆环，原始表显示「—（阻断日）」。
- tooltip 主信息仍是“净转入/净转出 + 金额”；blocked 行 tooltip 显示“数据阻断，无法计算划转”。

### 3.9 缺失语义

| 情况 | 输出 |
|---|---|
| blocked 资产行（含节假日） | 行保留在 `points[]`：`blocked=true`、`status="blocked"`、`on_axis` 按是否交易日、`amount_label/cashflow/v=null`、`cashflow_direction="blocked"`；顶层 `blocked[]` + `status="degraded"` |
| 基准当日无行情 | 点级 `benchmark_value_label/benchmark_index=null`、`BENCHMARK_BAR_MISSING`；顶层 `status="degraded"` |
| 日历缺该交易日 | 点保留、`on_axis=true`、基准 null、点级 `BENCHMARK_CALENDAR_DAY_GAP`；顶层 `status="degraded"` |
| D0 前 | 指数 null、`pre_base=true`、点级 `CUM_RETURN_PRE_BASE`（不单独降级，不重复进 warnings） |
| blocked 后 | `cum_return_index=null`、`RETURN_CHAIN_BROKEN`；blocked 前有值则保留前半段 |
| 上一资产 ≤0 | 沿用上一 C、`RETURN_BASE_ZERO`（**degraded**，M-r3-04） |
| 全窗口无正资产 | `cum_return_*` 全 null、`CUM_RETURN_UNAVAILABLE`、**degraded** |
| 基准与窗口无交集 | 基准线全 null、`BENCHMARK_NO_OVERLAP`、**degraded** |
| 基准整体不可用 | 基准线全 null + 顶层 missing；`benchmark.status` 保留原因 |
| 资产未构建 | `n_points=0`、`build_state=missing`、`status="empty"` |

禁止插值、前值填充、补 0、用总资产反推累积收益；禁止为了“三线完整”删掉 blocked 行或隐藏缺失行情。

## 4. 基准目录、搜索与存在性校验

### 4.1 目录表（含 tombstone）

`market.instrument`（公共、无 RLS、可再生）：

| 列 | 类型 | 说明 |
|---|---|---|
| `instrument_id` | `varchar(32)` PK | `idx:000300` / `etf:510300` / `stock:600519` / `hs300_tr` |
| `kind` | `varchar(8)` | `index/etf/stock` |
| `code` | `varchar(16)` | 原始代码（保留前导零） |
| `exchange` | `varchar(8)` | `SH/SZ/CSI/OTHER` |
| `name` | `varchar(64)` | 中文简称 |
| `return_basis` | `varchar(16)` | `total_return/price/price_proxy` |
| `price_precision` | `smallint` | 2/3 |
| `bar_symbol` | `varchar(16)` | 行情键；指数 `idx:<code>`，ETF/个股原代码 |
| `vendor_api` | `varchar(32)` | `index_zh_a_hist` / `stock_zh_index_daily` / `em_stock` / `em_fund` |
| `vendor_symbol` | `varchar(32)` | 上游代码；`index_zh_a_hist` 用纯 code，`stock_zh_index_daily` 用 `sh/sz<code>`，按 `vendor_api` 解释 |
| `is_active` | `bool` | 在市/在发布 |
| `is_searchable` | `bool` | 历史别名 `false`；新目录 `true` |
| `benchmark_eligible` | `bool` | 是否进入夜间同步集合；ETF/个股 eligible 受 100 cap，指数不受该 cap |
| `listed_on` / `delisted_on` | `date` null | 上市/退市日 |
| `last_seen_at` | `timestamptz` | 最近一次目录同步见到 |
| `miss_count` | `smallint` | 连续缺席快照数；仅 `source='akshare'` 参与，≥2 才置墓碑（H-r3-01） |
| `first_miss_at` | `timestamptz` null | 首次缺席时间；`delisted_on=first_miss_at::date`（L-r3-04） |
| `tombstoned_at` | `timestamptz` null | 缺席置墓碑时间 |
| `source` | `varchar(16)` | `akshare/legacy` |
| `catalog_version` | `varchar(24)` | 目录快照版本 |
| `pulled_at` / `created_at` / `updated_at` | `timestamptz` | 同步时间 |

索引：`(kind, code)`、`(code)`、`(is_searchable, kind, name)`、`(is_active, benchmark_eligible)`。

`market.instrument_sync_state`（**主键 `dataset_key`**，L-r3-05）：`dataset_key`（`catalog_index/catalog_etf/catalog_stock`）、`status`（`ok/stale/failed/catalog_missing`，M-r3-09）、`as_of`、`entity_count`、`previous_entity_count`、`tombstone_count`、`missing_but_active_count`、`guard_status`、`guard_reason`、`guard_override`（bool）、`guard_override_reason`、`source`、`checksum`、`pulled_at`、`error_detail`。

### 4.2 目录同步：upsert + tombstone + 完整性守卫（High-05/M-r2-02）

1. 每类目录整批校验（行数/去重/checksum/字段）通过后，先做**快照完整性守卫**（与上一成功快照比较）：
   - 首次同步（无上一快照）不做 tombstone；
   - 非首次：`new_entity_count < previous_entity_count × 80%` → 整批失败，保留旧目录，`guard_status="failed_entity_drop"`；
   - `tombstone_candidates > previous_entity_count × 20%` → 整批失败，`guard_status="failed_tombstone_spike"`；
   - **legacy/seed 行不进入 `previous_entity_count` 与 `tombstone_candidates`**；真实批量退市需 `guard_override=true` + 操作人/原因，并写审计；
   - 记录前后数量/墓碑数/守卫状态并告警。
2. **upsert** 命中行：`is_active=true`、`miss_count=0`、`first_miss_at=null`、清 `delisted_on/tombstoned_at`、更新 `last_seen_at/name/vendor_*`。**不用 `updated_at` 做缓存指纹**（M-r3-01）。
3. **缺席计数只作用于 `source='akshare'` 且同一 `dataset_key`/`source` 的行**；`source=legacy`（3 条 seed 别名）**永不参与**缺席计数、永不被 tombstone，`miss_count` 保持 0（H-r3-01）。
4. 普通标的本次未出现：`miss_count += 1`，首次缺席写 `first_miss_at=now()`；仅当 `miss_count >= 2` 才置 `is_active=false`、`delisted_on=first_miss_at::date`、`tombstoned_at=now()`；`miss_count=1` 时保持在市但记录 `missing_but_active_count` 并告警（L-r3-04）。
5. **AC-17 口径**：默认别名豁免（永不判退市）；普通标的按“连续 2 次缺席”，若上游显式返回退市/终止信号则允许单次置墓碑。产品 AC-17 的“单次重同步”措辞列入 D-18 待产品书面确认（M-r3-02）。
6. 搜索默认返回在市 + tombstone（置底、`delisted`、`can_set=false`）；设置页当前值始终能解析。
7. 同步失败（传输/结构/行数/守卫）整批放弃，保留旧目录。**状态机**：`ok`（本次成功）/`stale`（本次失败但有可用旧快照）/`failed`（本次失败且旧快照不可用）/`catalog_missing`（从未成功）；搜索/设置在 `stale` 时用旧目录 + `BENCHMARK_CATALOG_STALE` warning，在 `failed/catalog_missing` 时用空 + `BENCHMARK_CATALOG_MISSING`（M-r3-09）。
8. 迁移先 seed 3 条历史别名（`source=legacy`、`is_searchable=false`）；目录同步不含日线，日线由 `sync-market`/`sync-benchmark` 负责。
9. **反例**：完整目录 1000 条 → 再同步“只含 60% 标的”的合法结构目录 → 整批失败；完整目录连续同步 2 次 → 3 条别名仍 `is_active=true`、`miss_count=0`（§12.1）。

### 4.3 搜索（API-163）

`GET /api/v1/benchmarks/search?q=&kinds=index,etf,stock&limit=20&window=200`

- `q` 1~32；中文 ≥1 字，代码 ≥2 位；`window` 1~500 默认 200，单位 = **可绘制交易日点数**（与 API-085 `limit` 同义，§4.4）；`limit`（结果条数）1~50 默认 20。
- 特殊输入：trim 全角/半角空白；`%`/`_` 用 `ESCAPE` 转义；空串/超长 422；大小写不敏感（代码/英文名）。
- 匹配/排序：代码/名称完全匹配 → 代码前缀 → 名称包含；同分 `index > etf > stock`，再按名称；SQL 先按匹配类型取**有界候选 ≤200**，再应用层排序，避免大结果集与 collation 差异（L-r3-06）。
- 结果字段：`instrument_id/kind/code/exchange/name/return_basis/price_precision/status/status_reason/last_bar_date/coverage_pct/can_set/is_current/legacy`；`coverage_pct` 统一为**含 `%` 的 2 位定点串**（如 `"99.50%"`），搜索/设置同一格式，前端只渲染（L-r3-09）。
- 同名多标的并列，不自动选择。
- 目录未同步：`items=[]`、`missing=[BENCHMARK_CATALOG_MISSING]`、200；`status=stale`（有旧快照）时返回旧目录 + `warnings=[BENCHMARK_CATALOG_STALE]`，不误报“全部不存在”（M-r3-09）。
- 是否同步以 `market.instrument_sync_state.status` 判定，**不以表是否为空**（seed 3 条别名后表永远非空）。
- 单候选 bars 聚合失败：该候选 `coverage_pct=null`、`can_set=false`、`status=unavailable`，整体 200（M-13）。
- 只读本地表；`%`/`_` 不得导致全表扫描。

### 4.4 L3 覆盖与新鲜度（High-04）

| 项 | 口径（v1.3，High-r2-01 / H-r3-02 / M-r3-03） |
|---|---|
| `window` | 1~500，默认 200；单位 = **可绘制点数**，与 API-085 `limit` 同义；不按“资产行” |
| 用户实际窗口 | 从最新资产行向前取最近 `window` 个**可绘制点**（`on_axis ∧ !blocked ∧ (total_assets_units>0 ∨ C carry 非空)`）；`window_start` = 最旧点日期；`expected` = 这 N 个日期（**从窗口首日起算，不从基准首根 bar 起算**） |
| 短账户下限 | `expected = min(window, 可用可绘制点)`；若 `expected < MIN_L3_DAYS=20` → `can_set=false` + `BENCHMARK_L3_INSUFFICIENT_HISTORY`；账户 ≥20 点按**实际窗口**判，不强行补 200（M-r3-03，D-3 待签） |
| 覆盖 `coverage_pct` | `|基准 bar 日期 ∩ expected| / |expected|`；基准首根之前的日期全部计为缺失 |
| 透明度 `coverage_incl_blocked_pct` | `|基准 bar 日期 ∩ (expected ∪ 窗口内 blocked 交易日)| / |expected ∪ blocked|`；仅报告，**不参与 can_set** |
| 可设 `can_set` | `coverage_pct >= 90%` ∧ 新鲜 ∧ `is_active` ∧ 目录已同步 ∧ `expected>=20` |
| 新鲜 | `last_bar_date >= fresh_anchor − 5 个交易日`；`fresh_anchor` = **最近已完成交易日**，不以资产表最后一天为锚 |
| 日历陈旧 | 本地日历最后交易日 < `fresh_anchor − 10 个交易日` → `BENCHMARK_CALENDAR_STALE`，`can_set=false`、看板 `status=degraded`；落后 1~10TD 不降级（H-r3-02、D-3） |
| 最近已完成交易日 | 按 `data_ready_after`（16:30 Asia/Shanghai）与 `sync_pull_end`：16:30 前 = 上一交易日，16:30 后 = 当天（若为交易日）；周末/长假顺延；不使用“业务今天”直接比较 |
| 新账户/无资产表 | 无有效可绘制点 → `can_set=false`、`coverage_pct=null`、`BENCHMARK_WINDOW_UNAVAILABLE`；**admin 例外**见下 |
| admin 例外 | admin 无 `asset_daily` 时，L3 用“目录 + 默认 200 点日历窗口”判覆盖与新鲜；允许写本人设置，但不放宽看板业务读（M-r3-08） |
| 聚合失败 | `coverage_pct=null`、`can_set=false`、`status=unavailable`，整体 200 |
| 认证 | 失败 422，RFC 7807；`BENCHMARK_DATA_UNAVAILABLE` 带 `user_message/what_to_do` |

- **反例 1（短历史假通过）**：ETF 40 个交易日前上市、窗口 200 点 → `expected=200`、coverage=20%，`can_set=false`。
- **反例 2（blocked 假拒绝，按点单位重述）**：窗口内有 40 天 blocked，服务端仍向前回溯补足 200 个可绘制点；基准在这 200 个点全覆盖 → `expected=200`、coverage=100%，`can_set=true`；`coverage_incl_blocked_pct≈83%` 仅提示。
- **反例 3（短账户 + 短历史标的）**：账户只有 3 个可绘制点、ETF 3 天前上市且 3 天都有 bar → `expected=3 < 20` → `can_set=false` + `BENCHMARK_L3_INSUFFICIENT_HISTORY`，不得因 3/3=100% 放行。
- 说明：r2 反例②的“200 资产行 → 150 展示日 → 75% 误拒”在“limit=点”下不再出现——服务端会补足 200 个可绘制点，blocked 不再压缩分母；这是 High-r2-01 与 High-r2-03 的联合修复。
- `window` 由搜索/`GET /settings?benchmark_window=`/`PUT` body 传入；看板 `limit` 若大于设置时窗口，看板按自身 `limit` 重算覆盖，<90% 时 `BENCHMARK_WINDOW_COVERAGE_LOW` + `status=degraded`，不改变设置。
- 阈值 90%/5TD/10TD/20 点为推荐值，D-3 待签；日历陈旧阈值已按产品 10TD 对齐，不再用 1TD。

### 4.5 状态机

| 状态 | 判定 | 新设置 | 已设置 |
|---|---|---|---|
| `ok` | L2 + L3 通过 | 可设 | 正常出线 |
| `unavailable` | 目录有、无行情/覆盖 <90%/聚合失败 | 不可设 | 基准线缺失 + 提示更换 |
| `stale` | 最近 bar 落后 >5TD（且日历不陈旧） | 不可设 | 末端断线 + 提示 |
| `delisted` | `is_active=false` 或 `delisted_on<=今天` | 不可设 | 保留历史段，退市日后 null + 提示 |
| `not_found` | 设置 id 不在目录（含 tombstone 都没有） | — | 全段缺失 + 恢复默认入口 |
| `catalog_missing` | 目录从未成功同步（仅 legacy seed） | 仅别名可设 | 用户 id 无法解析；`BENCHMARK_CATALOG_MISSING` |
| `catalog_stale` | 本次同步失败但存在上一快照 | 可设（旧目录） | 旧目录 + `BENCHMARK_CATALOG_STALE` warning；看板 `degraded` |

原则：不静默替换/清空；只有用户 PUT/恢复默认改变 id。

### 4.6 代码冲突

- 指数 `000300` → `idx:000300`，bar key `idx:000300`；个股同码 → `stock:000300`，bar key `000300`。
- 搜索同码同时返回类型并列；`classify_symbol` 不参与基准。
- `hs300_tr` 等别名不作为搜索结果（`is_searchable=false`），但可解析/回显。

### 4.7 收益口径徽标（M-15）

| `return_basis` | 含义 | 徽标 |
|---|---|---|
| `total_return` | 全收益（含分红再投） | 全收益；**本期仅保留枚举，数据源不可达**（M-r2-01） |
| `price` | 价格指数/不复权价格 | 价格（不含分红） |
| `price_proxy` | ETF 价格代理（历史别名） | 价格代理（不含分红） |

- **本期冻结源只有价格/价格代理**：`index_zh_a_hist`、`stock_zh_index_daily` 均为价格指数；ETF/个股 `adjust=""` 不复权。`total_return` 不可达，不得由目录同步随意填写。
- `return_basis` 由目录同步按**冻结规则**写入：指数 API → `price`；历史别名 → `price_proxy`；ETF/个股 → `price`；禁止人工把价格源标成 `total_return`。
- `is_proxy` 仅兼容字段；前端以 `return_basis` 为唯一徽标来源。
- 若只能用不复权价格，图注/首屏必须写“基准为价格序列，不含分红，长期会系统性低估”；`hs300_tr` 默认代理的同款提示必须首屏可见（D-5/D-6 待签）。
- 账户累积收益含分红/红利，基准不含，二者长期存在系统性偏差；这是本期已知口径，不是 bug。

## 5. 用户设置存储与 API

### 5.1 存储

复用 `platform.user_setting.benchmark_id`（已有），新增：

| 列 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `benchmark_source` | `varchar(8)` | `default` | `default/user`；显式设默认 id → `user` |
| `benchmark_set_at` | `timestamptz` null | null | 最近一次用户设置时间 |

不加 FK 到 `market.instrument`（公共可再生缓存，目录可能重建/裁剪；应用层 `not_found` 处理）。

### 5.2 `GET /settings` 扩展（API-055）

查询参数新增 `benchmark_window`（1~500，默认 200），返回：

```json
{
  "benchmark_id": "idx:000300",
  "benchmark": {
    "instrument_id": "idx:000300",
    "code": "000300",
    "name": "沪深300",
    "kind": "index",
    "exchange": "CSI",
    "return_basis": "price",
    "price_precision": 2,
    "source": "user",
    "status": "ok",
    "status_reason": null,
    "last_bar_date": "2026-12-19",
    "coverage_pct": "99.50%",
    "coverage_incl_blocked_pct": "96.20%",
    "coverage_window": 200,
    "set_at": "2026-12-20T10:00:00+08:00"
  }
}
```

- 状态查询失败 → `status="unavailable"` + 文案，**不 500**（savepoint，§9.1）。
- `benchmark` 对象**始终返回**；`not_found`/目录未同步时 `instrument_id` 回显存储值、`name=null`、`status` 明确，不返回 `benchmark=null`（L-r2-04）。
- `status` 与 `BenchmarkRef.status` 同一枚举：`ok/unavailable/stale/delisted/not_found/catalog_missing/catalog_stale`（L-r3-07）。
- `coverage_pct/coverage_incl_blocked_pct` 统一为**含 `%` 的 2 位定点串**；`coverage_window` 单位 = 可绘制点数；透明度指标不参与 `can_set`（L-r3-09）。
- `ETag/version` 仍由 `user_setting.version` 驱动。

### 5.3 `PUT /settings/benchmark`（API-056 重定义）

请求：

```json
{ "instrument_id": "idx:000300", "window": 200 }
```

- `instrument_id` 必填、可为 null（null = 恢复默认）；不能与“字段省略”混淆。
- `window` 可选 1~500，默认 200；用于 L3 校验。
- Header：`If-Match: W/"<version>"` 必填，`Idempotency-Key` 可选。
- L1/L2/L3 全由后端判定；失败 422（`UNKNOWN_BENCHMARK` / `BENCHMARK_DATA_UNAVAILABLE` / `BENCHMARK_L3_INSUFFICIENT_HISTORY`）。
- 返回值完整 `SettingsOut` + 新 ETag。

**变化判定（M-08）**：`(benchmark_id, benchmark_source)` 任一变化都算变化并 bump。因此：
- `default + hs300_tr` → 显式设 `hs300_tr`：source 变 `user`，bump，`X-Settings-Changed: true`。
- `user + hs300_tr` → 恢复默认：source 变 `default`，bump。
- 完全相同 → 200、不 bump、`X-Settings-Changed: false`。

并发：CAS 0 行 → 409 `VERSION_CONFLICT`。

### 5.4 审计与副作用

- `settings.benchmark.change`：`meta={from_instrument_id,to_instrument_id,from_source,to_source,source_change,catalog_version,availability,coverage_window}`；`catalog_version=null` 表示目录未同步/为空（L-12）。
- 恢复默认记 `settings.benchmark.reset`（同结构）。
- 写成功后尽力入队 `refresh_round_insights`；失败只记日志，读取侧按指纹重算。
- 指标/归因缓存按 `params_hash/inputs_hash` 自然失效；报告不追溯。

### 5.5 恢复默认

`instrument_id=null` → 写入 `DEFAULT_USER_BENCHMARK_ID`、`benchmark_source=default`、`benchmark_set_at=now`；目录缺失也允许恢复，但状态显示 `unavailable`，基准线不画。

## 6. 降级矩阵

| 场景 | 看板 | 设置页 | 指标/归因/其他 |
|---|---|---|---|
| 从未设置 | 默认基准三线 + 「系统默认」 | 默认 + 「系统默认」 | 默认 `hs300_tr` |
| 显式设默认 | 三线 + 「我的设置」 | 同左 | 同默认值 |
| 目录未同步 | 已设置基准不可解析 → 基准线 null；默认别名仍可用 | 目录未同步提示 | 默认可用；用户 id 缺失 → `BENCHMARK_MISSING` |
| 目录同步失败但有旧快照 | 旧目录 + `BENCHMARK_CATALOG_STALE` warning；`status=degraded` | 状态提示“目录为上次快照” | 旧目录可解析；`benchmark_status=catalog_stale` |
| 已设置但目录缺失 | 基准线全 null、`BENCHMARK_INSTRUMENT_NOT_FOUND` | `not_found` + 恢复默认 | `BENCHMARK_MISSING`，200；不回退 |
| 已设置但无行情/覆盖低 | 基准线缺/全 null、`BENCHMARK_DATA_UNAVAILABLE` | `unavailable` + 更换 | 同上 |
| 已退市/停发 | 末端断线、`BENCHMARK_DELISTED` | `delisted` + 建议更换 | 同上 |
| 窗口无交集 | 基准线不渲染、`BENCHMARK_NO_OVERLAP` | `ok` + 覆盖不足 | 同上 |
| 日历陈旧 | 主轴退化 + `BENCHMARK_CALENDAR_STALE`（仅落后 >10TD） | 同步状态提示 | 基准可用性降级 |
| 日历内部缺日 | 该资产行保留、`on_axis=true`、基准 null、`BENCHMARK_CALENDAR_DAY_GAP`；`status=degraded` | 不受影响 | 基准可用性降级 |
| 累积收益不可用 | 两线（总资产+基准）+ 原因；`status=degraded` | 不受影响 | 指标不依赖看板曲线 |
| blocked 行 | 行保留、`blocked=true`、金额/划转 null、不画线；`status=degraded` + `blocked[]` | 不受影响 | 指标按自身口径 |
| blocked 后累积收益 | 前半段保留、断点后 null 至窗口末 + `RETURN_CHAIN_BROKEN`；`status=degraded` | 不受影响 | 指标按自身口径 |
| 基准当日无行情 | 该点基准 null、`BENCHMARK_BAR_MISSING`；`status=degraded` | 不受影响 | 同上 |
| 基准 `B_D0<=0` | 基准线不可用 + `BENCHMARK_DATA_UNAVAILABLE`；`status=degraded` | 状态 `unavailable` | 同上 |
| `/nav` 用户基准缺失 | — | `not_found` | `/nav` 回显存储 id + `benchmark_status`，不回退 |
| 资产未构建 | 空态、`status=empty` | — | 现有空态 |
| admin | 读业务明细 403 | 可读写本人设置；无资产时 L3 用默认 200 点日历窗口例外 | 业务端点 403 |
| 跨用户 | A 不影响 B | — | 资源越权 404 |

统一：200 + `missing/null` + 文案；禁止 0 冒充、500、自动换基准。

### 6.1 missing / 错误码

| 码 | 类型/严重度 | 位置 | 是否触发 `degraded` | 含义 |
|---|---|---|---|---|
| `BENCHMARK_CATALOG_MISSING` | missing | 搜索/设置 | 是（无旧快照） | 目录从未成功同步 |
| `BENCHMARK_CATALOG_STALE` | warning | 搜索/看板 | 是（看板） | 本次同步失败，使用上一快照 |
| `BENCHMARK_CALENDAR_STALE` | missing | 看板/设置 | 是 | 日历落后最近已完成交易日 >10TD |
| `BENCHMARK_CALENDAR_DAY_GAP` | 点级 missing | 看板 | 是 | 资产有行但日历缺该交易日 |
| `BENCHMARK_INSTRUMENT_NOT_FOUND` | missing | 看板/设置 | 是 | 设置 id 不在目录 |
| `BENCHMARK_DATA_UNAVAILABLE` | missing + 422 | 看板/设置 | 是 | 无行情/覆盖不足 |
| `BENCHMARK_NO_OVERLAP` | missing | 看板 | 是 | 基准与窗口无交集（M-r3-04） |
| `BENCHMARK_STALE` | missing | 看板/设置 | 是 | 行情长期未更新 |
| `BENCHMARK_DELISTED` | missing | 看板/设置 | 是 | 已退市/终止/停发 |
| `BENCHMARK_BAR_MISSING` | 点级 missing | 看板 | 是 | 当日无行情 |
| `BENCHMARK_WINDOW_COVERAGE_LOW` | missing | 看板 | 是 | 当前 limit 下覆盖 <90% |
| `BENCHMARK_WINDOW_UNAVAILABLE` | missing | 搜索/设置 | 设置页提示 | 无资产表/无有效窗口，`can_set=false` |
| `BENCHMARK_L3_INSUFFICIENT_HISTORY` | missing | 搜索/设置 | 设置页提示 | 有效可绘制点 <20，`can_set=false` |
| `ASSET_BLOCKED` | 点级 missing | 看板 | 是 | 该资产行为 blocked；行保留、值为 null |
| `CUM_RETURN_UNAVAILABLE` | missing | 看板 | 是 | 全窗口无正资产（M-r3-04） |
| `CUM_RETURN_PRE_BASE` | 点级 missing | 看板 | 否（仅点级） | D0 前，指数不可用 |
| `RETURN_CHAIN_BROKEN` | missing | 看板 | 是 | blocked 后收益链不可续 |
| `RETURN_BASE_ZERO` | missing/点级 | 看板 | 是 | 上一资产 ≤0，沿用上一 C（M-r3-04） |
| `PRICE_BASIS` | warning | 看板 | 否 | 价格/价格代理不含分红 |
| `UNKNOWN_BENCHMARK` | 422 错误码 | 指标/归因/净值/设置 | — | 显式参数/id 不在目录（沿用） |

`BENCHMARK_DATA_UNAVAILABLE` 的 422 用于“写入校验失败”；作为 missing 用于“读路径降级”。错误码表补 `user_message="该基准暂无可用行情"`、`what_to_do="换一个基准或联系管理员同步行情"`。

## 7. 看板三线接口（API-085 扩展）

### 7.1 端点与参数

`GET /api/v1/assets/chart?limit=200`

- `limit` 1~500，默认 200；单位 = **可绘制交易日点数**（High-r2-03）。
- 服务端从最新资产行向前回溯，累计**可绘制点**（`on_axis=true ∧ !blocked ∧ (total_assets_units>0 ∨ C carry 非空)`）达到 N 即停；`window_start` 为最旧点日期。该谓词与 `n_points`、L3 `expected` 完全一致（M-r3-10）。
- 返回的 `points[]` 覆盖 `[window_start, 最新资产日]` 内的**全部资产行**（交易日、blocked、节假日、零资产），每条带 `on_axis`；`blocked`/节假日不占 `limit` 名额，但必须在原始表可见；`n_points = min(limit, count(可绘制点))`。
- 日历内部缺日时，该资产行仍 `on_axis=true`，点级 `BENCHMARK_CALENDAR_DAY_GAP`（M-r3-05）。
- 不提供 `benchmark` 覆盖参数（D-9：看板只看用户设置）。
- 读路径只读 `asset_daily`、`market.daily_bar`、`market.instrument`、`user_setting`；零第三方。

### 7.2 响应与顶层状态

```json
{
  "status": "degraded",
  "degraded_reasons": [
    {"code": "ASSET_BLOCKED", "scope": "row", "message": "2026-10-15 资产数据被阻断"},
    {"code": "BENCHMARK_BAR_MISSING", "scope": "point", "message": "2026-10-16 基准无行情"}
  ],
  "blocked": [
    {"date": "2026-10-15", "label": "10-15", "reason": "持仓行情缺失，资产行被阻断"}
  ],
  "missing": [
    {"field": "benchmark", "code": "BENCHMARK_BAR_MISSING", "reason": "基准部分交易日无行情", "what_to_do": "换基准或等待行情同步"}
  ],
  "warnings": [
    {"code": "PRICE_BASIS", "message": "基准为价格序列，不含分红"}
  ],
  "points": [
    {
      "date": "2026-10-15",
      "label": "10-15",
      "on_axis": true,
      "v": null,
      "amount_label": null,
      "cum_return_label": null,
      "cum_return_index": null,
      "benchmark_value_label": "3850.25",
      "benchmark_index": "99.80",
      "total_index": null,
      "cashflow": null,
      "cashflow_direction": "blocked",
      "pre_base": false,
      "blocked": true,
      "status": "blocked",
      "missing": [{"field": "asset", "code": "ASSET_BLOCKED", "reason": "资产数据被阻断"}]
    }
  ],
  "n_points": 200,
  "table_row_count": 201,
  "base_date": "2026-06-02",
  "base_label": "2026-06-02",
  "benchmark": {
    "instrument_id": "idx:000300",
    "code": "000300",
    "name": "沪深300",
    "kind": "index",
    "return_basis": "price",
    "price_precision": 2,
    "source": "user",
    "status": "ok",
    "is_proxy": false
  },
  "chart_definition_version": "chart-1.0",
  "build_state": "current",
  "definition_version": "2.9",
  "data_as_of": "2026-12-19"
}
```

**顶层 `status` 定义（用户决策）**：

| 值 | 条件 | HTTP |
|---|---|---|
| `ok` | 无任何降级原因 | 200 |
| `degraded` | 命中下列任一：窗口内有 blocked 资产行；基准任一点无行情；基准 `status != ok`；`RETURN_CHAIN_BROKEN`；`RETURN_BASE_ZERO`；`CUM_RETURN_UNAVAILABLE`；`BENCHMARK_NO_OVERLAP`；`BENCHMARK_CALENDAR_STALE`；`BENCHMARK_CALENDAR_DAY_GAP`；`BENCHMARK_WINDOW_COVERAGE_LOW`；`BENCHMARK_CATALOG_STALE`；`B_D0<=0` | 200 |
| `empty` | 资产未构建/窗口无点（`n_points=0` 且无 blocked 行） | 200 |

- `degraded_reasons[]` 是**权威原因列表**：`{code, scope(row/point/series), message}`；前端提示文案直接取 `message`，不自行拼装。
- `blocked[]` 保留窗口内 blocked 行的日期/标签/原因；blocked 行同时保留在 `points[]`（`blocked=true`、`status="blocked"`）。
- `missing[]` 表示**数据缺失**（字段/序列/点）；`warnings[]` 表示**口径提示**（价格不含分红、历史别名代理、D0 前等），不单独触发 `degraded`。
- **HTTP 200 降级语义**：`degraded` 不是请求错误；响应体完整、可渲染，禁止用 4xx/500 表达数据缺口。
- `benchmark` 始终返回对象；`not_found`/目录未同步时 `name=null`，不返回 `benchmark=null`（L-r2-04）。

**点位字段**：

- `blocked` 行：`v/amount_label/cum_return_label/cum_return_index/total_index/cashflow=null`，`cashflow_direction="blocked"`，`status="blocked"`；基准列若可用则保留，不可用则 null。
- `pre_base` 行：`pre_base=true`、`status="pre_base"`，指数字段 null；可同时 `blocked=true`，此时 `status="blocked"` 优先。
- `n_points` = 可绘制点数（`!blocked && date>=base_date`，且至少一条线有值）；`table_row_count` = `points.length`（含 blocked/pre-base）。
- `cum_return_label` 2 位百分比；`cum_return_index` 2 位。
- `v`：**deprecated**，按旧口径“最近 N 个资产行（去 blocked）”独立算 min-max；新窗口因 blocked 不占名额而多出的更早行 `v=null`；OpenAPI 标 `deprecated`，加前端 grep/测试门禁。**删除版本 = chart-1.1 发布后的下一个 minor；责任人 = 前端开发工程师；删除条件 = 仓库内无 `\.v\b` 读取 + CI 检查绿**（L-01/L-r2-09/L-r3-10）。
- `base_date` 机器字段、`base_label` 展示字段（L-06）。
- `chart_definition_version` 与资产 `definition_version` 分开（L-02）。

#### 7.2.1 DTO 字段冻结（M-r3-04）

`AssetChartOut`：

| 字段 | 类型 | 必填/可空 | 说明 |
|---|---|---|---|
| `status` | enum `ok/degraded/empty` | 必填 | 顶层状态 |
| `degraded_reasons` | `[{code,scope,message}]` | 必填，可空数组 | 权威原因；前端提示文案取 `message` |
| `blocked` | `[{date,label,reason}]` | 必填，可空数组 | 窗口内 blocked 行（含节假日） |
| `missing` | `[{field,code,reason,what_to_do}]` | 必填，可空数组 | 数据缺失 |
| `warnings` | `[{code,message}]` | 必填，可空数组 | 口径提示（如 `PRICE_BASIS`） |
| `points` | `AssetChartPointOut[]` | 必填 | 全部资产行 |
| `n_points` | int | 必填 | 可绘制点数，`min(limit,count)` |
| `table_row_count` | int | 必填 | `points.length` |
| `base_date`/`base_label` | str \| null | 可空 | 无基期 null |
| `benchmark` | `BenchmarkRef` | 必填（对象） | 不可为 null |
| `chart_definition_version` | str | 必填 | 图表口径版本 |
| `build_state` | str | 必填 | 资产构建状态 |
| `definition_version` | str | 必填 | 资产口径版本 |
| `data_as_of` | str \| null | 可空 | 最新资产日 |

`AssetChartPointOut`：

| 字段 | 类型 | 必填/可空 | 说明 |
|---|---|---|---|
| `date`/`label` | str | 必填 | 日期/展示 |
| `on_axis` | bool | 必填 | 是否进图轴（节假日/非交易日 false） |
| `v` | str \| null | 可空，deprecated | 旧 min-max；blocked null |
| `amount_label` | str \| null | 可空 | 总额 2 位；blocked null |
| `cum_return_label` | str \| null | 可空 | 2 位百分比；blocked/断链 null |
| `cum_return_index` | str \| null | 可空 | 2 位；blocked/断链 null |
| `benchmark_value_label` | str \| null | 可空 | 目录精度；无行情 null |
| `benchmark_index` | str \| null | 可空 | 2 位；无行情 null |
| `total_index` | str \| null | 可空 | 2 位；blocked/D0 前 null |
| `cashflow` | str \| null | 可空 | blocked null |
| `cashflow_direction` | enum `in/out/none/blocked` | 必填 | blocked 为 `blocked` |
| `pre_base` | bool | 必填 | D0 前 |
| `blocked` | bool | 必填 | 资产阻断 |
| `status` | enum `ok/blocked/pre_base` | 必填 | 行状态（blocked 优先） |
| `missing` | `[{field,code,reason}]` | 必填，可空数组 | 点级原因（含 `ASSET_BLOCKED/BENCHMARK_BAR_MISSING/BENCHMARK_CALENDAR_DAY_GAP/CUM_RETURN_PRE_BASE`） |

`BenchmarkRef`：

| 字段 | 类型 | 必填/可空 | 说明 |
|---|---|---|---|
| `instrument_id` | str | 必填 | 存储 id（不回退） |
| `code`/`name`/`kind`/`return_basis` | str \| null | 可空 | 目录缺失时 null |
| `price_precision` | int \| null | 可空 | 2/3 |
| `source` | enum `default/user` | 必填 | 来源 |
| `status` | enum `ok/unavailable/stale/delisted/not_found/catalog_missing/catalog_stale` | 必填 | 统一枚举（L-r3-07） |
| `status_reason` | str \| null | 可空 | 原因 |
| `is_proxy` | bool | 必填 | 兼容字段 |
| `last_bar_date`/`coverage_pct` | str \| null | 可空 | 行情截至/覆盖（含 `%`） |

`v=null`、`amount_label`/`cashflow` 可空是**契约变更**：OpenAPI 标记 nullable，旧前端必须与 T-09 同批上线（§7.6）。

### 7.3 计算步骤

1. 读 `user_setting` + 目录，解析 `BenchmarkRef`（savepoint，失败降级）。
2. 读当前 `definition_version` 的 `asset_daily` 全历史轻量列（date/total/cashflow/status/daily_return/prev_total）。
3. 按 §7.1 回溯 N 个可绘制点，确定 `window_start`；取窗口内全部资产行（含交易日、节假日、blocked、pre-base、零资产）。
4. 计算累积收益链（§3.3），选 D0（§3.5）；blocked 后保持 null 至窗口末。
5. 读基准 `bar_symbol` 窗口内日线（`get_benchmark_bars`，缓存只读）；三线归一。
6. 汇总 `status/degraded_reasons/blocked/missing/warnings`；返回，不写库、不构建、不联网。

### 7.4 原始值表

| 列 | 字段 | blocked 行 |
|---|---|---|
| 日期 | `date` | 保留 |
| 总资产（原始） | `amount_label` | 「—（阻断日）」 |
| 累积收益（原始） | `cum_return_label` | 「—」 |
| 基准（原始） | `benchmark_value_label` + `price_precision` | 有则显示，无则「—」 |
| 总资产指数 | `total_index` | 「—」 |
| 累积收益指数 | `cum_return_index` | 「—」 |
| 基准指数 | `benchmark_index` | 有则显示，无则「—」 |
| 资金划转 | `cashflow` + `cashflow_direction` | 「—（阻断日）」 |
| 是否进图轴 | `on_axis` | 节假日/非交易日 `false`，行仍保留 |

caption 使用 `base_label`，写「**窗口内累积收益（基期起算）**；指数列基期 = {base_label} = 100」；图例同样加“窗口内/基期起算”，避免误解为“自开户累计”（L-r2-08）。禁止写死“首行日期”（M-05）；空值「—」+ 悬浮原因；禁止 0/前值填充。

### 7.5 失败态

| 情况 | HTTP | 响应 |
|---|---|---|
| 未登录 | 401 | 既有 |
| admin 读业务 | 403 | `ADMIN_CANNOT_READ_TRADES` |
| 资产未构建 | 200 | `status="empty"`、`n_points=0`、`build_state=missing` |
| blocked/基准缺失 | 200 | `status="degraded"` + reasons + 完整 points |
| 累积收益部分可用 | 200 | `status="degraded"` + 前半段 points + `RETURN_CHAIN_BROKEN` |
| `limit` 越界 | 422 | 既有 |
| DB 异常 | 500 | RFC 7807（不吞） |

### 7.6 前端契约（字段冻结，不改 frontend）

- **先读 `status`**：`degraded` 时展示顶部提示条，文案取 `degraded_reasons[].message`；`empty` 走空态；`ok` 不提示。
- 图只画 `on_axis=true` 且 `date>=base_date` 的点；blocked 行断开折线；基准/累积收益 null 也断线，不插值；`on_axis=false` 的节假日行只进原始表。
- 原始表渲染全部 `points`；blocked 行显示「—（阻断日）」；`pre_base` 行指数「—（基期前）」；点击 blocked 行显示 `blocked[].reason` / 修复入口。
- 只渲染后端 `*_label/*_index`；禁止 `Number/parseFloat/parseInt/toFixed` 参与业务值。
- 前端 TanStack key：`['assets','chart',limit]`；设置保存后 invalidate `assets/chart`、`metrics`、`attribution`、`nav`、`settings`。
- **发布顺序**：API-085 新字段与前端 T-09 同批上线；旧前端遇到 blocked 行 `v/amount_label=null` 可能渲染异常，不允许在旧前端在线时单独开启 blocked 返回；灰度阶段以 `status` 为准。
- 前端任务见 T-09~T-11（§14）。

## 8. 消费方改造

### 8.1 统一解析器与常量收敛

新增 `stock_platform.repositories.instruments.InstrumentRepository`（公共查询，docstring 说明不收 `user_id`）与 `stock_review.application.benchmark.resolve_benchmark(session, user_id, requested=None)`，返回：

```
BenchmarkRef {
  instrument_id, code, name, kind, return_basis, price_precision,
  bar_symbol, vendor_api, vendor_symbol,
  source(default|user), status, status_reason, last_bar_date, coverage_pct
}
```

规则：

1. `requested` 非空（仅指标/助手/调试）：L2 校验；未知 422 `UNKNOWN_BENCHMARK`；不回落。
2. 否则读用户设置；无行 → `DEFAULT_USER_BENCHMARK_ID` + `source=default`。
3. 有行 → 严格使用；目录缺失 `not_found`；行情缺失 `unavailable/stale/delisted`。
4. **任何情况下不替换成 `hs300_tr`**；只有 PUT/reset 改 id。
5. `bar_symbol`：别名 → 代理 ETF；`idx:*` → `idx:<code>`；ETF/个股 → 原代码。

常量收敛到 `stock_contracts.benchmark`：

| 常量 | 值 | 用途 |
|---|---|---|
| `DEFAULT_USER_BENCHMARK_ID` | `hs300_tr` | 从未设置时的默认 |
| `CALENDAR_BENCHMARK_ID` | `hs300_tr` | 日历语义，永不受用户设置影响 |
| `LEGACY_BENCHMARK_IDS` | 三值 | 兼容/seed |
| `BENCHMARK_KINDS/RETURN_BASES` | 枚举 | 校验/文案 |

**隐式回退收敛清单（M-09）**：

| 位置 | 处置 |
|---|---|
| `schemas.py` `NavOut.benchmark_id: str = "hs300_tr"` | 删除默认，改必填；router 始终解析后赋值 |
| `contracts/errors.py` `what_to_do` | 改为“使用目录内基准或用户设置”，不再指 `hs300_tr` |
| `stock_api/openapi_meta.py` 多处示例/描述 | 保留一个兼容示例；新增 typed id 示例；去掉“相对基准为 hs300_tr”描述 |
| `platform/models.py`、`repositories/users.py` 默认字面量 | 从 contracts 导入 |
| `metrics/datasets.py` `DEFAULT_BENCHMARK`、`_BENCHMARK_LIVE_PROXY` | 删除，改目录解析 |
| `metrics/presentation.py` 写死三只 ETF 代理 | 按 `return_basis/is_proxy` 动态 |
| 全仓 grep 门禁 | `hs300_tr` 只允许出现在 contracts/迁移 seed/测试/fixtures/文档 |

### 8.2 指标

- `_resolve_benchmark` 为空且 `benchmark_required` → 解析器结果，不用 `DEFAULT_BENCHMARK`。
- 允许集合扩为目录内可解析 id；未知仍 422。
- `load_viewset` 用 `BenchmarkRef.bar_symbol` + `get_benchmark_bars`；无数据 `BENCHMARK_MISSING`，200。
- `inputs_hash` 增加**标的级** `benchmark_fingerprint = hash(instrument_id, bar_symbol, last_bar_date, return_basis, price_precision)`；**不使用 `instrument.updated_at`、不使用全局 `catalog_version`**（M-r2-03/M-r3-01）。目录同步只改 `last_seen_at/name` 时指纹不变；只有语义字段或行情日期变化才失效。
- 数值算法不变（AC-21）。

### 8.3 归因

- `benchmark or "hs300_tr"` → 解析器；显式未知仍 422。
- `assumptions` 保留 `benchmark_id/benchmark_total_return_proxy`，新增 `benchmark_name/kind/return_basis/available`。
- `inputs_hash` 只含 `benchmark_id` + `benchmark_return_basis`（语义字段），**不含全局目录版本**；基准仅披露用途，不因目录每日同步而失效（M-r2-03）。
- 因子数值不变（AC-21）；缺失只影响披露。

### 8.4 净值 `/nav`

- `benchmark: str | None = None`；为空回显用户基准；显式传参 L2 校验。
- `NavOut.benchmark_id` 必填无默认；新增 `benchmark_name`（可 null）与 `benchmark_status`（`ok/unavailable/stale/delisted/not_found/catalog_missing/catalog_stale`，与 `BenchmarkRef.status` 同一枚举，L-r3-07）。
- **`not_found`/目录未同步（M-r2-09）**：回显**存储 id**（不替换默认）、`benchmark_name=null`、`benchmark_status=not_found/catalog_missing/catalog_stale`，HTTP 200；本期不计算对比；不 422、不回退。
- 本期不新增对比线；`/nav` 仍为区间单位净值，不改口径（AC-22）。

### 8.5 回合洞察

- `calendar`：固定 `CALENDAR_BENCHMARK_ID` + `get_daily_bars`。
- `bench_series`：用户基准 `bar_symbol` + `get_benchmark_bars`。
- 两者失败分别降级，不互相影响（M-11）。
- `benchmark_id` 进指纹/详情；设置变更后入队 `refresh_round_insights`。
- 文案动态名称 + `return_basis`。

### 8.6 星星助手

- `metrics_query`：空 → 用户基准；显式 → 目录校验；工具描述去掉 `hs300_tr` 示例。
- `nav` 工具：**日历语义**，固定 `CALENDAR_BENCHMARK_ID`，不跟收益基准；去掉 `DEFAULT_BENCHMARK` 字面量（D-10 待签）。
- 能力目录 `chat/catalog.py` 同步更新。
- 回答中的基准名/类型来自工具返回，不让 LLM 编造。

### 8.7 报告

- `report_build` 的 `benchmark=None` → `batch_metrics` 内部解析用户基准。
- 报告快照记录 `benchmark_id/name/return_basis`；缺失进 `data_quality.missing[]`，仍生成，不编造。
- 已生成报告不追溯（D-15）。

### 8.8 不跟用户基准（固定）

| 模块 | 处理 |
|---|---|
| Dashboard 交易日历 | `CALENDAR_BENCHMARK_ID` |
| 报告调度触发日 | 同上 |
| 交易旗标/交易列表 `late_annotated` | 同上（仅日历，不改 `flags_hash`） |
| 助手 `nav` | 同上（日历语义） |
| 板块权重基准 | `SECTOR_BENCHMARK_ID` 不变；UI 文案区分 |
| 持仓分类/估值 | `classify_symbol` 不变；`idx:` 不进持仓 |

### 8.9 缓存/指纹失效

| 数据 | 失效键 | 换基准后 |
|---|---|---|
| 指标 | `params_hash` 含 benchmark + 标的级 fingerprint（无 `updated_at`） | 仅基准行/行情变化时重算 |
| 归因 | `inputs_hash` 含 benchmark_id + return_basis（无目录版本） | 自动重算（数值不变） |
| 洞察 | `fingerprint` 含 benchmark_id | 失配 + 入队刷新 |
| 报告 | 生成时快照 | 不追溯 |
| 看板 | 无服务端缓存；`private, no-store` | 前端 invalidate |
| 设置 | `ETag=W/"version"` | bump |
| 旗标 | `flags_hash` | 不失效（仅日历） |

## 9. 数据源、接口边界与同步

### 9.1 读路径零第三方 + savepoint 降级

- `MARKET_LIVE_CACHE_READ_ONLY=true` 时只读缓存（[market_live.py L789-798](../../backend/packages/platform/src/stock_platform/market_live.py#L789-L798)）。
- 所有“可选信息”（目录行、状态、覆盖、基准 bars）包在 `async with session.begin_nested()`；异常 `rollback` 到 savepoint，置降级字段后继续，保证 200（M-06）。
- 主事务不因可选查询失败进入 aborted；状态计算也可用独立只读 session。
- 补“目录/行情查询抛异常仍 200”测试。

### 9.2 行情端口扩展（M-10）

`MarketDataSource` 新增：

```
async def get_benchmark_bars(bar_symbols: Sequence[str], start: date, end: date) -> Sequence[Bar]
```

- `AkshareMarketDataSource` / `CachedMarketDataSource` / `ReplayMarketDataSource` **全部实现**；`@runtime_checkable` 契约测试更新 `backend/tests/contract/test_market_source.py`。
- **测试替身（L-r2-10）**：`backend/tests/unit/platform/test_market_cache.py` 的 `StubMarketDataSource/FailingMarketDataSource/FlakyMarketDataSource` 同步实现 `get_benchmark_bars`；否则 `isinstance(..., MarketDataSource)` 会失败。契约测试参数化覆盖三适配器 + 替身。
- `Cached` 直接查 `market.daily_bar`，**不经过** `validate_symbols`，允许 `idx:` 键；不触发 fetch。
- `Replay` 从 fixtures `benchmarks` 读；历史别名回退现有 `benchmark` 段。
- `Bar.symbol` 返回 `bar_symbol`；指数 `return_units` 由相邻收盘派生（scale=8），首根 0。

### 9.3 指数数据源冻结（High-06）

锁定 akshare `1.19.1`（`pyproject` 约束 `>=1.16.72,<1.20`，`uv.lock` 1.19.1）。

| 项 | 冻结值 |
|---|---|
| 主源 | `ak.index_zh_a_hist(symbol=<code>, period="daily", start_date=YYYYMMDD, end_date=YYYYMMDD)`；列 `日期/开盘/收盘/最高/最低/成交量/成交额` |
| 备源 | `ak.stock_zh_index_daily(symbol=<vendor_symbol>)`；列 `date/open/high/low/close/volume` |
| vendor_symbol | 按 `vendor_api` 解释：主源 `index_zh_a_hist` 用纯 `<code>`；备源 `stock_zh_index_daily` 用 `sh<code>`/`sz<code>`；由 `sync-instruments` 写入目录，运行时不猜 |
| 写入 | `market.daily_bar`：`symbol=bar_symbol`（`idx:<code>`）、`adjust=""`、`close_units=close×1e6`、`return_units` 派生、`source="akshare_index"` |
| pull_range | `symbol=bar_symbol`、`adjust=""`、`adjust_version="index_v1"`、`source="akshare_index"`；**独立** `_load_ranges_index` 过滤 `index_v1` + 独立 `plan_fetch`，不复用固定 `""` 的 `_load_ranges`/`_store`（M-r2-08） |
| 回看 | `sync-market` 指数默认 `max(min_trade_date, today−3y)`；`sync-benchmark --start` 可回补更早 |
| 上限 | ETF/个股 eligible ≤100；指数 eligible 不设 100 cap，但全量指数 >5000 时告警；用户当前基准永不裁剪；`sync-market` 打印预计请求数（`--dry-run`） |
| 限速 | `BENCHMARK_SYNC_MAX_CONCURRENCY=2`、`BENCHMARK_SYNC_RATE_LIMIT_PER_SECOND=4`；重试 3 次指数退避；连续 403/429 熔断整批 |
| 失败 | 单标的失败跳过并输出；整批传输/结构失败保留旧缓存；不删除已有 bar |
| `sync-market` 分区 | 6 位数字 `bar_symbol`（含历史别名）→ `validate_symbols` + `sync_daily_bars`；`idx:` 前缀 → `sync_benchmark_bars`；**绝不混合校验** |
| `--symbols` | 接受 6 位代码与 `idx:` 前缀；按前缀分区；`idx:` 不进 `validate_symbols` |

> 附录 A 给出函数/列/映射/异常分类的冻结表；实现前用锁定版本做一次真实返回列名核对，若不符整批失败而非猜测。

### 9.4 同步命令

| 命令 | 作用 |
|---|---|
| `make sync-instruments` | 目录 upsert + tombstone（不含日线） |
| `make sync-market` | 持仓 + 默认 + 全部用户当前基准（含历史别名）+ eligible 子集；按 `bar_symbol`/`vendor_api` 分区 |
| `make sync-benchmark ARGS='--instrument idx:000300 --start 2024-01-01'` | 单基准目录+日线回补 |
| `make sync-market ARGS='--dry-run'` | 打印标的数、预计请求数、跳过的陈旧项 |

- 夜间 `sync-market` 的集合：

```
all_user_benchmarks = 全部用户 distinct benchmark_id（含 hs300_tr/zz500_tr/csi1000_tr）
stock_keys = 持仓 needs_quote
           ∪ {bar_symbol(x) | x ∈ all_user_benchmarks, bar_symbol(x) 为 6 位数字}
           ∪ {bar_symbol(default)} ∪ eligible(etf/stock)
index_keys = {bar_symbol(x) | x ∈ all_user_benchmarks, bar_symbol(x).startswith("idx:")}
           ∪ eligible(index)
```

- 分区依据是 `bar_symbol`/`vendor_api`，**不是 `kind`**：`zz500_tr` 虽 `kind=index`，但 `bar_symbol=510500` → 走 ETF/stock 路径，绝不写 `index_v1`（M-r3-07）。
- **目录前置筛选（2026-12-21 落地）**：`sync-market` 先读 `market.instrument`，持仓代码中 `is_active=false`（退市）或 `is_searchable=false` 的不发行情请求；目录未覆盖的代码（场外基金等）照常同步，同码仍有可用目录行则不跳过；`--dry-run` 输出跳过清单。
- **优先级（M-r2-04）**：`用户当前基准`（全部用户 distinct，含别名）**永不裁剪**；`持仓` 永不裁剪；cap 只约束 `eligible(etf/stock)`（≤100）；`eligible(index)` 不设 100 cap，但总量 >5000 时告警。
- **eligible 冻结规则（M-r2-12）**：
  - `eligible(index)` = 目录内全部 `is_active=true` 的指数（宽基/行业/主题统一纳入）；
  - `eligible(etf/stock)` = 持仓涉及的 ETF/个股 + 人工白名单（≤100）；
  - 用户设置的基准无论是否 eligible 都进入同步集合；
  - `--dry-run` 输出 `total / user_benchmarks / holdings / eligible_trimmed` 与被裁剪清单；同步 SLA 写进设置页说明。
- 去重、失败清单输出；同步失败保留旧缓存。
- 新基准必须先由运维同步（L3 只读缓存）；这是硬约束的显式结果（D-4）。

### 9.5 replay

- `fixtures/market/quotes.json` 增加 `benchmarks: { "<instrument_id>": [...] }`；历史别名继续用 `benchmark` 段。
- 金标/replay 测试不联网、不读时钟（注入 FrozenClock）。

## 10. 迁移、RLS、权限、审计

### 10.1 迁移 `0038_benchmark_instrument`

（head `0037`。）

1. 新建 `market.instrument`（含 `miss_count/first_miss_at`、`vendor_*`、tombstone 列）、`market.instrument_sync_state`（PK `dataset_key`；含 `status/previous_entity_count/tombstone_count/missing_but_active_count/guard_*/guard_override*`）。
2. seed 3 条历史别名。
3. **不新增** `asset_daily.oversell_units`（M-01）。
4. `platform.user_setting` 增加 `benchmark_source varchar(8) not null default 'default'`、`benchmark_set_at timestamptz null`。
5. 回填：`UPDATE platform.user_setting SET benchmark_source='user', benchmark_set_at=updated_at WHERE benchmark_id <> 'hs300_tr'`（M-07）。
6. 授权：`market` 两表 `GRANT SELECT,INSERT,UPDATE,DELETE TO stock_app`、`GRANT SELECT TO stock_backup`（沿用 0011）；`user_setting` RLS 不变（0002）。
7. `platform.schema_version=0038_benchmark_instrument`。
8. downgrade：删两表 + `user_setting` 两列；`market` 可重建。

模型同步：`market_models.py` 新增两 ORM；`platform/models.py` `UserSetting` 两列；`alembic check` 无漂移。

### 10.2 RLS 与角色

- `market.instrument/instrument_sync_state` 无 RLS、无 `user_id`，与 `market.daily_bar/sector` 一致；写只走 CLI。
- `user_setting` 既有 RLS（0002）不变；仓储显式收 `user_id`。
- `InstrumentRepository` 公共查询显式 docstring 例外（同 `SectorRepository`）。

### 10.3 权限

| 场景 | 规则 |
|---|---|
| 普通用户 | 搜索/读写本人基准 |
| admin 本人设置 | 可读写（现有测试允许）；无 `asset_daily` 时 L3 用“目录 + 默认 200 点日历窗口”例外（M-r3-08） |
| admin 读业务明细 | `/assets/chart`、`/metrics`、`/attribution` 等 403 |
| admin 读他人基准 | 无此端点；不存在“他人基准偏好”读取 |
| 跨用户 | `user_setting` RLS；A 不影响 B；资源越权 404 |

AC-19 与产品 v0.2 一致（D-7 已按产品修正）。

### 10.4 审计

- `settings.benchmark.change` / `settings.benchmark.reset`：actor、request_id、IP hash、from/to、from/to source、`source_change`、`catalog_version`（未同步为 null）、`availability`、`coverage_window`。
- `default→user` 与 `user→user` 共用 change 事件，靠 `source_change` 区分（L-12）。
- `instrument_sync.guard_override` 单独审计：操作人、原因、前后数量、墓碑数（L-r3-05）。
- 不记录行情数值/敏感信息。

## 11. 缓存、性能与失败态

### 11.1 缓存

| 层 | 策略 |
|---|---|
| 设置 | ETag/version；基准变更 bump |
| 看板 | `Cache-Control: private, no-store`；前端失效 |
| 指标 | `params_hash` 含 benchmark + 标的级 fingerprint（无全局目录版本） |
| 归因 | `inputs_hash` |
| 洞察 | 指纹 + 入队刷新 |
| 报告 | 快照不追溯 |
| 目录 | 不做进程缓存；PK/搜索 2 SQL |
| 行情 | `market.daily_bar/pull_range`；只 CLI 写 |

### 11.2 失败态

| 失败 | 表现 |
|---|---|
| 目录未同步 | 搜索 200 空 + missing；写入 422；默认别名仍可用 |
| 目录查询异常 | savepoint 回滚 → `status=unavailable`，200 |
| 基准 bars 缺失 | 200 + 基准线 null + missing |
| 累积收益断链 | 200 + `cum_return_*` null + `RETURN_CHAIN_BROKEN` |
| 日历陈旧 | 200 + `BENCHMARK_CALENDAR_STALE` + 主轴退化 |
| 资产未构建 | `build_state=missing` |
| 同步失败 | 旧缓存/旧目录保留；CLI 失败清单 |
| 并发/幂等 | 409 / replay |
| 未知基准 | 422 `UNKNOWN_BENCHMARK` |

### 11.3 性能

产品预算：200 点 P95 ≤500ms；500 点 P95 ≤1.5s。

| 端点 | SQL | 目标 |
|---|---|---|
| `GET /assets/chart` | 4~5 | 200 点 ≤500ms、500 点 ≤1.5s |
| `GET /benchmarks/search` | 2 | ≤120ms（20 候选） |
| `GET /settings` | +2 | ≤100ms |
| `PUT /settings/benchmark` | 3+audit+enqueue | ≤150ms |

- 资产全历史只取轻量列；O(n) 复利；10 年 ~3600 行。
- **SQL 预算计入 `build_state`/prefs/as_of（M-r2-11/M-r3-06）**：`build_state` 只读资产构建状态 + market prefs，不触发行情。**拆分判定阈值**：单次 `_build_state_view` P95 >20ms 或 >2 条 SQL 时，拆为轻量只读 `chart_state`（只返回 `build_state/data_as_of/definition_version`）；否则复用现有实现。T-06 必须在压测报告记录该数值，不能只写“条件式”。
- `limit=500` 时按“可绘制点”回溯，实际读取资产行可能 >500（blocked 不占名额）；压测按实际读取行数跑。
- 搜索候选 bars 一次 `GROUP BY`；覆盖应用层计算；失败候选单独降级。
- 若 P95 超预算，再加**版本化短 TTL 缓存**：key=`(user_id, definition_version, settings.version, benchmark_fingerprint, limit)`，TTL 60s；多实例只降低命中率，不影响正确性（M-18）。
- 不允许 N+1；不允许读路径联网。

## 12. 测试、金标与验收映射

### 12.1 分层测试

| 层 | 文件（建议） | 覆盖 |
|---|---|---|
| core | `test_cumulative_return.py` | `P/r/C`、2 位舍入、D0 前、零期初、负值防御、blocked 断链 |
| core | `test_benchmark_index.py` | 三线归一、base 选择、null |
| review | `test_benchmark_resolver.py` | 优先级、不回退、not_found/unavailable、标的级 fingerprint |
| api | `test_api_163_benchmarks.py` | 搜索 happy/空/歧义/特殊字符/目录缺失/候选失败/越权；L3 短历史/blocked 反例 |
| api | `test_api_056_benchmark.py` | 设置/reset/CAS/幂等/L2/L3/source 变化/跨用户；window=200/500 |
| api | `test_api_085_chart_lines.py` | 三线、D0、原始值、`v` 兼容、长假、blocked 行/节假日 `on_axis`、`status=degraded`、部分可用、limit 点数、`CUM_RETURN_UNAVAILABLE`/`BENCHMARK_NO_OVERLAP` 必降级、日历内部缺日 |
| api | 既有回归 | `test_api_085_assets_chart.py`、`test_api_055_096_settings.py`、`test_api_032_nav.py` |
| integration | `test_benchmark_consumers.py` | metrics/attribution/nav/insights/chat/report 同源；目录同步不改指纹 |
| integration | `test_benchmark_calendar_invariance.py` | 日历/调度/板块不漂移 |
| integration | `test_benchmark_isolation.py` | RLS、admin 业务 403、admin 无资产时 PUT 本人设置（默认 200 点 L3 例外） |
| integration | `test_benchmark_sync_tombstone.py` | 普通标的连续 2 次缺席 → delisted；**完整目录两次同步后 3 条别名仍在市/miss_count=0**；60% 子集整批失败；`guard_override` 审计放行 |
| contract | `test_market_source.py` | `get_benchmark_bars` 三适配器 + Stub/Failing/Flaky |
| 契约 | `make api-check/sdk/api-snapshot` | API-056/085/163、新错误码/字段 |

必补反例：
- 主轴/收益：国庆/春节无断点；节假日划转不产生收益（§12.2）；blocked+入金；blocked+超卖；零期初。
- L3：40 天历史 ETF/200 点窗口必须 `can_set=false`；40 天 blocked + 基准覆盖 200 个可绘制点必须 `can_set=true`；**3 天账户 + 3 天 ETF → `can_set=false`（`BENCHMARK_L3_INSUFFICIENT_HISTORY`）**；日历 16:30 前落后 1TD **不**降级、17:00 后仍落后 1TD **不**降级（阈值 10TD）、落后 11TD 才降级；无资产表 `can_set=false`（admin 例外除外）。
- 看板：blocked 行在原始表且 `status=degraded`；blocked 前有值后 null 的前半段保留；20 blocked + 10 节假日时 200/500 点仍足额。
- 目录/同步：60% 子集目录整批失败；完整目录连续同步 2 次 → 3 条别名仍 `is_active=true/miss_count=0`；60% 子集 + `guard_override` 审计放行；cap 超限不裁剪用户基准；`index_v1` 第二次同步不重复拉 3 年；设置 `zz500_tr` → 进入 stock 同步集合、不写 `index_v1`。
- 缓存：目录同步只改 `last_seen_at/name` → 指标/归因指纹不变；`last_bar_date` 变化 → 指纹变化。
- 看板：日历内部缺 1 天 → 该资产行 `on_axis=true` + `BENCHMARK_CALENDAR_DAY_GAP` + `degraded`；blocked 落在节假日 → 行在 `points[]`/`blocked[]`、`on_axis=false`。
- `/nav`：`not_found`/目录未同步 → 200 + 存储 id + `benchmark_status`，不回退。
- 对账：`GET /nav?from=D0&to=窗口末`，先比 `twr_daily`（scale=8），nav 归一为第二证据；同日期逐日 ≤1bp + 差异清单；记录 GET 写 `nav_daily` 的副作用。

### 12.2 金标/手算

**累积收益向量**

| 日期 | 总资产 | CF | r | C | 累积收益指数 | 总资产指数 | 基准指数 |
|---|---|---|---|---|---|---|---|
| D0 | 100000.00 | 0 | — | 0.00% | 100.00 | 100.00 | 100.00 |
| D1 | 101000.00 | +5000.00 | -4.0000% | -4.00% | 96.00 | 101.00 | 101.00 |
| D2 | 99000.00 | 0 | -1.9802% | -5.90% | 94.10 | 99.00 | 100.00 |

- D1：`P=101000−5000=96000`，`r=96000/100000−1=-4%`；D2：`r=99000/101000−1=-1.980198%`，`C=0.96×0.980198−1=-5.9010%` → `-5.90%`，指数 `94.10`。
- 与 `daily_return`（scale=8）对账：D1/D2 差 ≤1bp；**不得**用 `daily_return_pct` 复算（L-r2-05）。

**零期初向量（命名修正 C-3）**：`R0=0`（基期前，不入图）、`R1=100000`（基期 D0）、`R2=101000` → `C=+1.00%`，指数 `101.00`；R0 在原始表「—（基期前）」。这里的 D0 只指基期，R0 不是 D0。

**blocked 向量（用户决策）**：D1 blocked + 入金 10000，D2 恢复 → D1 点保留在 `points[]`（`blocked=true`、金额/划转 null），D1 起 `C=null` 至窗口末，`RETURN_CHAIN_BROKEN`、顶层 `status=degraded`；不得出现 `C` 跳升，也不得删掉 D1 行。

**节假日划转向量（M-r2-06）**：D0=09-30 总资产 100000；10-02（节假日，资产行存在）转入 50000 → 150000；10-09 无交易 150000。按“上一资产行”：10-02 `r=0`、10-09 `r=0`、`C=0`；按“上一交易日”会错误得到 `r=+50%`。

**精度**：`cum_return_label` 与 `cum_return_index` 都从同一 `daily_return`（scale=8）链计算；AC-02 容差 ≤0.01（L-05）。

### 12.3 AC 映射（AC-01~AC-25 + D-AC-10~D-AC-14）

| AC | 设计落点 | 自动化 |
|---|---|---|
| AC-01 三线/徽标/无“净资产” | §7.2/§4.7 | chart + 前端验收 |
| AC-02 D0=100 与逐日复利 | §3.3/§3.6/§12.2 | core golden + API |
| AC-03 原始表原始值+指数列 | §7.4 | API golden |
| AC-04 划转点仅总资产/阻断日不画 0 | §3.8 | API + 前端 |
| AC-05 长假无节假日断点 | §3.4 | chart 反例 |
| AC-06 base_label/无基期 null | §3.5/§7.2 | API |
| AC-07 blocked+入金 | §3.3.5 | core+API |
| AC-08 blocked+超卖 | §3.3.5 | core+API |
| AC-09 零期初 | §3.3.3/§12.2 | core+API |
| AC-10 降级矩阵（含部分可用） | §3.5/§6 | API |
| AC-11 切窗口基期同步/点单位 | §3.5/§7.1/§7.3 | API |
| AC-12 行情时段回归 | §5.2 | 既有测试 |
| AC-13 搜索并列/特殊输入 | §4.3 | search |
| AC-14 不存在/目录未同步 | §4.3/§4.4 | search + PUT |
| AC-15 L3 覆盖/新鲜/窗口/日历陈旧 | §4.4 | search + PUT（短历史/blocked 反例） |
| AC-16 设置后出线/回显 | §5.2/§5.3 | e2e |
| AC-17 退市重同步 delisted | §4.2/§4.5 | tombstone test；**默认别名豁免，普通标的 2 次缺席（D-18）** |
| AC-18 来源标签 | §5.3 | settings |
| AC-19 权限/隔离 | §10.3 | isolation |
| AC-20 搜索性能/候选失败 | §4.3/§11.3 | perf + failure |
| AC-21 指标/归因跟随 | §8.2/§8.3 | consumers |
| AC-22 `/nav` 无隐式默认 | §8.4/§8.1 | nav |
| AC-23 缺基准 200 | §8.2/§11.2 | metrics |
| AC-24 板块/日历不漂移 | §8.8 | invariance |
| AC-25 未知 422/无残留回退/零口径 | §8.1/§7.6 | grep + tests |
| D-AC-10（设计补充）指数基准 replay e2e | §9.2/§9.3 | contract/e2e |
| D-AC-11（设计补充）blocked 行可见 + `status=degraded` | §7.2/§7.4 | chart API |
| D-AC-12（设计补充）基准缺日不删点、`status=degraded` | §7.2/§3.9 | chart API |
| D-AC-13（设计补充）`limit` 为点数、200/500 足额 | §7.1 | 例外：账户有效可绘制点 < limit；零资产但 C carry 有值计为可绘制点；`n_points<=limit` |
| D-AC-14（设计补充）顶层 degraded 完整性 | §7.2 | `CUM_RETURN_UNAVAILABLE`/`BENCHMARK_NO_OVERLAP`/`RETURN_BASE_ZERO` 必须 `degraded`；`CUM_RETURN_PRE_BASE`/`PRICE_BASIS` 仅点级/warning |

### 12.4 明确 SKIP

- Wind/万得全A、真实全收益指数：D-12。
- 基准历史分段、报告追溯：D-14/D-15。
- `/nav` 口径统一：本期只做对账实验（D-11）。
- 前端三线/表格/设置页：T-09~T-11；本设计只冻结字段与口径。
- 生产行情供应商可用性：本地/replay 验证，生产另走发布清单。

## 13. 待签项（D-1~D-18）

> **编号说明（L-r2-01）**：一律以产品 v0.2 表格为准；首次评审的“D-9 复权/分红”在本版是 **D-5**，本版 **D-9 是显式 benchmark 覆盖**，签字时勿混。
>
> 设计已按下列推荐冻结口径；签字前不进入实现。

| ID | 结论（设计采用） | 状态 |
|---|---|---|
| **D-1** 累积收益定义 | 采用产品 v0.2 §4.2：链式 TWR、`100×(1+C)`、D0 共同首个有效交易日、原始值百分比；实现锚点“上一资产行（含节假日行）”。**建议产品替换文本**：`V_{t−1}` = 上一个资产行（含节假日行）的总资产，即后端 `prev_total_assets_units`；AC-02 以 `daily_return`（scale=8）为准。blocked 行保留可见 + 断链后整段 null、断链前保留，一并签 | **待签（产品+技术负责人）** |
| D-2 主轴 | 交易日；单位=可绘制点 | 待签 |
| D-3 L3 | 90% / `window`=可绘制点数（默认 200，最大 500）/ 分母绑定用户实际资产窗口、从窗口首起算 / `MIN_L3_DAYS=20` / 新鲜锚“最近已完成交易日−5TD” / 日历落后 `>10TD` 才降级（16:30 前=上一交易日）/ 无资产表 `can_set=false`（admin 例外） | **待签（产品）**，按 H-r3-02/M-r3-03 重新签 |
| D-4 可设范围 | 用户当前基准 + 持仓 + eligible（全部指数 + ETF/个股白名单）+ 本地已同步；其余“数据未准备”；不接 API 内拉取 | 待签（产品+运维） |
| D-5 复权/分红 | **本期只支持价格/价格代理**（`total_return` 枚举保留但不可达）；价格基准与账户含分红存在系统性偏差；若产品要求全收益，需另立数据源任务 | **待签（产品）** |
| D-6 `hs300_tr` 代理 | 保留，标“价格代理（不含分红）”，新用户首屏显著展示；默认不改名 | **待签（产品）** |
| D-7 admin | admin 管本人设置；读业务 403；无读他人入口；无资产时 L3 用默认 200 点日历窗口例外 | 待确认（M-r3-08） |
| D-8 `v` 保留期 | 1 个发布周期，deprecated；删除版本 = chart-1.1 后下一个 minor，责任人前端开发工程师，CI 无 `v` 读取证据 | 待签 |
| D-9 显式 benchmark 覆盖 | 指标/助手/调试允许；看板不允许 | 待签（技术负责人） |
| D-10 助手 nav | 日历语义，固定 `CALENDAR_BENCHMARK_ID` | 待签（产品） |
| D-11 对账门禁 | 按 §3.3.6 步骤：`GET /nav?from=D0&to=窗口末&benchmark=<id>` → 优先比 `twr_daily`（scale=8），nav 归一为第二证据 → 同日期 ≤1bp + 差异清单；明确 GET 写 `nav_daily` 的副作用；不做全链硬门禁 | 待签 |
| D-12 万得全A | 不支持；搜索不到即不可设 | 待签（产品） |
| D-13 未设置画默认 | 三线 + 「系统默认」 | 待签 |
| D-14 历史分段 | 不做；API-056 文案改“当前单值” | 待签 |
| D-15 报告追溯 | 不追溯 | 待签 |
| D-16 行情时段文案 | 只记录，不改行为 | 待签 |
| D-17 归一窗口 | 默认 200 点，可选 500 点；不做全部/自定义；单位与 `limit` 一致 | 待签 |
| D-18 产品矩阵/AC-17 措辞 | 产品矩阵第 3 行改为“断链前保留、断链后 null”；AC-17 默认别名豁免，普通标的按连续 2 次缺席（或上游显式退市信号） | 待签（产品书面） |

已关闭：OQ-9（改累积收益后不依赖 `nav_daily`）、OQ-11（类型化 id）、r3 的 H-r3-01/H-r3-02 与 High-r2-01/02 残余。

## 14. 实施任务（本轮不执行）

| 任务 | 内容 | 依赖 |
|---|---|---|
| T-01 | contracts 常量/枚举 + core `compound_returns`/归一化 + 单测 | 无 |
| T-02 | 迁移 0038 + ORM（instrument/sync_state/user_setting 两列/回填） | T-01 |
| T-03 | `InstrumentRepository` + `sync-instruments` upsert/tombstone（legacy 豁免）/完整性守卫/`guard_override` + seed/replay | T-02 |
| T-04 | `get_benchmark_bars` 三适配器/替身 + `index_v1` 独立覆盖 + `sync-benchmark` + `sync-market` 按 `bar_symbol` 分区/限速/cap/别名路由 | T-02/T-03 |
| T-05 | `resolve_benchmark` + API-055/056/163 + L3 新口径（20 点下限/10TD/最近已完成交易日/admin 例外）+ 审计/幂等/savepoint | T-03 |
| T-06 | API-085 三线/原始值/`status=degraded`/blocked 行可见/`limit` 点数/`v` 兼容 | T-01/T-05 |
| T-07 | 指标/归因/净值/洞察/助手/报告 + 日历固定 + 隐式默认收敛 | T-05 |
| T-08 | 测试矩阵/金标/契约快照/SDK/API-Catalog/AGENTS | T-06/T-07 |
| T-09 | 前端 `TrendChart` 三线、blocked 行/断点、`status` 提示条、原始表、图例/图注、a11y | T-06 |
| T-10 | 前端设置页“行情时段与基准”搜索/状态/来源标签/同步 SLA 说明 | T-05 |
| T-11 | 前端零口径门禁 + 缓存失效 + 移动端 | T-09/T-10 |

## 15. 文档同步清单

- `docs/architecture/v2/API-Catalog.md`：API-055/056/085 扩展/重定义；API-163 新增；§3 `BENCHMARK_DATA_UNAVAILABLE`；§6 **AC-01~AC-25 + D-AC-10~D-AC-14**；API-056 文案“当前单值，无历史分段”。
- `contracts/openapi.json` + `make sdk`。
- 根 `AGENTS.md`：基准口径小节（typed id、不回退、日历不跟随、累积收益口径）。
- `docs/DATABASE.md`：新表/列/回填/重建。
- `docs/DEV-PLAN-v2.md`：范围、SKIP、`/nav` 统一待办。
- `frontend/apps/web/AGENTS.md`：三线字段/零口径/缓存失效（前端团队）。
- 本设计 v1.3：High 专项复核后回填 D 签字与遗留。

## 16. 风险与回滚

| 风险 | 缓解 |
|---|---|
| 指数接口/列名变化 | 锁定 1.19.1 + 主备源 + 整批失败保留旧目录；附录 A；T-04 硬进入条件为真实调用核对 |
| 退市标的被删 / 默认别名误杀 | tombstone 只作用于非 legacy 行；legacy/seed 永不计数；80% 完整性守卫 + 连续 2 次缺席；两次同步别名在市的测试 |
| L3 假通过/假拒绝 | 分母绑定用户实际资产窗口、从窗口首起算、blocked 不占点；`MIN_L3_DAYS=20`；短历史/blocked/3 天账户三反例 |
| blocked 行被静默丢弃 | `points[]` 保留 + `blocked[]` + `status=degraded`；前端提示条取 `degraded_reasons[].message` |
| blocked 假收益 | fail-closed null + `RETURN_CHAIN_BROKEN`；不做 carry；图注说明并给修复入口 |
| `limit` 点/行混用 | 统一为可绘制点数；200/500 与 L3/性能同单位；`v` 独立兼容 |
| 零期初不可用 | D0 取首个正资产交易日 |
| 隐式回退 | 删 `NavOut` 默认 + grep 门禁 + 契约测试 |
| 看板慢 | 轻量列 + O(n)；预算含 `build_state`；压测 10 年/500 点；必要时版本化 TTL 缓存 |
| 与 `/nav` 漂移 | 按 §3.3.6 对齐步骤；重叠日 ≤1bp + 差异清单；不硬门禁 |
| 目录未同步误判 | `instrument_sync_state` 判定，不看表是否为空 |
| 缓存每天全量失效 | 标的级 fingerprint，不用 `updated_at`/全局目录版本 |
| 日历 16:30 前误降级 | 陈旧锚“最近已完成交易日” + 10TD 阈值；10:00/17:00 测试 |
| 同步 cap 挤掉用户基准 | 用户基准/持仓永不裁剪；cap 只约束 eligible；输出裁剪清单 |
| 迁移回填错 | 只回填 `benchmark_source`，条件明确；`alembic check` |

回滚：API-056/163 下线入口，`benchmark_id` 回只读；API-085 新字段 additive，旧 `v` 保留；迁移 downgrade 删除新表/两列；`market` 可再生；用户基准保留在 `benchmark_id`，不再消费。

## 附录 A：akshare 指数接口冻结表（实现前核对）

| 项 | 冻结 |
|---|---|
| 版本 | akshare `1.19.1`（`uv.lock`）；`pyproject` `>=1.16.72,<1.20` |
| 目录-指数 | `index_stock_info()`；**实测列名 `index_code/display_name/publish_date`**（2026-12-21 核对，732 条）；列名不符整批失败 |
| 目录-ETF | `fund_etf_fund_daily_em()`；列 `基金代码/基金简称`（`fund_etf_spot_em` 的 `push2delay.eastmoney.com` 被 WAF 断开，2026-12-21 实测改源，1736 条） |
| 目录-A股 | `stock_info_a_code_name()`；代码/名称 |
| 日线-主 | `index_zh_a_hist(symbol, period="daily", start_date, end_date)`；中文列 `日期/开盘/收盘/最高/最低/成交量/成交额` |
| 日线-备 | `stock_zh_index_daily(symbol="sh000300")`；英文列 `date/open/high/low/close/volume` |
| 代码映射 | `vendor_symbol` 按 `vendor_api`：主源 `index_zh_a_hist` → 纯 `<code>`；备源 `stock_zh_index_daily` → `sh<code>`/`sz<code>`；运行时不推断 |
| 数值 | `close` → `Decimal(str(x))` → `close_units scale=6`；NaN/空 → fail-closed |
| 返回 | `return_units` 由相邻 `close_units` 派生 scale=8；首根 0 |
| 错误 | 传输失败重试 3 次；403/429 连续 2 次熔断整批；结构不符整批失败 |
| 限速 | 全局 4 req/s、并发 2；与板块同步共用令牌桶思路 |
| 区间 | 默认 3 年；`--start` 回补；`_load_ranges_index` 过滤 `adjust_version="index_v1"` 避免重复拉取 |
| 核对状态 | **目录三源已真实核对（2026-12-21）**：index 732 / etf 1736 / stock 5583，三批 `status=ok`；日线主/备源仍待真实调用核对，不符则整批失败，不得猜测 |

---

**文档信息**：v1.3，2026-12-20；依据产品 v0.2 与 r1/r2/r3 评审报告。r3 的 2 个 High、High-r2-01/02 残余与 12 Medium/10 Low 已关闭；High 专项复核通过前不进入 T-02/T-03/T-05/T-06 编码。本轮未修改代码/前端，未 commit/push。
