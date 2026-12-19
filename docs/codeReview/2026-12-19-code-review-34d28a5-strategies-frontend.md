# Code Review 报告 — commit `34d28a5`（认知策略前端：/strategies 全流程页面与 API 客户端）

> 评审工具：Open Code Review（`ocr review --commit 34d28a5 --analysis --format json`）
> 评审日期：2026-12-19 · 分支 `feat/cognitive-strategy-p1`
> 原始产物：`/tmp/ocr_out.txt`（OCR 原样输出，含全部 58 条 `comments` 与 `failure_details`）
> 会话 ID：`eb5d29f3-0b5a-4b91-a797-923f9c2bf1cc`
> 本文为宿主代理逐条核验后的报告（Reproduced / Uncertain 两组，OCR 顺序保留）。

## 1. 运行概况

| 项 | 值 |
|---|---|
| 模式 | commit review（`34d28a5` vs parent `ca6d22e`） |
| 模型 | xiaomi / mimo-v2.6-flash |
| 耗时 / tokens | 28m55s / 27.58M total |
| 退出码 | **1**（`review incomplete: 6 of 27 selected item(s) failed`） |
| `review_status` | `partial`（21/27 文件组完成） |
| 变更规模 | 31 文件，+15628 / −6138（含自动生成 `schema.d.ts`） |

## 2. Analysis（行为影响分析）

**Analysis 未执行**：`analysis_meta.execution_status = "failed"`，`stop_reason = "preparation"`，
`errors = ["analysis preparation: could not read the Git comparison"]`，`declared_completion = "unknown"`，
`submission_status = "not_submitted"`。无 Analysis Markdown 可输出。Review 结果不受影响。

## 3. 覆盖与缺口

- 27 个选中项中 **21 个完成、6 个失败**；失败集中在 `StrategyCompare.tsx` / `StrategyEvaluationReport.tsx` /
  `StrategyEvaluations.tsx` 一组——其一次 `code_comment` 批量提交（含约 14 条发现）因
  `unexpected end of JSON input`（LLM 输出被截断）整体丢失，仅在 `failure_details` 里可见且**最后一条被截断**。
  下文「恢复发现」小节即从 `failure_details` 逐条核对恢复。
- 7 次 `file_read` 失败是评审方请求了该 revision 中不存在的文件（`navigation.test.ts`、`eslint.config.js`、
  `check-budget.mjs`、`strategy_docs.py` 等），属评审工具噪音，不影响结论。
- **无被证伪的发现**（没有一条被排除）。

## 4. 已复现（源码核实；回归项已与 parent `ca6d22e` 对比）

### 4.1 恢复发现（来自失败批次 `failure_details`，顺序保留）

1. **[high][bug] `StrategyEvaluationReport.tsx:82`** — 硬编码 `M >= 3 && dataCoverage >= 50` 判定
   `overallReady`，重复后端口径常量（文案 L188 也写死「M≥3 且数据覆盖 ≥50%」）。
   ✅ 核实：L82 确为硬编码；后端 `stock_core/strategy_eval.py:374-375` 已返回 `overall_available`
   （`OVERALL_MIN_RULES`/`DATA_COVERAGE_MIN_PCT` 控制）。违反「前端零口径」。
   建议：改为 `run.summary["overall_available"] === true`。
2. **[medium][bug] `StrategyEvaluationReport.tsx:52-63`** — `resultsQuery` 无 `refetchInterval`/失效逻辑，
   run 轮询到 `succeeded` 后结果列表不刷新，顶部「已完成」与下方空态不一致。
   ✅ 核实：两查询并列，results 侧无任何失效触发。
3. **[medium][style] `StrategyEvaluationReport.tsx`（ToneTag）** — 4 层嵌套三元映射 `run.status→tone`，
   且与 `StrategyEvaluations.tsx` 重复。✅ 核实。建议抽 `evalStatusTone()` 进 `format.ts`。
4. **[medium][maintainability] `StrategyEvaluationReport.tsx:62-70`** — `rulesQuery.error` 未渲染
   （grep 无任何渲染点，失败时规则卡退化为裸 UUID）、`featuresQuery` 内联重复 `shared.tsx` 的
   `useFeatures()`。✅ 核实。
5. **[low][style] `StrategyEvaluationReport.tsx:188-189`** — `数据覆盖={dataCoverage ?? "—"}%`
   空值时渲染「—%」。✅ 核实。
6. **[medium][style] `StrategyEvaluations.tsx`（ToneTag）** — 同款 4 层嵌套三元重复。✅ 核实。
7. **[low][bug] `StrategyEvaluations.tsx:29,62-73,173-174`** — `cancelling` 单值状态，无并发拦截；
   并行取消多行时先结束的请求会在 `finally` 提前清掉在途行的 loading。
   ✅ 核实（`disabled={run.cancel_requested}` 未含 `cancelling`）。
8. **[low][style] `StrategyEvaluations.tsx:162-163`** — `{summaryNumber(...) ?? "—"}%` 渲染「—%」。✅ 核实。
9. **[high][bug] `StrategyCompare.tsx:75-76,142-143`** — `versionA/B` 初始字符串 `"1"`、下拉无占位项、
   切换策略只重置 `runId/params` 不重置版本与 `formError`（选中值与实际显示错位 → 提交不存在的版本 → 404）、
   提交用 `+versionA` 无校验（空串→0 触发 `ge=1` 422）。
   ✅ 核实：策略 `onChange` 仅 `setStrategyId/setRunId("")/setParams(null)`；`version_a: +versionA`。
10. **[medium][bug] `StrategyCompare.tsx:107-143`** — 修改 runId/期间/版本不清空 `params`
    （旧对比结果残留在新表单下）；校验失败提前 return 时旧结果仍在；切换策略/模式不清 `formError`。
    ✅ 核实（仅策略/模式切换清 `params`，日期输入只 `setPeriodXx`）。
11. **[medium][bug] `StrategyCompare.tsx:79-90`** — `strategiesQuery/runsQuery/versionsQuery.error`
    无渲染（加载失败时下拉静默为空）。✅ 核实：全文只有 `comparisonQuery.error`（L277）。
12. **[low][style] `StrategyCompare.tsx:51`** — `数据覆盖 {side.data_coverage ?? "—"}%`
    空值渲染「—%」（declared 模式声明侧固定为 null）。✅ 核实。

### 4.2 正式发布结果（OCR 顺序 0–57）

13. **[low][performance][queryClient.ts:75]** — `strategyFeatures`/`strategyTemplates` 挂在
    `"strategies"` 前缀下，任意策略 mutation 全量失效时连带重拉特征目录。✅ 核实（key 定义 L73-74）。
14. **[low][maintainability][navigation.ts:81-83]** — `pathname === "/strategies"` 冗余
    （入口 L74 已精确匹配）。✅ 核实。
15. **[low][bug][queryClient.ts:58-59]** — `queryKeys.strategies` 缺 `limit`，`limit: 50`（Center）与
    `limit: 100`（Compare）共 key，30s `staleTime` 内跨页复用缓存致列表截断。
    ✅ key 事实核实；「静默截断」的界面表现依 TanStack 缓存语义推断，未实跑 UI。
16. **[low][bug][JobProgress.tsx:45]** — `isApiProblemError` 分支死代码
    （`ApiProblemError extends Error`，`http.ts:140`，`instanceof Error` 先命中）。✅ 核实。
17. **[low][performance][StrategyPersona.tsx:33-36]** — `currentQuarter()` 每次渲染重算，
    仅作 `useState` 初值。✅ 核实。建议惰性初始化。
18. **[low][style][StrategyPersona.tsx:145-147]** — 嵌套三元。✅ 核实。
19. **[low][maintainability][StrategyRules.tsx:66-92]** — 内联重复 `useFeatures()`
    （全仓 0 调用方，`shared.tsx:113`）、`versionNoById` 每渲染重建 Map。✅ 核实。
20. **[low][bug][StrategyRules.tsx:176-188]** — 状态筛选下无匹配时仍显示全量空态
    「没有规则/手工创建第一条规则」。✅ 核实。
21. **[low][documentation][StrategyRules.tsx:283-286]** — 说明称「不返回抽取原文 span 与置信度」，
    与代码渲染 `source_span/source_quote/confidence_ppm`（L254,334-355）矛盾。✅ 核实。
22. **[low][maintainability][StrategyRules.tsx:335-339]** — `versionNo as number` 断言（L337）。✅ 核实。
23. **[low][bug][StrategyRules.tsx:365-371]** — `contentQuery.isError` 被误报为
    「版本正文缺失或 offset 越界」，且无重试入口。✅ 核实。
24. **[low][maintainability][StrategyTemplates.tsx:68-70,122-124]** — 硬编码「3 个内置模板」与内部编号
    `API-151`、「前端不硬编码」等实现细节暴露到用户文案。✅ 核实。
25. **[low][style][StrategyTemplates.tsx:145-147]** — 嵌套三元。✅ 核实。
26. **[low][style][StrategyVersions.tsx:71-73]** — 嵌套三元。✅ 核实。
27. **[low][bug][StrategyVersions.tsx:139-161]** — `role="row"` 子节点缺 `role="cell"`；
    空态 `<p>` 渲染在 `role="table"` 内部。
    ✅ 结构核实；屏幕阅读器实际表现按 WAI-ARIA 规范推断，未用辅助技术实测。
28. **[low][maintainability][JobProgress.tsx:43-46]** — `jobErrorToProblem` 返回类型 `unknown`，
    丢失输出契约。✅ 核实。
29. **[low][bug][StrategyCenter.tsx:332-335]** — 「取消」走 `setCreating(false)`，不清 `createError`、
    不经 `onOpenChange`。✅ `createError` 残留为源码事实；Radix「外部改 state 不触发 onOpenChange」
    语义未实测。
30. **[low][bug][StrategyCenter.tsx:184-189]** — `${summaryNumber(...) ?? "—"}%` 渲染「—%」。✅ 核实。
31. **[low][style][StrategyCenter.tsx:153-155,319 / StrategyLayout.tsx:126-128]** — 嵌套三元 +
    `docStatusTone` 映射重复。✅ 核实（两处均见）。
32. **[low][performance][diff.ts:18-25]** — 无 `leftText === rightText` 短路，两侧同文（初始即同版本）
    也建 `(n+1)×(m+1)` LCS 矩阵。✅ 核实。
33. **[low][bug][StrategyOverview.tsx:123-132]** — 抽取按钮依赖缓存中的 `extraction_status`，
    任务运行期可重复点击。✅ 机制核实（入队后无立即 refetch）；409 侧有
    `jobs.py:281-311 JOB_ALREADY_RUNNING` 支撑。
34. **[low][bug][StrategyOverview.tsx:232-241]** — 「—%」渲染。✅ 核实。
35. **[low][bug][format.ts:103-109]** — `scopeLabel` 缺 `per_trade`（后端 `RULE_SCOPES` 含 `per_trade`，
    `strategy_rules.py:22-24`，R05~R07 使用），显示英文原值。✅ 核实。
36. **[low][style][StrategyOverview.tsx:85-89]** — 嵌套三元。✅ 核实。
37. **[low][maintainability][shared.tsx:112-119]** — `useFeatures()` 导出零调用。✅ 核实。
38. **[low][style][StrategyPersona.tsx:236-238]** — 历史列表直接渲染 `{item.status}` 英文枚举。✅ 核实。
39. **[low][bug][StrategyCenter.tsx:331]** — `createError` 用裸 `ProblemView`，
    管理员 403 会显示通用文案（应为 `StrategyProblemView`）。✅ 核实（L331）。
40. **[low][bug][StrategyOverview.tsx:28-31]** — `evaluationsQuery` 无轮询（`refetchInterval` 缺失）。
    ✅ 缺失为源码事实；「错过运行中评估的状态更新」为运行期推断。
41. **[low][bug][StrategyOverview.tsx:85,159,218 / StrategyLayout.tsx:171,178]** — 策略域错误混用裸
    `ProblemView`（应统一 `StrategyProblemView`）。✅ 核实（Overview L159/207、Layout L171）。
42. **[low][style][shared.tsx:74,87-91,212-214]** — 三处嵌套三元；`RuleStatusTag.label` 重复
    `ruleStatusLabel`。✅ 核实。
43. **[medium][bug][queryClient.ts:67-68]** — `strategyEvaluations` key 缺 `limit`
    （3/5/50 三种 limit 共 key，Overview 3 条缓存被列表页复用致截断）。
    ✅ key 事实核实；截断表现依缓存语义推断。
44. **[medium][bug][AssistantRuntime.tsx:94-98]** — `[[id]]` 在 `citations` 查不到时回退 `[${id}]`，
    泄漏内部 `citation_id` 到用户可见回答。✅ 核实（对比 parent：旧版按 number 映射 +
    `stripCitationMarkers`）；具体 `c1_1` 样例未核对到。
45. **[medium][bug][timeline.tsx:64-96]** — 删除 `plan.repair`/`plan.fallback` 分支后落入
    `default: return event.kind`，暴露内部事件名。✅ 核实：后端仍在发
    （`planner.py:489,501`、`runtime.py:764-766`）。
46. **[medium][bug][timeline.tsx:119-126]** — `steps` 只能是 0/1，`Math.max(steps,1)` 与 `steps || 1`
    退化为死逻辑，多步计划永远显示「1 步」。✅ 核实。
47. **[medium][bug][ChatHistory.tsx:80-83]** — 去掉 `stripCitationMarkers` 后列表预览显示原始
    `[[n]]` 标记与标点前空格。✅ 核实（parent 有该函数，本提交删除）。
48. **[medium][maintainability][JobProgress.tsx:5-16]** — 抽取域专属文案硬编码进共享组件
    （`Assets/Import/Metrics/Rounds/OversellRevisionDialog` 同用），并覆盖全局码
    `LLM_UNAVAILABLE`/`NOT_FOUND`（文案写死「本次抽取」）。✅ 核实。
49. **[medium][bug][StrategyEditor.tsx:169-174]** — 抽取后不 `refresh()`、按钮仅靠
    `extraction_status === "pending"`（缓存旧值），重复点击触发 409 `JOB_ALREADY_RUNNING`。
    ✅ 机制核实（后端 409 码存在，`jobs.py:281-311`）。
50. **[medium][bug][StrategyPersona.tsx:41-44]** — 日期无校验：清空后空串直发请求
    （`date` 类型 422 并因 retry 重复请求）、`start > end` 出误导空态。
    ✅ 前端无守卫为源码事实；422 依 FastAPI/Pydantic `date` 标准行为推断。
51. **[medium][bug][StrategyPersona.tsx:93-95]** — 「重建画像」任务运行期不禁用
    （`loading={submitting}`，入队即复位），可重复提交；日期非法时也不禁用。✅ 核实。
52. **[medium][bug][StrategyPersona.tsx:195-206]** — `String(value)` 渲染
    `Record<string, unknown>`，会向用户展示未标度 `*_units` 整数、`"null"` 字面量、snake_case 键。
    ✅ 渲染侧核实（L195-204）；后端 payload 含 `*_units`（`stock_core/strategy_persona.py:44-69`），
    具体 `scale` 字段未逐一核对。
53. **[medium][bug][StrategyRules.tsx:122-138]** — `rejectRule` 无二次确认（对比归档有 AlertDialog）、
    无 `VERSION_CONFLICT` 处理（对比 `confirmRule` L113 有）、`<ProblemView error={error}/>` 无 `onRetry`。
    ✅ 核实。
54. **[medium][bug][StrategyVersions.tsx:22-24]** — `left/right` 只初始化一次；
    `StrategyLayout` 的 `<Outlet>` 无 `key`（L183），切换策略后残留旧版本号 → 请求不存在版本 404。
    ✅ 核实。
55. **[medium][bug][StrategyVersions.tsx:37-40,133-138]** — `rows===null`（含加载中/出错）误显示
    「正文超过 1500 行」。✅ 核实。
56. **[medium][bug][StrategyCenter.tsx:123-124]** — 错误时 `<StrategyProblemView>` 与空态
    「还没有策略」同屏。✅ 核实（L122-126）。
57. **[medium][bug][StrategyLayout.tsx:63-67]** — `VERSION_CONFLICT` 只 toast，`detailQuery` 不 refetch
    （`refetchOnWindowFocus:false`），重试仍带旧 `If-Match` 必然再冲突。
    ✅ 核实（catch 分支无失效调用；`refresh()` 仅在成功路径）。
58. **[medium][bug][StrategyOverview.tsx:134-137]** — `<JobProgress>` 无 `key={jobId}`；
    `useJobCompletion`（L50-54）换 `jobId` 不重置 state，重试短暂显示上个任务的 100% 进度与旧错误。
    ✅ 核实。
59. **[medium][bug][StrategyOverview.tsx:159-161,208]** — `currentRulesQuery` 出错时错误提示与空态
    「当前版本还没有规则…」/全 0 KPI/假 `STRATEGY_EVAL_NOT_READY` 警告同屏。✅ 核实。
60. **[medium][bug][shared.tsx:225-229]** — 内部 SPA 路由用 `<a href>`
    （`format.ts:207-215` 返回 `/rounds/...`、`/metrics/...`、`/assets`、`/trades`），
    整页刷新丢 SPA 状态与查询缓存。✅ 核实。
61. **[medium][style][shared.tsx:219-223]** — 嵌套三元。✅ 核实。
62. **[medium][bug][strategies.css:531-549]** — `.strategy-diff` 列向 flex + `max-height:62vh`，
    `.strategy-diff-row` 无 `flex-shrink:0`，行被纵向压缩/裁剪。
    ✅ 源码核实（flex 默认收缩为 CSS 规范确定行为；实际裁剪效果未实跑页面）。
63. **[medium][bug][StrategyEditor.tsx:28-34]** — Outlet 无 `key`，切换策略仅重置 `content`，
    `changeNote/error/conflict/jobId` 残留上一策略。✅ 核实。
64. **[medium][bug][StrategyPersona.tsx:117-118]** — 空态条件未排除 `isError`，请求失败时错误提示与
    「还没有可展示的画像」同屏。✅ 核实。
65. **[medium][bug][StrategyCenter.tsx:49-62]** — `detailQuery`/`evaluationsQuery` 错误完全无渲染
    （grep 无命中），失败时显示假 0 规则计数、无重试入口。✅ 核实。
66. **[medium][bug][StrategyCenter.tsx:44-46]** — 「当前策略」取自带 `statusFilter` 的列表，
    切「已归档」筛选后顶部卡片切到归档策略（「编辑文档」入口仍可用）。✅ 核实。
67. **[high][bug][ChatHistory.tsx:313]** — 详情直接渲染 `selected.answer`，暴露 `[[n]]` 标记且删掉了
    原位引用上标/「数据来源」块，与同提交 `AssistantRuntime.renderAnswer` 口径矛盾。
    ✅ 核实（parent 的 `renderAnswerWithMarkers`/`stripCitationMarkers` 均被移除）。

## 5. 未决（Uncertain）

1. **[low][style]（恢复批次，截断）`StrategyEvaluationReport.tsx` 规则表头** — 原文称「直接渲染英文枚举
   原值 `item.unit`」，但该条评论在 `failure_details` 中被截断，定位不明。已查到该文件用
   `<ScaledText unit={rule?.unit}>`（L282-292），是否经 `unitLabel` 映射未逐行确认。
   **收敛条件**：查看该条完整评论或确认 `ScaledText` 的 unit 渲染路径。
2. **运行期表现类（#15/#43 缓存截断、#33/#49 重复点击 409）** — 源码事实已确认（见上），但
   「列表被截断显示」「点击触发 409」的用户可见表现未在真实 UI/服务中实跑。
   **收敛条件**：`STOCK_DB_PORT=5433` 起本地栈后手点 `/strategies` 页面，或补充组件测试。

## 6. 修复优先级建议（供人工决策）

| 级别 | 项 |
|---|---|
| **P0 口径/数据正确性** | 恢复#1（硬编码阈值，改读 `run.summary.overall_available`）；恢复#9+#10（StrategyCompare 版本状态机）；#67+#47（ChatHistory 引用标记回归）；#44+#45（AssistantRuntime 泄漏 + timeline 事件名回退） |
| **P1 状态机/错误可见性** | #43+#15（queryKey 缺 limit）；#56/#59/#64/#65/#11（错误与空态同屏/无渲染）；#57/#54/#63（Outlet 无 key 与 VERSION_CONFLICT 不刷新）；#48/#49/#33（重复点击/任务状态残留）；#52（`String(value)` 展示未标度整数） |
| **P2 风格/文案** | 12 处嵌套三元（抽 `evalStatusTone`/`docStatusTone`/`extractionStatusTone` 等进 `format.ts`）；5 处「—%」渲染；#21/#24 过时与硬编码文案；#35 `per_trade` 缺失；#37 未用 `useFeatures` |

---

*本文档由 OCR（mimo-v2.6-flash）评审 + 宿主代理逐条源码核验生成；OCR 原始输出保留在 `/tmp/ocr_out.txt`。*
