# 单股历史走势相似度 Top3 Spec

## Why
用户需要把一只股票最近 20 个交易日的价格路径，与该股自身历史区间做可复算的比较，找出最相似的 3 段历史，辅助复盘而不是预测未来。当前系统已有公共日线缓存，但没有走势相似度计算、查询接口或可视化页面。

## What Changes
- 新增 `GET /api/v1/market/trend-similarity?symbol=<6位代码>`，暂定 API-126、operationId `getStockTrendSimilarity`。
- 以缓存中最后 20 根实际交易日收盘价为当前窗口，在该股票全部更早缓存历史中枚举 20 日滚动窗口，使用价格路径 Pearson 相关系数排名。
- Top3 采用确定性的贪心去重：候选不得与当前窗口重叠，入选候选彼此不得共享交易日；首版只比较同一股票。
- 返回当前与历史窗口的归一化路径、相似度定点字符串、数据覆盖和不可计算原因；新增独立分析页展示 Top3 与叠加走势图。
- 首版使用现有不复权行情，明确展示除权除息可能造成的形态失真；不新增行情表、不补拉行情、不修改估值口径。
- 后续可在不改变核心计算口径的前提下扩展候选来源到全市场，但全市场搜索不是本期交付。

## Impact
- Affected specs: 新增 `stock-trend-similarity`；读取现有 `market-daily-bar`；扩展 Web「分析」导航。
- Affected code:
  - `stock_core`：新增纯计算模块，负责 Pearson、窗口枚举、排序去重和展示归一化。
  - `stock_review.application`：新增单股行情加载、状态判定和响应 DTO 编排。
  - `stock_api`：新增 router/schema 注册及 API-Catalog/OpenAPI 契约。
  - `@sa/api-client`：通过 `make sdk` 更新生成类型，并新增客户端方法。
  - Web：新增页面、懒加载路由、分析导航、走势图与测试。
  - `market.daily_bar`：只读复用 `symbol/adjust/trade_date/close_units`，无 schema 迁移。
- 公共行情没有 `user_id`/RLS 是既有显式例外；本功能不得引入用户私有数据或按租户改写结果。

## 已裁定口径
| 决策点 | 本期结论 |
| --- | --- |
| 当前窗口 | 截至本地缓存最后一根 bar 的最近 20 个实际交易日，不按自然日或周一至周五推算 |
| 历史范围 | 同一 `symbol`、同一 `adjust=''` 的全部已缓存历史；候选结束日必须早于当前窗口开始日 |
| 相似算法 | 20 个收盘价路径的 Pearson 相关系数；不使用 `return_units` |
| Top3 | 按得分降序贪心选取，候选与当前窗口、已选候选均不重叠 |
| 价格口径 | 现有不复权收盘价；必须返回并展示限制说明 |
| 交付形态 | 后端 API + 独立 Web 分析页 |
| 可扩展性 | match 带 `symbol`，响应带 `scope='self'` 与 `method_version`；不提前实现全市场任务或存储 |

## ADDED Requirements

### Requirement: 20 交易日价格路径相似度
系统 SHALL 对同一股票的等长 20 根连续 bar 收盘序列计算 Pearson 相关系数，并输出可复算的定点结果。

计算定义：对当前序列 `x` 与候选序列 `y`，令 `n=20`：
- `Sxx = n*Σx² - (Σx)²`，`Syy = n*Σy² - (Σy)²`；
- `Sxy = n*Σxy - Σx*Σy`；
- `similarity = Sxy / sqrt(Sxx*Syy)`。
- 累加和、平方和与交叉项在整数域计算；仅最终除法/平方根使用高精度 `Decimal`，禁止 float。
- API 输出 `similarity` 为 scale=8、ROUND_HALF_UP 的定点字符串，理论范围为 `[-1,1]`；`similarity_display` 由后端格式化为 4 位小数，负零统一为 `0.00000000`/`0.0000`。
- Pearson 只衡量线性形状关系：高分不代表收益幅度相同，负分不做“相似”文字包装，也不设首版过滤阈值。

#### Scenario: 完全同形但价格量级不同
- **WHEN** 候选收盘价是当前窗口收盘价的正比例变换或正比例加平移
- **THEN** 两者相似度应为 `1.00000000`，不得因股价量级不同而降低分数

#### Scenario: 完全反向
- **WHEN** 候选与当前窗口呈完全负线性关系
- **THEN** 相似度应为 `-1.00000000`，仍按排序规则参与候选排名，页面不得改写为正向结论

#### Scenario: 零方差
- **WHEN** 当前窗口 20 个收盘价完全相同
- **THEN** 不执行除零计算，返回 `status='not_computable'`、空 `matches` 和 `missing[]=TARGET_ZERO_VARIANCE`
- **WHEN** 仅某个历史候选零方差
- **THEN** 跳过该候选并计入窗口计数，不影响其他有效候选

### Requirement: 当前窗口与历史候选边界
系统 SHALL 使用按 `trade_date` 严格升序的同一股票不复权 bar 构造窗口，窗口内只要求 20 根连续缓存 bar，不用自然日补齐停牌日。

- 当前窗口是最后 20 根 bar；`data_as_of` 等于当前窗口最后一天。
- 从全部历史中以步长 1 枚举每 20 根 bar 的候选；候选最后一根 bar 的索引必须小于当前窗口第一根 bar 的索引。
- 不请求未来数据，不用当前窗口中的任何 bar 构造候选，不插值、不以前值/后值填补缺口。
- 首版不支持自定义窗口长度、截止日、起始日、算法或 TopN 参数。

#### Scenario: 缓存跨周末和节假日
- **WHEN** 20 根 bar 跨周末或休市日
- **THEN** 仍按 20 根实际 bar 形成一个窗口，不得额外要求 20 个自然日或工作日

#### Scenario: 当前窗口与候选共享 bar
- **WHEN** 滚动候选结束位置不早于当前窗口开始位置
- **THEN** 该候选必须被排除，防止近期重叠区间靠共享数据占据榜首

### Requirement: 确定性 Top3 与重叠去重
系统 SHALL 返回至多 3 个有效历史窗口，并保证排序与去重结果可重复。

- 候选排序键依次为：`similarity` 降序、候选结束日降序、候选开始日降序。
- 按上述顺序贪心扫描；仅当候选与所有已选窗口没有共同 bar/交易日时才入选，直到满 3 个或扫描结束。
- 相同输入必须返回相同排名；并列分不由数据库返回顺序决定。
- 有效候选不足 3 个时如实返回 1 或 2 个，不复制、不伪造、不用当前窗口补足。
- 贪心去重是首版明确口径，不声称寻找三组窗口的全局最优组合。

#### Scenario: 相邻高分候选
- **WHEN** 得分第二的候选与已选第一名共享至少一根 bar
- **THEN** 跳过第二名，继续扫描下一个不重叠候选

#### Scenario: 并列得分
- **WHEN** 多个候选的未舍入相似度完全相同
- **THEN** 最近结束的候选优先，重复请求顺序保持一致

### Requirement: 查询 API 与可解释响应
系统 SHALL 提供 API-126 `GET /market/trend-similarity`，仅接收必填 `symbol`，并使用 `StrictQueryRoute`。

响应至少包含：
- `symbol`、`scope='self'`、`window=20`、`method_version='pearson_close_v1'`、`adjust=''`；
- `status`、`data_as_of`、`history_bar_count`、`candidate_window_count`、`eligible_window_count`；
- 可空 `target`：`start_date/end_date/points[]`；
- `matches[]`：`rank/symbol/start_date/end_date/similarity/similarity_display/points[]`；
- 每个 point：`date/close/normalized/normalized_units`，其中 `normalized` 是窗口首日=1 的 scale=8 定点字符串，`normalized_units` 是其标度整数，供图表几何投影；
- `missing[]` 与 `caveats[]`，至少持续透出 `UNADJUSTED_PRICE` 限制说明。

归一化只用于展示：`normalized_i = close_i / close_0`，scale=8、ROUND_HALF_UP；Pearson 仍基于原收盘标度整数。`missing[]`/`caveats[]` 是响应字段，不新增 `ErrorCode`。

#### Scenario: 正常 Top3
- **WHEN** 至少有 3 个不重叠的有效历史窗口
- **THEN** 返回 `status='ok'`、完整 target、3 个 matches，排名为 1/2/3 且所有区间互不重叠

#### Scenario: 无缓存行情
- **WHEN** 合法且受支持的 symbol 没有任何缓存 bar
- **THEN** 返回 200、`status='no_data'`、`target=null`、`data_as_of=null`、空 matches 与 `MARKET_DATA_MISSING`，不得返回 0 分结果

#### Scenario: 当前窗口不足
- **WHEN** 缓存只有 1~19 根 bar
- **THEN** 返回 200、`status='insufficient_data'`、`target=null` 与 `TARGET_WINDOW_INSUFFICIENT`

#### Scenario: 历史窗口不足
- **WHEN** 缓存有 20~39 根 bar，当前窗口完整但没有历史候选
- **THEN** 返回 200、完整 target、空 matches 与 `HISTORICAL_WINDOW_INSUFFICIENT`

#### Scenario: 无有效历史候选
- **WHEN** 当前窗口可计算但所有历史候选均为零方差
- **THEN** 返回 200、`status='not_computable'`、空 matches 与 `NO_ELIGIBLE_HISTORICAL_WINDOW`

### Requirement: 错误、认证与只读边界
系统 SHALL 复用现有认证和 RFC 7807 错误约定，不引入新的业务错误码。

- 未认证返回 401；admin 调用返回 403 `ADMIN_CANNOT_READ_TRADES`。
- 非法 symbol 格式返回 422 `VALIDATION_ERROR`；不属于现有 A 股支持范围返回 404 `NOT_FOUND`。
- 未登记 query 参数返回 400 `UNKNOWN_QUERY_PARAM`。
- 端点不得显式调用 akshare、`sync_daily_bars` 或任何写 `market.*` 操作；仅在既有 replay/只读 live 装配下读取本地缓存。
- 普通用户之间不存在私有数据隔离差异；同一缓存与参数应得到同一公开行情结果。

#### Scenario: 缓存未同步到当天
- **WHEN** 本地最后一根 bar 早于请求日
- **THEN** 仍只基于现有缓存计算并如实返回 `data_as_of`，页面显示“数据截至”及非实时说明，不触发联网补拉

### Requirement: 独立走势分析页
系统 SHALL 在 Web「分析」分组新增懒加载页面 `/market/trend-similarity`，支持 `?symbol=600519` 深链。

- 提供股票代码输入与查询动作；空输入只显示引导，不自动选择或伪造默认股票。
- 展示当前区间、数据截至日、算法/窗口/不复权说明，以及 Top3 表格。
- 用相对交易日序号 1~20 叠加当前与入选历史窗口的归一化路径；图例标明实际起止日，tooltip/表格使用后端展示串。
- 图表只消费后端 `normalized_units` 做几何投影；禁止前端重新计算 Pearson、归一化、排名或用 `Number/parseFloat` 转换业务定点串。
- 完整处理加载、无数据、历史不足、不可计算、接口错误状态；缺失不得显示为 0 分。
- 页面明确“仅比较历史价格形态，不预测后续涨跌”；不新增收益预测或买卖建议。
- 支持键盘操作、非颜色唯一编码、移动端布局和现有 light/dark 主题。

#### Scenario: 查询并查看历史区间
- **WHEN** 用户输入有效代码并得到 Top3
- **THEN** 页面同时展示当前路径与 3 段历史路径，表格排名、日期和分数与 API 一致

#### Scenario: 历史不足或请求失败
- **WHEN** 后端返回 insufficient/not_computable 或 RFC 7807 错误
- **THEN** 页面展示对应后端原因或 `ProblemView`，不保留上一次结果冒充本次成功

## MODIFIED Requirements

### Requirement: 分析导航
现有「分析」分组 SHALL 在保留原有入口的前提下增加「走势相似」入口，指向 `/market/trend-similarity`；路由必须懒加载，图标遵守现有唯一性与主题约束，不改变其他导航项行为。

## REMOVED Requirements
无。

## 非目标
- 不与行情库其他股票、指数、ETF 或板块比较，不建全市场候选索引。
- 不新增前复权/后复权同步、复权因子、公司行为识别或失真自动修复。
- 不计算匹配区间之后 5/10/20 日收益、胜率、预测目标价或交易信号。
- 不支持 DTW、日收益相关、欧氏距离、自定义窗口/TopN/历史截止日。
- 不新增数据库表、物化结果、异步 Job、SSE、定时任务或离线批处理。

## 风险、责任与 HITL
- **数据风险**：不复权价格会把除权除息跳变当成形态；首版只能显著提示，不能声称已识别或消除。
- **新鲜度风险**：结果只代表 `data_as_of` 之前的缓存，页面不得称“实时”。
- **计算风险**：Pearson 的零方差、精度与并列排序必须有独立测试；禁止 float 和前端二次口径。
- **范围风险**：全市场扩展会引入标的目录、批量同步、性能与任务化问题，必须另立规格，不在本期暗中实现。
- **人工签字**：独立金标期望值、真实股票功能验收、合并与上线由人批准；AI 只准备证据。
- **后续升级点**：若不复权限制不可接受、需要任意历史截止日或跨股票比较，应停止扩展并重新评审口径。
