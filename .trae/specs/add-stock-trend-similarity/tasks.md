# Tasks

- [ ] Task 1: 冻结 API-126 契约与可失败验收样例
  - [ ] 1.1 在 `docs/architecture/v2/API-Catalog.md` §1 登记 `GET /market/trend-similarity`、operationId `getStockTrendSimilarity`、读写属性和 200 响应；§2/§6 补字段、状态矩阵与验收矩阵，避免复用 D7 已引用的 API-125 编号
  - [ ] 1.2 固化 20-bar Pearson、候选排除、贪心不重叠、并列排序、scale=8 与 normalized 展示口径
  - [ ] 1.3 为 no_data、1~19、20~39、target 零方差、候选零方差、有效结果不足 3 个分别写出请求/期望响应反例
  - [ ] 1.4 准备独立 Decimal oracle/金标输入输出，期望值不得调用被测实现生成，并交人工确认

- [ ] Task 2: 实现 `stock_core` 纯计算与完整单测
  - [ ] 2.1 新增只接收标度整数序列的 20 日 Pearson、归一化、候选枚举和 Top3 贪心选择，不引入 I/O、wall-clock、float 或 DB 依赖
  - [ ] 2.2 零方差候选跳过、当前零方差显式不可计算；归一化首日=1，负零规范化
  - [ ] 2.3 添加同形=1、反向=-1、独立非平凡金标、scale=8 舍入、跨休市日、候选边界、重叠跳过、并列排序、不足 3 个等测试
  - [ ] 2.4 运行 `make test-core`，新增 core 代码保持 100% 覆盖

- [ ] Task 3: 实现只读 application 与 API-126
  - [ ] 3.1 在 `stock_review.application` 编排同一 symbol 的全部缓存不复权日线、状态判定和 DTO；不持久化结果，不写公共行情
  - [ ] 3.2 新增 `StrictQueryRoute` router、Pydantic schema、定点字符串边界转换和 app 注册；仅支持 `symbol` query
  - [ ] 3.3 覆盖 200 状态矩阵、401、admin 403、非法格式 422、不支持标的 404、未知 query 400、重复请求确定性及无联网/无写库测试
  - [ ] 3.4 执行 `make api-snapshot`、`make api-check`，核对 OpenAPI 中 operationId、响应字段和错误响应与 Catalog 一致

- [ ] Task 4: 同步 SDK 与 api-client
  - [ ] 4.1 执行 `make sdk`，禁止手改 generated schema；在 `contract.ts` 增加生成类型别名/必要契约断言
  - [ ] 4.2 在 `http.ts` 增加 trend-similarity 查询方法并纳入现有 client 组合根，复用认证、RFC 7807 与严格 query 编码
  - [ ] 4.3 添加客户端路径、参数和类型测试，运行 api-client lint/typecheck/test

- [ ] Task 5: 实现 Web 走势相似分析页
  - [ ] 5.1 新增 `/market/trend-similarity` 懒加载路由和「分析 / 走势相似」导航，保持既有图标与导航测试约束
  - [ ] 5.2 使用 TanStack Query 和 api-client 实现 symbol 输入、深链、加载/空态/不足/不可计算/错误状态，不伪造默认结果
  - [ ] 5.3 展示 target/Top3 元数据、后端 similarity 展示串、caveats/missing，以及当前+历史窗口的 20 点归一化叠加图
  - [ ] 5.4 图表仅以 `normalized_units` 做几何投影，业务文案和数值直接消费后端字符串；复用现有 tokens/UI/ProblemView，不新增私有色值
  - [ ] 5.5 添加页面交互、深链、Top3 图表数据、状态切换、键盘/a11y、移动端和零口径测试

- [ ] Task 6: 分层门禁与真实功能验收
  - [ ] 6.1 运行 `make lint`、`make typecheck`、`make test-core`、`make test-p2`、`make api-check` 及前端 lint/typecheck/test/build；如实记录 SKIP，不改阈值求绿
  - [ ] 6.2 使用固定本地账号和已同步的真实单股历史数据验证 Top3，手工复算至少一个 Pearson 分数并检查所有区间不重叠
  - [ ] 6.3 验证无数据、历史不足、未认证、admin、缓存较旧不补拉，以及桌面/移动端/明暗主题
  - [ ] 6.4 核对本期未意外实现全市场、复权、未来收益预测、自定义算法/窗口；由人签署验收与合并结论

# Task Dependencies
- Task 2、Task 3 依赖 Task 1；Task 3 依赖 Task 2 的纯计算接口。
- Task 4 依赖 Task 3 的 OpenAPI 快照。
- Task 5 依赖 Task 1 的冻结契约和 Task 4 的客户端；纯展示组件可在 Task 4 完成前准备，但不可手写第二份 DTO。
- Task 6 依赖 Task 2~5 全部完成。
