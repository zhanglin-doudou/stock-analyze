# 认知策略 P0/P1 实施任务拆分（v1.9）

> 状态：v1.9（2026-12-18）。P0 设计冻结，代码在后端工作区 `feat/cognitive-strategy-p0` 分支（`d975448`、`13597e3`（原 62cc56f 重写后），未 push）；**P0 分支合并测试基线后启动 16a；合并前只做契约/迁移草稿、不联调**。P1 产品基线为 [PRD v2.3 对齐版](../prd/cognitive-strategy-skill.md)，设计基线为 [P1 开发设计 v1.5](../architecture/2026-12-18-cognitive-strategy-p1-design.md)。
>
> 设计依据：[认知策略 P0 技术设计 v1.3](../architecture/2026-12-18-cognitive-strategy-data-design.md)、[认知策略 P1 开发设计 v1.5](../architecture/2026-12-18-cognitive-strategy-p1-design.md)。本文不再单独解释口径，公式/列清单以设计为准。
>
> 阶段：P0 本期必须；P1 同批可后置；P2 后续。执行：串行=等前置；并行=可同时。
>
> 2026-12-28 注：人物画像重构（期间仅半年度/年度/自定义、LLM 短评入快照、通用 `prompt_template`、页面 4 模块/年度卡片、`PeriodInput` 半年度）已单独拆分为 [2026-12-28-persona-redesign-tasks.md](2026-12-28-persona-redesign-tasks.md)（T-PR-00~11）；原 T-CS-17a/19 中画像相关范围由该文件承接，评估/规则/对比（T-CS-16*/17b）不变。
> 本文只做拆分；不改代码、不 commit。T-CS-00 复审通过前，01/03 暂停，02 保持未启动（仅条件放行）。

## 1. 总表

| ID | 任务 | 依赖 | 产出 | 验收 | 负责角色 | 阶段 | 执行 |
|---|---|---|---|---|---|---|---|
| T-CS-00 | v1.3 复审与口径冻结 | 设计 §0/§10 | 复审记录；H1~H9 签署；B/M/minor 关闭确认 | H1~H9 有结论；3 B、5 M、6 minor 有处置 | 后端 + 测试 + 技术负责人 | P0 | 串行（先于全部） |
| T-CS-01 | 迁移 0033 与仓储骨架 | 00；设计 §5.1/§6/附录 A | 三新表 + `asset_build_state` H7 列（`holdings_status` 枚举，复用既有 `definition_version`）；RLS；索引；模型/仓储；SCD2 预加载方法 | 迁移升降级；downgrade 恢复 `schema_version=0032`；RLS 覆盖；完整列清单落地；blocked 0+status；`orphan` 枚举；无重复 `asset_definition_version` 列 | 后端 | P0 | 00 后串行 |
| T-CS-02 | 唯一重放 helper 抽取（条件放行） | 00（H1 冻结）；设计 §3.2/§3.3 | `stable_order`、`avg_cost_units`、`PositionReplay`、`position_values`；合并 `_position_states`；NAV helper 委托；holdings/cost 域 3 处重放迁移；core 权重函数 | 旧实现逐分对拍；无第三套顺序/公式；`hhi_indices/top_k_share` 复用；core 100% 覆盖 | 后端 | P0 | 可与 01 并行；H1 未签则暂停 |
| T-CS-03 | 持仓/暴露/快照投影与行业 PIT | 01、02；设计 §3.1~§3.5/§4.2 | 同一次资产重放产出 holding/exposure/snapshot；行业时间轴；PIT 状态；blocked/stale 日期语义；snapshot 行域过滤 | A1/A2/A3/A5 通过；行业缓存缺失 fail-open；`E_map>0` 的 insufficient 仍出权重；无等权/0.50；blocked 日 holding 无行 | 后端 | P0 | 串行（依赖 01/02） |
| T-CS-04 | 唯一写入者、API-083 与增量 | 03；设计 §4.1/§5.1/§9 | `build_assets` 扩展四表同事务；API-083 assets 阶段同 advisory lock；API-134 job；`job.result` 摘要；状态 CAS | A4 通过；重复构建逐位一致；API-082/083 不并发写；sector 刷新共用锁；状态 CAS 可重试 | 后端 | P0 | 串行（依赖 03） |
| T-CS-05 | 只读 API-131/132/133 | 04、12a；设计 §5.2/§5.3 | 三个只读路由/schema/operationId；游标；无 count；exposure 驱动 LEFT JOIN | 空态 200+missing；blocked 日 `exposure_status` 可区分；游标损坏 400；单页 ≤3 SQL；跨账号 404 | 后端 | P0 | 契约 12a 后并行 |
| T-CS-06 | API-134 sector 刷新 | 04、12a；设计 §5.2 | `POST /holdings/rebuild` 仅 `scope=sector`；job `kind=build_assets`、`scope_key={user}:assets`、`params={scope:sector}`；202+Location；Idempotency-Key；advisory lock | 非 sector body 422；锁冲突 409；只 UPDATE 行业列；不重放交易 | 后端 | P0 | 与 05 并行 |
| T-CS-07 | 迁移 0034 与上下文仓储 | 00；设计 §5.1/附录 A.4 | `trade_context` 表、RLS、索引、模型、仓储 | 迁移升降级；RLS；dedupe_key 稳定；跨账号 404；`scenario_hash` 幂等 | 后端 | P0 | 可与 01~06 并行 |
| T-CS-08 | 特征注册表 | 00；设计 §3.6/§3.7/附录 B | `stock_contracts/features.py`：`FeatureSpec`（含 lookahead/available_at） | key/单位/窗口/码/列映射与附录 B 一致；P1 默认过滤 lookahead | 后端 | P0 | 可与 07 并行 |
| T-CS-09 | 入场上下文构建 | 07、08；设计 §3.6/§3.8 | 消费 snapshot/exposure/forward；前 5/20 收益、连涨、距高点、费用 | A6 通过；BLK-1/2/5 关闭；blocked→null、stale→`HOLDINGS_STALE`；公司行动 null+码 | 后端 | P0 | 与 10 并行 |
| T-CS-10 | 退出上下文构建 | 07、08；设计 §3.7/§3.8 | streak 首买/avg_cost、MFE/MAE、stop/target、逐 horizon forward | A7/A8 通过；RB-1/M3 关闭；同日双触发保守；days/first_hit 受公司行动约束 | 后端 | P0 | 与 09 并行 |
| T-CS-11 | 上下文任务、失效与 API-135/136 | 09、10、12a；设计 §3.10/§5.2 | `build_trade_context`；失效键；单飞；详情/列表 API | 重导换 trade_id 不丢；持仓/bar/场景变化重算；blocked 权重 null；契约测试绿 | 后端 | P0 | 串行（依赖 09/10/12a） |
| T-CS-12a | 契约先行（Catalog/错误码/快照） | 04；设计 §5.2 | Catalog §1/§3/§6、错误码、OpenAPI 快照草案 | 新端点/错误码/矩阵登记；快照可生成 | 后端 | P0 | 04 后即可，先于 05/06/11 |
| T-CS-12b | 契约收尾（api-check/sdk/矩阵） | 05、06、11；设计 §5.2 | 快照定稿、SDK、租户/隔离矩阵 | `api-check`、`sdk`、`test_openapi_contract`、`gate_tenant_coverage` 绿 | 后端 | P0 | 串行（依赖 API 完成） |
| T-CS-13 | 集成/RLS/金标/性能测试 | 12b；设计 §7/§8 | 集成、RLS、金标 G1~G6、性能、来源回归 | A1~A12 有对应用例；G1~G6 过；无未说明 SKIP；单测已由 02/08/09/10 提供 | 测试 | P0 | 串行（依赖 12b） |
| T-CS-14 | 功能验收与文档同步 | 13；设计 §10 | 真环境取证、SKIP 清单、文档清单 | A1~A12 逐条通过；文档一致；A12 门禁全绿 | 测试 + 后端 | P0 | 串行（依赖 13） |
| T-CS-15 | 前端暴露页 | 05、12b；设计 §5.6 | 日序列、单票权重、行业覆盖、空态/降级 | 零口径；不 `Number()` 百分比；移动端可用 | 前端 | P1 | P0 API 稳定后 |
| T-CS-16a | 策略文档契约/迁移/CRUD/激活/规则目录常量 | 14；P1 设计 §4.1/§5/§7/§10 | API-137~145、151，迁移 0035、`strategy_rules`（rules@1.0）、默认模板、激活/归档/If-Match | AC-01/02/12；RLS；缺头 422/冲突 409；模板复制 | 后端 + 产品 | P1 | P0 合并测试基线后启动；合并前只做契约/迁移草稿、不联调 |
| T-CS-16b | 规则抽取/身份/人工确认/手工规则 | 16a；P1 设计 §3/§6/§7 | 抽取端口+adapter、`strategy_extract.v1`（含 `rule_params`）、重抽取、API-146~150、162；复用目录常量 | AC-03/04；注入/未注册/span；confirmed 重抽取保留；手工 draft 路径 | 后端 + 产品 | P1 | 16a 后 |
| T-CS-16c | 评估任务、结果与证据 | 16b；P1 设计 §4.2/§8/§10 | 迁移 0036、`strategy_eval` job、API-152~157 | AC-05/06/07/08/09；hash/幂等/force/取消/≤60s | 后端 | P1 | 16b 后 |
| T-CS-17a | 人物画像快照与 API | 16c；P1 设计 §4.3/§9 | 迁移 0037、`persona_build`、API-158~160 | AC-10；partial/insufficient；不评分/不排名 | 后端 + 产品 | P1 | 16c 后 |
| T-CS-17b | 对比与解释文案 | 17a；P1 设计 §9/§10 | API-161、声明/期间/版本对比、LLM 只解释 | AC-11/12（对比部分）；口径提示；不改 verdict | 后端 | P1 | 17a 后 |
| T-CS-18 | 跨用户对比/龙头/量价/盘前计划 | 17b；新数据源评审 | 数据源接入与合规方案 | 单独评审；不进 P1 主路径 | 产品 + 后端 | P2 | 后续 |
| T-CS-19 | 前端策略/规则/评估/画像/对比页 | 16c、17a、17b；P1 设计 §11 | `/strategies` 中心、详情 Tab、审核、报告、画像、对比 | IA/零口径/安全 Markdown/移动端 | 前端 | P1 | API 稳定后 |

## 2. 关键任务详情

### T-CS-00 v1.3 复审与口径冻结

- 逐条确认设计 §0 的 3 B、5 M、6 minor 关闭位置；签署 H1~H9。
- H1 未签则 T-CS-02 不启动；T-CS-00 未过则 01/03 不启动；RB/M 未关闭前不进入开发。

### T-CS-01 迁移 0033 与仓储骨架

**范围**

- 新建 `holding_daily`、`portfolio_exposure_daily`、`trade_position_snapshot`；完整列清单见设计附录 A.1~A.3。
- `asset_build_state` 加 H7 列：`holdings_definition_version/holdings_built_through/holdings_status/holdings_status_reason/sector_as_of/holding_rows_count/exposure_rows_count/snapshot_rows_count`；资产会计版本复用既有 `definition_version`，不新增 `asset_definition_version`。
- 三表 RLS + 索引 + CHECK；`schema_version=0033`；downgrade 删表/删列并恢复 `schema_version=0032`。
- `SectorRepository` 增历史区间预加载方法（一次查询，返回 symbol 的 SCD2 区间，供内存二分）。
- 仓储：区间删除/批量插入/分页/状态 CAS；所有方法显式 `user_id`。

**验收**

- `alembic upgrade/downgrade` 往返；`gate_rls_coverage` 覆盖三表。
- 列名/scale/nullable 与附录 A 逐项一致；blocked 行 DB 0+status、API 转 null。
- 行业状态字段与缺失码复用既有 `coverage_status`/`SECTOR_*`；无 0.50 新分界；`holdings_status`、`orphan` 枚举落地。

### T-CS-02 唯一重放 helper 抽取（条件放行）

**前置**：H1 分母口径冻结。

**范围**

- `stable_order(trades)` 以资产 `_stable_order` 为 holdings/成本域唯一口径；迁移资产/NAV/`holdings_at`；回合旗标域使用合并后的 `position_states`，不用于持仓/上下文（H9）。
- `avg_cost_units(cost,qty)` floor；全仓唯一。
- `PositionReplay` 逐笔产出 qty/cost/avg_cost/streak/首买净价；供资产重放生成 `trade_position_snapshot`。
- `valuation.position_values` 从 `total_market_value` 抽出；权重复用 `stock_core.stats.concentration` 的 `hhi_indices/top_k_share`，不新写。
- 合并 `insights._position_states` 与 `trade_flags` 的同名实现为一份；NAV `_holding_delta/_is_cash_anchor/_valued_position_units/_total_market_value` 委托共享实现。

**验收**

- holdings/cost 域旧重放在同一夹具上逐分/逐位对拍；旧路径迁移或委托，无第三套顺序/公式。
- 合并后的 `position_states` 仅服务回合旗标，代码注释与测试锁定其不得用于持仓/上下文；NAV 与共享实现逐位一致。
- core 覆盖率保持 100%；现有资产/NAV/回合/指标测试不回归。

### T-CS-03 持仓/暴露/快照投影与行业 PIT

**范围**

- 资产重放一次产出四类结果：asset、holding（非 blocked 非零）、exposure（镜像日期）、snapshot（仅 buy/sell、qty>0、非公司行动、stock/fund）。
- 行业：一次预加载 `sector_sync_state.as_of` + SCD2 区间；`industry_status` 四态（pit/not_covered/missing/not_applicable）；行级缺失用 `SECTOR_SYMBOL_NOT_MAPPED`，组合级保留 `SECTOR_MEMBERSHIP_MISSING`；默认 fail-closed，无 lookahead。
- 行业缓存缺失 fail-open：行业字段 null，现金/仓位/权益字段照常；不阻断整日。
- 覆盖率：`E_map>0` 即输出行业权重，`insufficient` 不抑制；仅 `E_map=0` 行业 null；不新增低覆盖码。
- `weight_before` 取 ≤T-1 最近 exposure；`status=ok/degraded` 可用，blocked → null；无行 → null + `HOLDINGS_NOT_BUILT`；build stale 时旧行可用 + `HOLDINGS_STALE`。
- blocked 日：exposure DB 0+status；holding 无行；snapshot 保留 qty/cost、权重 null；stale 不落库，读路径派生。

**验收**

- A1/A2/A3/A5；G1~G3；PIT 四态夹具；>200 持仓来源差异码；snapshot 行域无公司行动/非买卖/非 stock-fun 流水。
- 禁止等权、禁止总资产分母、禁止 0 冒充缺失。

### T-CS-04 唯一写入者、API-083 与增量

**范围**

- 唯一写入者 `build_assets`；四表同事务；状态 CAS 使用原 `asset_build_state.version`。
- 单飞用事务级 PG advisory lock `pg_try_advisory_xact_lock(hashtextextended(:user_id::text || ':assets',0))`；API-082/083 assets 阶段/API-134 共用；同 kind 冲突 409，跨 kind 运行期失败为可重试错误 `JOB_ALREADY_RUNNING`；083 入队前检查持久状态。
- API-083 外层 period 锁仍做编排幂等；assets 阶段取同一 advisory lock；`job.result` 增持仓/暴露/快照摘要。
- `build_holdings` 删除；保留 `refresh_holdings_sector(scope=sector)`，共用锁，只 UPDATE 行业列/聚合。
- `job.result` 增加 `holdings{rows_written,status}`、`exposure{rows_written,status}`、`snapshot{rows_written,status}`、`sector_as_of`。

**验收**

- 重复构建逐位一致；修正历史流水只改脏窗口；`holdings_built_through/data_as_of` 前进。
- 同 kind 冲突 409；跨 kind（083 vs 082/134）运行期冲突为可重试任务失败并暴露 `JOB_ALREADY_RUNNING`；sector 刷新不重放交易，只更新 `sector_as_of/holdings_status`。
- 资产构建失败时四表整体回滚，旧数据可用。

### T-CS-05 只读 API-131/132/133

- 先完成 T-CS-12a 契约登记；列表不返回 count，`has_more=limit+1`；单页 ≤3 SQL；`portfolio_exposure_daily` 为驱动 LEFT JOIN `holding_daily`，按日返回 `exposure_status`；`build` 块只保留全局 state，`missing[]` 来自该块。
- blocked null；未构建 200 + `build.state=missing`；stale 返回旧行 + `HOLDINGS_STALE`；游标损坏 400 `INVALID_CURSOR`。
- API-132 `from/to` 默认近 1 年，上限 5 年。

### T-CS-06 API-134 sector 刷新

- 仅接受 `{"scope":"sector"}`；其他 body 422；创建 job `kind=build_assets`、`scope_key={user}:assets`、`params={scope:sector}`；**202 + `Location: /api/v1/jobs/{id}`**。
- 事务级 advisory lock 与 API-082/083 共用；冲突 409；不嵌套 job 唯一索引。
- 只更新 `holding_daily` 行业列/`exposure` 行业聚合；不重放交易、不改金额。
- 全量回填走 API-082 `mode=full`。

### T-CS-07 迁移 0034 与上下文仓储

- `trade_context` 完整列见附录 A.4；RLS/索引/唯一键。
- 仓储按 dedupe_key 批量 upsert、按 trade 查询、按期间分页、按失效键删除。
- `scenario_hash` 规范化 JSON 计算；`scenario_source=default/user`。

### T-CS-08 特征注册表

- `FeatureSpec` 含 `lookahead/available_at`；P0 特征全集见附录 B。
- 单元测试锁定 key 集合、单位、窗口、列映射；P1 默认过滤 `lookahead=true`。

### T-CS-09 入场上下文构建

- 只消费 `trade_position_snapshot`、`exposure`、bars、forward；不重放持仓。
- 实现 §3.6；公司行动窗口 null+`CORPORATE_ACTION`；异常跳跃 `PRICE_JUMP_REVIEW`；entry 的 `mfe/mae/days/first_hit` 同受约束（RB-1）。
- `weight_before/after` 按 §3.8；blocked → null；stale 用旧行 + `HOLDINGS_STALE`；无行 → `HOLDINGS_NOT_BUILT`。
- `post_buy_*` 按 horizon 独立留值，写 `forward_status`。

### T-CS-10 退出上下文构建

- streak 起点/首买净价来自 snapshot；`avg_cost_before` 另存。
- MFE/MAE/stop/target 按 §3.7；`days_to_stop/target` 独立；同日双触发 `both_same_day`。
- 公司行动/异常跳跃覆盖 `mfe/mae/days_to_stop/days_to_target/first_hit`，全部 null+码（RB-1）。
- `avg_cost=0` → `ret_vs_cost=null+ZERO_COST_BASIS`；无成本 → `NO_COST_BASIS`（M3）。
- `post_sell_*` 按 horizon 独立；horizon 20 缺失不清空 horizon 5/10。
- 公司行动/异常跳跃按 BLK-5。

### T-CS-11 上下文任务、失效与 API-135/136

- 失效键：`trade_version + holding_definition_version + asset_definition_version + holdings_built_through + data_as_of + sector_as_of + bars_fingerprint + forward_definition_version + scenario_hash`；`asset_definition_version` 取既有 `asset_build_state.definition_version`，不新增 state 列。
- 单飞 `{user}:trade_context`；重导换 `trade_id` 后按 dedupe_key 回填并写验收。
- 详情/列表 API 先经 T-CS-12a 登记；`feature_status/missing` 按 §3.9；`orphan` 最高优先级，软删置 orphan、恢复重算翻转。

### T-CS-12a / T-CS-12b

- 12a：Catalog §1 端点（131~136）、§3 错误码（`HOLDINGS_BASE_NOT_READY` 等）、§6 矩阵、OpenAPI 快照草案；04 后即可。
- 12b：快照定稿、SDK、租户/隔离矩阵、operationId 锁；05/06/11 完成后收尾。

### T-CS-13 集成/RLS/金标/性能测试

- 不再作为唯一测试入口：02/08/09/10 各自带单测；本任务做集成、RLS、G1~G6、来源回归、性能、契约。
- 覆盖 BLK-1/2/5/8、RB-1/2/4、MAJ-1/3/6/7/13、M1/M3/M6 的专项用例。

### T-CS-14 功能验收与文档同步

- 真环境走：全量构建 → 查询 → sector 刷新 → 上下文 → blocked 日 → 跨账号 → 门禁。
- 取证含 A1 逐日全量、A5 blocked、A12 全门禁；SKIP 清单人工签署。

## 3. 依赖与并行泳道

```
P0 主干：
00 → 01 → 03 → 04 → 12a → 05/06 → 12b → 13 → 14

并行支线：
00 → 02（H1 冻结后）→ 03
00 → 07 → 08 → 09/10 → 11（需 12a）
05/06 与 11 可并行；12b 收口
```

- T-CS-00 未过：01/03 暂停，02 仅条件放行。
- 12a 必须先于 05/06/11，避免先写实现后补契约。
- 09/10 不得再写持仓重放；只消费 03 的 snapshot/exposure。
- P1：16a → 16b → 16c → 17a → 17b；19 在 16c/17a/17b 后，不并行改 P0 契约。

## 4. P1/P2 边界

**P1**：策略文档/版本/模板/激活、规则抽取与人工确认、12 类规则、异步评估与证据、人物画像、本人三种对比、前端策略中心。契约与表设计见 [P1 开发设计 v1.5](../architecture/2026-12-18-cognitive-strategy-p1-design.md) §4/§7/§10。

**P2**：跨用户匿名对比、龙头/量价/分钟线、盘前计划、概念加总、自动买卖建议（永久禁止）。

## 5. 交付与复审

- P0 设计：[2026-12-18-cognitive-strategy-data-design.md](../architecture/2026-12-18-cognitive-strategy-data-design.md)（v1.3，已冻结）
- P1 设计：[2026-12-18-cognitive-strategy-p1-design.md](../architecture/2026-12-18-cognitive-strategy-p1-design.md)（v1.5）
- P1 PRD：[cognitive-strategy-skill.md](../prd/cognitive-strategy-skill.md)（v2.3 对齐版，基线原稿 sha256 `e9ac66ce8e53401f9d6bd41c8438b69025d4afa39bcd882b70a541ee711754cf`；以补丁内文件为准）
- 任务：本文（v1.9）
- 代码：P0 设计冻结，代码在后端工作区 `feat/cognitive-strategy-p0` 分支（`d975448`、`13597e3`（原 62cc56f 重写后），未 push）；合并进测试基线后 T-CS-16a 启动。P1 本文只做拆分，未写实现。
- 复审：技术负责人确认 P0 合并测试基线；P1 的 PRD 冻结签字 + §6.4 仍开放项关闭后，T-CS-16a 才可启动。

## 6. P1 策略层任务详情（v1.9）

> 依赖顺序：16a → 16b → 16c → 17a → 17b；19 在 16c/17a/17b 后。16a 启动前必须完成 §6.4 开放项。

### 6.1 任务卡

| 任务 | 范围 | 产出 | 验收 | 执行 |
|---|---|---|---|---|
| T-CS-16a | API-137~145、151；迁移 0035；文档 CRUD/版本/模板/激活/归档/`If-Match`/RLS；`strategy_rules` 常量 | `strategy_document*`/`strategy_rule` 表、`stock_contracts.strategy_rules`、仓储、路由、schema、Catalog/OpenAPI | AC-01/02/12；缺头 422/冲突 409；模板复制；跨账号 404；admin 403；RLS | 串行（P0 合并测试基线后启动；合并前只做草稿、不联调） |
| T-CS-16b | 抽取端口/adapter、`strategy_extract.v1`（`rule_params`）、NFC span、规则身份/重抽取、API-146~150、162 | worker handler、校验器、规则审核/手工规则接口；复用 16a 目录常量 | AC-03/04；注入/未注册类型拒绝；confirmed 重抽取保留；手工规则；`manual-*` 同版本唯一 | 16a 后串行 |
| T-CS-16c | 迁移 0036、`strategy_eval` job、API-152~157、结果/证据/取消/force/失效 | 评估引擎、证据写入、run/result/evidence 仓储 | AC-05/06/07/08/09；hash 含 period/engine/features/rule_catalog；复用 200/force 202；≤60s；R08 重算 fail-closed | 16b 后串行 |
| T-CS-17a | 迁移 0037、`persona_build`、API-158~160、样本/标签/跨期 | 画像计算、快照、读取接口 | AC-10；partial/insufficient；不评分/不排名；仅本人 | 16c 后 |
| T-CS-17b | API-161 三种对比 + 解释文案（LLM 只解释） | 对比计算、解释生成、证据引用、失败降级 | AC-11/12（对比部分）；口径提示；不改 verdict | 17a 后 |
| T-CS-19 | 前端 `/strategies` 中心/详情 Tab/审核/报告/画像/对比 | IA、路由、编辑器、span 高亮、空态/降级 | 零口径；安全 Markdown；移动端；无 HTML 注入 | 16c/17a/17b 后 |

### 6.2 契约与迁移编号

- API：137（features + `rule_types[]` 元数据）、138~145（文档/版本/激活/归档）、146~150（抽取/规则）、151（模板）、152~157（评估/证据/取消）、158~160（画像）、161（对比）、162（手工规则）。
- 规则目录：`stock_contracts.strategy_rules`（`rules@1.0`）由 16a 建立；API-137 `rule_types[]` 读取它，16b 复用。
- 迁移：0035（文档/规则）、0036（评估/结果/证据）、0037（画像）；7 张 RLS 表。
- 新错误码仅 4 个：`STRATEGY_DOC_ARCHIVED`、`STRATEGY_EVAL_NOT_READY`、`STRATEGY_EVAL_IN_PROGRESS`、`STRATEGY_DOC_TOO_LARGE`；其余复用 `VERSION_CONFLICT`/`JOB_ALREADY_RUNNING`/`IDEMPOTENCY_KEY_REUSED` 等。
- 幂等：同 `inputs_hash` 成功 run 200 + `reused=true`；`force=true` 202 新建；不建唯一索引。

### 6.3 契约关闭项（评审已定）

| 项 | 结论 |
|---|---|
| `If-Match` 缺头/冲突 | 422 `VALIDATION_ERROR` / 409 `VERSION_CONFLICT` |
| 抽取失败 | job `failed` + 版本 `extraction_status=failed`；HTTP 不用 422 |
| 同输入复用/force | 200 + `reused=true` / 202 新 run |
| R02 行业权重 | `exposure.industry_top1`，E_map；holding 只作证据 |
| R08 止损 | `rule_params` 保存 stop/target/horizon，P0 bars + snapshot 重算；fail-closed；不直接用 ambient scenario_hash |
| HHI | `hhi_equity` |
| R11/R12 | `period.month_max_buy_count`；`ledger.trade.note` 非空 |
| 规则身份/手工规则 | `(source_version_id, clause_key)`；API-162 手工 draft→确认 |
| hash | `rule_catalog_version` 入 rules_hash 并落 run |
| 画像样本/N/M | `sample_n=valid_n`、`applicable_n` 分离；月季年自适应；M≥3 且覆盖≥50%；单日 blocked 不强制 insufficient |
| 对比 | 声明/期间/版本；不做跨用户/排名/评分 |

### 6.4 仍开放项（按 §15 推荐结论，待签字）

1. PRD v2.3 已完成与设计 v1.5 对齐，**待产品/技术负责人签字**后冻结。
2. R12 以 `ledger.trade.note` 为准；覆盖率低默认 `insufficient`，缺省文案待产品确认。
3. LLM 解释 P1 **默认关闭**，全部走确定性模板；开启需产品确认。
4. 画像本人历史百分位 P1 **默认不展示**；是否开放待产品确认。
5. 评估/证据/画像随用户数据重置（扩展 API-110），P1 **不自动清理**；保留期待运维确认。
