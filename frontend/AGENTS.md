# AGENTS.md — frontend（Vite + React + TS）

**前置**：必读根目录 `AGENTS.md`。本文件只补前端层的特有约定。

> 当前阶段（2026-10-28）：前端重构按 [调研与选型 README](../docs/reviews/2026-10-28-frontend-refactor/README.md) §13 分阶段进行；已拍板 A+ 混合方案、A 股红涨绿跌、TanStack Query（Phase 1 引入）、后端 chart-ready 视图 + geometry 白名单（Phase 1/2）、WCAG 2.2 AA。Phase 0 已落地设计 tokens（`apps/web/src/styles/tokens.css`）与主题偏好（`apps/web/src/theme/theme.ts`）。

## 定位

前端分三层：

| 层 | 路径 | 职责 |
|---|---|---|
| API client 传输层 | `packages/api-client/src/http.ts` | 手写 fetch：Bearer 注入、RFC 7807 解析、401 刷新重放、SSE 流 |
| API client 类型层 | `packages/api-client/src/api/generated/schema.d.ts` | **自动生成**（openapi-typescript），勿手改 |
| Web 应用 | `apps/web/` | 页面 / 路由守卫 / 数据请求（Phase 1 起 TanStack Query）/ 设计系统（tokens + 组件） |

## 规则速查

### 1. 金额 / 数量 / 价格一律 `string`，禁止 `number` 参与算术

```typescript
// DO — 后端已返回定点字符串，前端只展示、排序
interface Trade {
  amount: string;    // "150000.00" 定点字符串
  price: string;     // "1500.000000"
  quantity: string;  // "100.0000"
}

// DON'T — 把 string 转 number 做算术（浮点误差会在累计时爆）
const total = trades.reduce((s, t) => s + Number(t.amount), 0);   // 绝对禁止

// 一期前端不做计算——展示层只 sort / filter；二期收益计算走后端 metrics API
```
**零口径 ESLint 规则**：Phase 4 已启用（`apps/web/eslint.config.js` 的 `no-restricted-syntax`），并由 `src/charts/zero-caliber.test.ts` 在 vitest 中兜底。任何业务页面禁止 `parseFloat` / `parseInt` / `Number(` / `toFixed`。

> 图表几何是唯一例外：只允许 `apps/web/src/charts/geometry.ts` 做 domain→pixel 投影（Phase 1 落地），业务页面仍不得解析/计算业务数值；后端 `views/*`（Phase 2）是主路径。

### 2. `packages/api-client/src/api/generated/schema.d.ts` 自动生成，勿手改

```bash
make api-snapshot   # 后端先更新 contracts/openapi.json
make sdk            # openapi-typescript 从快照生成 schema.d.ts
```
**禁止**直接编辑 `generated/schema.d.ts`——下次 `make sdk` 会被覆盖。接口变更必须从后端契约出发（API-Catalog → openapi.json → sdk）。

### 3. HTTP 错误统一走 `ApiProblemError`（RFC 7807 形状）

```typescript
import { ApiProblemError, isApiProblemError } from "@sa/api-client";

try {
  await api.imports.commit(body, idempotencyKey);
} catch (err) {
  if (isApiProblemError(err)) {
    const problem = err.problem;
    // problem.code / problem.user_message / problem.what_to_do / problem.retryable / problem.request_id
    showError(problem.user_message, problem.what_to_do);   // 直接展示后端的人话
  }
}
```
**禁止**在 catch 里手写 `err.response.data.message`——后端已按 RFC 7807 格式化。

### 4. 401 自动刷新一次并重放（api-client 已内置）

```typescript
// access 只存内存；refresh 由后端 HttpOnly cookie 承载，前端不读不传。
const client = createClient({
  baseUrl: "/api/v1",
  getToken: () => ({ access: getTokens().access }),
  onTokens: saveTokens,
  onUnauthorized: () => { /* 清会话并跳登录 */ },
});
```
**禁止**把 access/refresh 写 `localStorage`/`sessionStorage`（`store/session.ts` 会在启动时清理旧键）。
刷新失败（cookie 缺失或 refresh 401）→ 触发 `onUnauthorized` → 上层跳登录页；页面刷新后由 `api.session.restore()` 静默恢复。

### 5. SSE 进度流：用 `fetch` 流，不用 `EventSource`

```typescript
// EventSource 不支持 Bearer 头，所以 api-client 用 fetch ReadableStream 实现
async function* events(jobId, { lastEventId } = {}) {
  const headers = new Headers({ Accept: "text/event-stream" });
  if (lastEventId) headers.set("Last-Event-ID", lastEventId);
  // 读取流、解析 event/data、yield { type, payload, id }
}
```
断线续传：`Last-Event-ID` → 后端从指定 seq 后补发。SSE 是优化，前端仍需兜底轮询 `GET /jobs/{id}`。

### 6. TanStack Query + 路由守卫

> **状态**：Phase 1 起引入 TanStack Query；当前页面仍是手写 `useState/useEffect`，迁移期允许新旧共存，不得在未迁移页面强制引入第二套数据层。

```typescript
// 路由守卫：无 token → 跳 /login；有 token 但 role 不匹配 → 403 页
// Query 键按资源类型前缀：queryKey: ["trades", filters]

// DO — mutation 后 invalidate
const commit = useMutation({
  mutationFn: (body) => api.imports.commit(body, key),
  onSuccess: () => queryClient.invalidateQueries({ queryKey: ["imports"] }),
});
```

### 7. `/api` 代理到 8000（Vite dev 配置）

```typescript
// vite.config.ts
export default defineConfig({
  server: {
    proxy: { "/api": { target: "http://127.0.0.1:8000" } },
  },
});
```
生产构建产物同源部署（nginx 反代）。

### 8. 设计系统 / 主题 / 图表零口径（Phase 0 起）

- **唯一视觉变量来源**：`apps/web/src/styles/tokens.css`。组件只消费语义 token（`--surface/--line/--accent/--up/--down/...`），禁止新增私有 hex；新增 token 需同步本文件与评审文档。
- **主题**：`<html data-theme="light|dark" data-density="cozy|compact" data-trend="red-up|green-up">`；默认 `light + cozy + red-up`（A 股红涨绿跌），深色由同名 token 覆盖（Phase 5，Settings 可切）。
- **数字排版**：金额/比率列右对齐 + `font-variant-numeric: tabular-nums`；格式（千分位/小数位/符号）一律来自后端字符串，前端不补零/不四舍五入。
- **状态语义**：`build_state` 与 `data_status` 两轴共用一组 status token；禁止只用颜色表达状态（WCAG 2.2 1.4.1），必须带文案与形状。
- **图表**：Phase 1 先自研 SVG，几何投影收敛到 `src/charts/geometry.ts`（唯一允许 `Number()` 的模块，配 golden `path d` 测试）；Phase 2 起后端 `GET /views/*` 返回归一化序列为主路径。总资产图上的资金划转净转入/转出圆环由 API-085 的 `cashflow_direction` 驱动，金额用后端 `cashflow` 定点串，前端不解析符号/不做金额运算。
- **键盘**：`⌘K`/`Ctrl+K` 命令面板；`Esc` 关闭面板。
- **菜单**：一级分组为「核心 / 分析 / 数据」（2026-11-07 由「概览」改名「核心」，分组 id `core`）；手风琴互斥展开（默认当前路由组，根路径默认第一组）；大屏显示图标+中文，中屏仅图标（hover 文字、点击二级 flyout）；`/rounds/insights` 不得被 `/rounds` 前缀误命中。大屏右边界中点提供手动收起/展开按钮（持久化 `sa.nav.collapsed`）；底部设置区用 `margin-top:auto`，不再使用空 flex 占位节点；高度不足时导航区滚动并把当前项滚入可视区。
- **菜单图标**：`ui/icons.tsx` 自研线性图标，20 个图标**形状必须两两不同**（分组图标不得复用任一二级项图标；历史上「概览」=「看板」都是 grid、「数据」=「资产」都是 assets，已修）。新增/改图标后 `layout/navigation.test.tsx` 会做同名去重 + 渲染形状去重双重校验，撞形即失败。

### 9. 板块页面（`/sectors` + Dashboard 子块）：零口径与容器约定

- **不换算比率**：板块 KPI 直接渲染后端 ratio 串（HHI/effective_n/top3）与 `*_pct`；禁止把 `0.xxxx` ratio 转百分比。
- **偏好条几何**：CSS 宽度用后端绝对百分比串（如 `weight_pct="70.00%"`，去除正负号）赋给自定义属性 `--w`；`active_weight_pct` 只作文本，不做 `Number()`/`parseFloat`/`toFixed`。
- **Dashboard 容器**：板块级容器恰 2 个 `[data-board]`（`asset-overview` / `history-overview`）；`SectorBlock` 是子块，标 `data-board-member="asset-overview"`，测试同时断言两者。
- **概念警示**：概念表无“基准/主动”列，`concept.caveat` 由后端提供并原样渲染（`ui/Caveat.tsx`），前端不拼结论文案。
- **深链**：`/sectors?taxonomy=industry&level=1|2|3&parent=<code>&as_of=<date>`；`level` 用字符串比较回填，不做数值解析。

### 10. 全局 UI 基础设施：Tailwind + Radix（2026-11-19 起，取代 H-1 限定域）

- **范围**：Tailwind 3.4 与 `components/ui` 包装组件对**全站页面**可用；H-1 的“仅 `/import`”限制已被 [`2026-11-19 前端 UI 全局化`](../docs/architecture/2026-11-19-frontend-ui-globalization.md) 取代。
- **Tailwind**：`tailwind.config.ts` 必须保持 `prefix: "tw-"`、`preflight: false`、content 覆盖 `./src/**/*.{ts,tsx}`；唯一入口 `src/styles/tailwind.css` 由 `main.tsx` 引入；颜色/圆角/阴影/层级只映射 `tokens.css`，禁止裸 hex。
- **透明度**：禁止 `tw-bg-primary/50` 这类写法（Tailwind v3 对 `var()` 颜色会静默丢弃 alpha）；需要浅色底用 `*-soft` token 或实体 `surface-2`。
- **Radix 边界**：页面/功能代码禁止直接 `import "@radix-ui/*"`；只能消费 `src/components/ui` 的封装组件。新增 Radix 组件必须先在该目录完成 tokens 化包装、a11y、测试与 `index.ts` 导出，再允许业务使用。
- **导入方式**：页面按需导入子模块 `@/components/ui/<component>`；**不要**从 `@/components/ui` barrel 导入（会把整套 Radix 打进当前页面 chunk，实测约 +10KB gzip）。
- **Portal**：通过 `components/ui/portal.ts` 的 `usePortalContainer()`；默认 `undefined` → `document.body`，不再使用 `#import-portal[data-import-ui]`。
- **门禁**：`eslint.config.js` 的 `no-restricted-imports` + `src/components/ui/architecture.test.ts` 双重校验上述边界；组件 smoke 在 `components.test.tsx`。
- **测试**：jsdom polyfill 集中在 `src/test/setup.ts`；不得注入 `matchMedia` stub（会改变 AppShell 无该 API 时的默认紧凑布局行为）。

## 文件清单

| 路径 | 职责 |
|---|---|
| `packages/api-client/src/http.ts` | 手写传输层：fetch + Bearer + 7807 + 401 刷新 + SSE |
| `packages/api-client/src/api/generated/schema.d.ts` | openapi-typescript 自动生成的 TS 类型（勿手改） |
| `apps/web/src/pages/` | 页面（Import.tsx 上传预览、Trades.tsx 流水、Settings.tsx PAT、ChatHistory.tsx 问答历史） |
| `apps/web/src/layout/` | 两级侧栏 AppShell（大屏 220px 展开 / 中屏 68px 图标+flyout）、navigation 配置与激活匹配、页面标题映射 |
| `apps/web/src/layout/OnboardingGate.tsx` | 根路径账单门（无导入 → `/import?welcome=1`） |
| `apps/web/src/layout/useMediaQuery.ts` | 侧栏展开/紧凑的行为断点 hook（视觉仍由 CSS media query 负责） |
| `apps/web/src/ui/icons.tsx` | Phase 1b 自研线性图标集（不引图标库；含星星助手/问答历史） |
| `apps/web/src/assistant/` | 星星助手悬浮窗（assistant-ui runtime + primitives + SSE 增量显示 + tokens-only 样式） |
| `apps/web/src/components/ui/assistant-dialog.tsx` | 悬浮窗 Radix Dialog 包装（Radix 边界内） |
| `apps/web/src/ui/` | 通用组件（Cursor 游标、Problem 错误态、DataTable 表格；旧 Table.tsx 已移除） |
| `apps/web/src/theme/theme.test.ts` | 偏好回落/持久化/根属性测试 |
| `apps/web/src/data/queryClient.ts` | Phase 1 TanStack Query Client 与 queryKeys 约定 |
| `apps/web/src/charts/geometry.ts` | Phase 1 图表像素投影（零口径唯一白名单） |
| `apps/web/src/ui/status.ts` | Phase 1 两轴状态语义（文案/色调/优先级） |
| `apps/web/src/ui/format.ts` | Phase 1 符号/空值展示辅助（只读后端字符串） |
| `apps/web/src/charts/TrendChart.tsx` | 总资产趋势图（自研 SVG；API-085 资金划转净转入/转出圆环 + hover/focus tooltip + 可展开数据表） |
| `apps/web/src/pages/dashboard/SectorBlock.tsx` | Dashboard 板块子块（4 KPI + 偏好 + 概念警示 + 深链，`data-board-member`） |
| `apps/web/src/pages/Sectors.tsx` | `/sectors` 详情页（行业三级下钻 / 概念暴露，深链与 `keepPreviousData`） |
| `apps/web/src/pages/sectors/SectorTable.tsx` | 板块明细表（行业含基准/主动列；概念含暴露/多归属列） |
| `apps/web/src/pages/sectors.css` | 板块页样式（tokens-only） |
| `apps/web/src/charts/PreferenceBar.tsx` | 偏好条（宽度复用后端百分比串，零口径） |
| `apps/web/src/ui/Caveat.tsx` | 概念多归属警示横幅（文案来自后端 `concept.caveat`） |
| `apps/web/src/pages/dashboard.css` | Phase 1c Dashboard 样式（tokens-only） |
| `apps/web/src/pages/settings.css` | Phase 3a 设置页样式（外观偏好 + PAT，tokens-only） |
| `apps/web/src/pages/detail.css` | Phase 3b 详情/导入页共享样式（tokens-only） |
| `apps/web/src/lib/date.ts` | Phase 3a 本地月份工具（修正 UTC 月份 bug） |
| `apps/web/eslint.config.js` | Phase 4 ESLint flat config + 零口径 no-restricted-syntax |
| `apps/web/src/ui/CommandPalette.tsx` | Phase 4b 命令面板（⌘K/Ctrl+K，combobox+listbox） |
| `apps/web/src/ui/command-palette.css` | Phase 4b 命令面板样式（tokens-only） |
| `apps/web/src/ui/MonthInput.tsx` | Phase 4c 月份输入（iPadOS Safari 降级为年+月 select） |
| `frontend/scripts/check-budget.mjs` | Phase 4c 首屏性能预算门禁（JS ≤220KB gzip / CSS ≤30KB） |
| `.github/workflows/frontend.yml` | Phase 4 前端 CI（lint/typecheck/test/build） |
| `apps/web/src/ui/DataTable.tsx` | Phase 2 统一数据表（粘性表头/列优先级/键盘行/空加载态） |
| `apps/web/src/charts/zero-caliber.test.ts` | 全 src 零口径门禁（geometry 白名单除外） |
| `apps/web/src/styles/tokens.css` | Phase 0 设计 tokens（颜色/字体/间距/圆角/状态/图表/密度），组件只消费语义变量 |
| `apps/web/src/styles/tailwind.css` | 全局 Tailwind 唯一入口（`@tailwind` + 仅作用于 `tw-` 类元素的最小 reset） |
| `apps/web/src/components/ui/` | Radix 二次封装层（button/input/card/table/select/dialog/dropdown/tooltip/tabs/checkbox/popover…） |
| `apps/web/src/components/ui/README.md` | 组件使用与新增 Radix 组件规范 |
| `apps/web/src/components/ui/index.ts` | 包装层统一出口（页面按子模块导入，避免 barrel 膨胀） |
| `apps/web/src/components/ui/architecture.test.ts` | UI 边界门禁（禁止页面直连 Radix/barrel、包装层裸 hex、配置回归） |
| `apps/web/src/components/ui/components.test.tsx` | 包装组件 smoke + a11y |
| `apps/web/src/theme/theme.ts` | Phase 0 主题/密度/趋势色偏好读写（`data-theme`/`data-density`/`data-trend`） |

## 门禁命令

```bash
cd frontend && pnpm -r lint       # eslint（含零口径规则）+ tsc
cd frontend && pnpm -r typecheck   # tsc --noEmit 全量（含 api-client + web + api）
cd frontend && pnpm -r test        # vitest
cd frontend && pnpm -r build       # tsc + vite build
cd frontend && pnpm budget         # 首屏 JS ≤220KB gzip / CSS ≤30KB（需先 build）
make sdk                           # 从后端快照同步 TS 类型（后端改接口后必先跑）
```
