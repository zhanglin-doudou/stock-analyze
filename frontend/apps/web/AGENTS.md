# AGENTS.md — apps/web

**前置**：先读仓库根目录 `AGENTS.md` 与 `frontend/AGENTS.md`。本文件约定 Web 页面、路由、数据请求、图表、设计系统与测试；api-client 传输和生成类型规则由上层文件负责。

## 当前技术栈

- Vite + React 18 + TypeScript，React Router 页面级懒加载。
- TanStack Query 已接入，但仍有 `useState/useEffect` 数据流，处于渐进迁移状态。
- 图表为自研 SVG + 懒加载 Nivo 的混合实现；不是纯 SVG，也尚未切换到 `/views/*` 主路径。
- Tailwind 3.4（`tw-` 前缀）+ `components/ui` Radix 二次封装层，全站可用。
- 可访问性目标为 WCAG 2.2 AA，状态不能只靠颜色表达。

## 1. 零口径：不解析、不换算、不补格式

```typescript
// DON'T — 把后端定点字符串转为浮点数做业务算术
const total = trades.reduce((sum, trade) => sum + Number(trade.amount), 0);
```

- 金额、价格、数量、比率及 `*_display` / `*_pct` 直接渲染后端字符串；前端不聚合、不换算、不补零、不四舍五入。
- 业务源码禁止 `parseFloat` / `parseInt` / `Number()` / `toFixed`。`eslint.config.js` 与 `src/charts/zero-caliber.test.ts` 双重门禁，测试文件与 `src/charts/geometry.ts` 是唯一豁免。
- `geometry.ts` 的豁免只用于 domain → pixel 几何投影，不得借此解析或计算业务指标。
- 后端契约本身提供的计数、标度整数等 `number` 字段可直接渲染或交给 Nivo；禁止先把定点字符串转成 `number`。纯视觉的坐标、尺寸和刻度计算不得演变成业务聚合。
- 金额/比率列右对齐并使用 `font-variant-numeric: tabular-nums`；空值按现有展示辅助处理，禁止用 0 冒充缺失。

## 2. 数据请求与路由

### TanStack Query（迁移期）

- 新页面和新数据流优先使用 `useQuery` / `useMutation`；未迁移页面可暂时保留 `useState/useEffect`，不要为同一资源再叠一套平行数据层。
- Query key 按资源前缀组织，公共 key 放在 `src/data/queryClient.ts`；页面特有 key 至少保持相同的前缀风格。
- mutation 成功后按资源前缀 `invalidateQueries`，不要手工复制修改服务端列表数据。
- 全局默认值由 `createQueryClient()` 管理；测试使用独立 client，避免缓存串用。

### 路由与登录守卫

- `src/router.tsx` 的 `RequireAuth` 只负责登录态：未登录访问根路径跳 `/guide`，访问深层受保护页跳 `/login?next=...`；当前没有角色 403 路由守卫。
- `/rounds-insights` 是一级路由（不再挂在 `/rounds/` 下），导航激活按精确匹配，不能被 `/rounds` 前缀吞掉。
- 未完成的导出等只使用明确的 `FeaturePlaceholder`，禁止伪造数据或下载；`/reports` 已真实化（2026-12-13），不得回退占位。
- `/s/:token` 是公开只读报告分享路由（API-044，2026-12-18）：必须注册在通配 `*` 之前、`RequireAuth`/AppShell 之外；页面不读会话、不跳登录，只展示后端快照并设置 `noindex`。
- 两个公开分享页共用 `components/SharedFooter.tsx`（应用地址=当前 origin + 宣传语 `APP_SLOGAN`），顶栏不再放下载按钮；图片下载统一走登录侧分享 Popover 的「图片分享」（API-172），工具函数在 `lib/shareImage.ts`。
- `/s?token=xxx&type=persona` 是公开人物画像分享路由（API-171，2026-12-28）：`/s` 与 `/s/:token` 均在 `RequireAuth`/AppShell 之外；缺参/类型不符/API 404/410 一律 `<Navigate to="/404" replace />`，429/5xx 留页重试；公开页仅渲染 `PersonaSections` 的两个 `readOnly` 模块；`/404` 为公开 SPA 路由，nginx 白名单含 `/s` 与 `/404`。
- `/audit` 是独立顶层语义路由（本人审计），只在全局导航「数据」组有一个入口；不得在 Settings/Dashboard 等页面内嵌子路由或标签。

### 本人审计页 `/audit`（API-065）

- 只读本人事件列表：`action`/`target_type`/`from`/`to` 筛选 + 服务端游标（`limit`/`cursor`/`has_more`），复用 `DataTable`/`FilterBar`/`Cursor`/`ProblemView`，不引入新状态库。
- 只渲染后端字段：`source=null` 显示「未记录」，`request_id`/`ip_hash` 为空显示占位符且不隐藏列；`at` 是后端 UTC 字符串，页面按浏览器本地时区展示，不做时区推断或切桶。
- 不做导出、图表、admin 聚合与前端聚合/脱敏；`INVALID_CURSOR` 等 RFC 7807 错误原样展示。

### 报告分享（2026-12-18）

- `/reports` 右侧 `.reports-period` 日历上方是统一分享入口 `components/SharePopover.tsx`（报告分享与画像分享共用）：按钮文案无活跃链接为「生成分享链接」、已有链接为「查看分享链接」，弹层只保留分享内容安全提示 + 链接/复制/图片分享/撤销；「图片分享」使用下载图标，调 API-172 对 `share.url` 截图并按 `html title_时间戳.png` 下载，`device` 由 `lib/shareImage.ts` 按移动端/桌面端区分（移动端 440 设备宽度）；报告侧打开时用 API-130 回显活跃链接，创建 API-043 直接使用后端 `share.url`，撤销 API-045 走 `AlertDialog` 二次确认，失败留在弹层内重试。
- 仅 `status=succeeded` 且有正文的报告可分享；弹层只提示分享内容安全，不再展示有效期/创建时间等业务说明，前端不自行拼有效期。
- 公开页 `/s/:token` 只渲染 API-044 快照；正文抽到 `src/ui/ReportBody.tsx` 共用，不展示 trace/工具/用户信息，也不做任何金额/比例计算。
- 复制逻辑统一走 `src/lib/useCopy.ts`；新增复制入口不要重复写 clipboard 状态机。

### 人物画像分享（2026-12-28）

- `/persona` 页头共用 `components/SharePopover.tsx` 并绑定当前精确区间：打开/切区间走 API-169 回显，生成走 API-168（首次 201、已有 200 同链接），撤销走 API-170 + `AlertDialog` 二次确认；无精确区间快照（API-158 covering 回退不可分享）时禁用并提示。
- 公开页 `pages/SharedPersona.tsx` 走 API-171，只读复用 `pages/persona/PersonaSections.tsx`（`PersonaOverviewSection` / `PersonaDataEvidenceSection`，`readOnly` 隐藏生成短评、调整认知策略等入口；短评仅 `status=ok` 展示）；不展示对比/历史/账号信息。
- 复制走 `src/lib/useCopy.ts`；公开页设置 `noindex, nofollow, noarchive` 与标题，不读取会话、不跳登录。

### Vite 开发代理

- `/api` 代理到 `http://127.0.0.1:8000`，配置只改 `vite.config.ts`。
- 生产构建按同源部署；不要在业务代码中硬编码后端主机。

## 3. 设计系统、主题与图表

- **视觉变量唯一来源**：`src/styles/tokens.css`。组件消费语义 token，禁止新增私有 hex；新增 token 时同步 `tailwind.config.ts` 及 UI 全局化设计文档。
- **主题偏好**：`src/theme/theme.ts` 支持 `light/dark/system`；`system` 解析后写入 `<html data-theme="light|dark">`，同时维护 `data-density="cozy|compact"` 与 `data-trend="red-up|green-up"`。默认 `light + cozy + red-up`。
- **状态语义**：`build_state` 与 `data_status` 共用 status token；状态必须同时有文案/形状，不能只用颜色。
- **趋势图**：`src/charts/TrendChart.tsx` 使用自研 SVG；几何投影集中在 `geometry.ts`。总资产图资金划转圆环由 API-085 `cashflow_direction` 驱动，金额直接使用后端定点串。
- **其他图表**：Dashboard、回合洞察和板块概念图使用 Nivo，并通过外层组件懒加载；数据来自后端计数/标度整数与展示串，前端不重算业务口径。
- **后端视图**：`GET /views/*` 不是当前消费主路径，新增图表不得假设它已可用；若未来切换，应先更新后端契约与本文件。
- **快捷键**：`⌘K` / `Ctrl+K` 打开命令面板，`Esc` 关闭。

## 4. 导航与图标

- 一级分组固定为「核心 / 分析 / 数据」，配置集中在 `src/layout/navigation.ts`；手风琴互斥展开，默认展开当前路由组。
- 大屏显示图标和中文，中屏仅图标并提供 hover 文案与点击 flyout；手动收起状态持久化到 `sa.nav.collapsed`。
- 高度不足时导航区域滚动，并将当前项带入可视区；设置区保持在底部。
- `src/ui/icons.tsx` 承载导航用的自研线性图标集；分组/二级项/设置项图标仍须两两不同。
- **图标优先使用 `@radix-ui/react-icons`**：页面/功能代码经 `src/components/ui/radix-icons.ts` 按需重导出后消费，禁止直接 `import "@radix-ui/*"`；新增动作类图标先确认 Radix 已有等价图标。
- 图标唯一性由 `src/layout/navigation.test.tsx` 校验；不要再用固定图标数量作为约束。

## 5. 板块页与 Dashboard 子块

- 行业/概念 KPI、ratio 与 `*_pct` 直接渲染后端值，禁止把 ratio 自行换算成百分比。
- 偏好条 CSS 宽度复用后端 `weight_pct` 绝对百分比串，只去除正负号并写入 `--w`；`active_weight_pct` 仅作文本。
- Dashboard 板块容器保持 `asset-overview` / `history-overview` 两个 `[data-board]`；`SectorBlock` 使用 `data-board-member="asset-overview"`。
- 概念表不显示行业“基准/主动”列；`concept.caveat` 由 `ui/Caveat.tsx` 原样渲染，前端不拼新结论。
- 深链格式：`/sectors?taxonomy=industry&level=1|2|3&parent=<code>&as_of=<date>`；`level` 用字符串白名单回填，不做数值解析。
- 行业层级按目录动态展示；THS 当前为扁平 L1，不要把“三级下钻”写成所有分类版本都必须具备的固定能力。概念恒为 L0。

## 6. 组件复用与新增边界

开发 UI 前先检索 `src/components/ui/`、`src/ui/` 及同功能目录，必须按以下优先级选择，禁止在未确认已有能力前另起一套实现：

1. **直接复用项目组件**：优先使用现有基础组件、业务通用组件和同功能组件，包括 `Button`/`Input`/`Select`/`Dialog`、`DataTable`、`FilterBar`、`ProblemView`、`Toaster`、`MonthInput`、`JobProgress` 等。
2. **扩展现有组件**：能力接近但不完全满足时，优先通过 props、variant、组合或插槽扩展；保持现有调用方行为和零口径不变，禁止复制源码后创建平行组件。
3. **封装 Radix**：没有合适的项目组件、但 Radix 能提供对应交互原语时，先在 `src/components/ui/` 完成 tokens 化、a11y、测试和导出，再由页面消费；页面不得直接引入 Radix。
4. **最后才独立实现**：仅当前三类都无法满足时才自行实现，并先说明现有组件和 Radix 无法满足的具体原因；仍需遵守 tokens、a11y、测试和零口径要求。

常见应优先封装而非重复写 JSX/交互的场景：

- 表单与筛选：输入、选择、勾选、开关、日期/期间、搜索和组合筛选条件。
- 数据展示：卡片/KPI、状态徽标、表格、分页/游标、加载/空态/错误态及后端字符串的统一展示。
- 弹层与反馈：对话框、确认操作、下拉菜单、popover、tooltip、toast 和进度反馈。
- 跨模块复用的业务组合：旗标/口径说明、导入步骤、任务进度、修订表单，以及重复的图表图例/tooltip/空态。
- 同一交互在多个页面或模块重复出现，或需要统一键盘操作、焦点管理、ARIA 和响应式行为时，应提取共享组件；仅一次性的静态布局或几行简单 JSX 不为复用而强行抽象。

组件放置边界：无业务语义的通用原语/Radix 包装放 `src/components/ui/`；跨页面共享的应用组件放 `src/ui/`；仅服务单个功能域的组件放对应 `pages/<feature>/` 或功能目录。

### 时间显示：`FromNow` / `formatDateTime`（2026-12-21）

- **非列表**（详情、卡片、面板、弹层、页头）显示 `created_at` / `updated_at` / `deleted_at` 一律使用 `src/ui/FromNow.tsx`：正文为相对时间（如「3 分钟前」），hover / 键盘聚焦的 tooltip 显示 `YYYY-MM-DD HH:mm:ss` 绝对时间，`<time datetime>` 同步写入 ISO 值。
- **列表**（`DataTable` 列、`<table>` / `<ul>` 行）内的时间直接调用 `formatDateTime(value)` 输出 `YYYY-MM-DD HH:mm:ss`，不要逐行挂 tooltip。
- 两个能力都来自 `src/lib/datetime.ts`（dayjs + `zh-cn` + `relativeTime` 插件）：页面禁止自行 `toLocaleDateString` / `toLocaleTimeString` / 手拼 `new Date()`，也不要另写一份相对时间实现。
- 空值交给 `FromNow` 的 `fallback`（默认「—」）或调用方占位；非法值原样输出，禁止渲染 `Invalid Date`。
- 其他业务时间（`generated_at`、`expires_at`、审计 `at` 等）在非列表处同样优先 `FromNow`，无法相对化时用 `formatDateTime`；会话内聊天时间仍用 `formatChatTime`。

## 7. Tailwind 与 Radix 边界

- Tailwind 全站可用，但必须保持 `prefix: "tw-"`、`preflight: false`，content 覆盖 `./src/**/*.{ts,tsx}`；唯一样式入口 `src/styles/tailwind.css` 由 `main.tsx` 引入。
- 禁止 `tw-bg-primary/50` 等透明度写法：Tailwind v3 对 `var()` 颜色会丢失 alpha。浅色底使用 `*-soft` token 或实体 `surface-2`。
- 页面/功能代码禁止直接 `import "@radix-ui/*"`，只能消费 `src/components/ui` 的封装。新增 Radix 组件先完成 tokens 化、a11y、测试和 `index.ts` 导出。
- 页面按需导入 `@/components/ui/<component>`，禁止从 `@/components/ui` barrel 导入。
- Portal 通过 `components/ui/portal.ts` 的 `usePortalContainer()` 获取；默认 `null`，由 Radix 挂到 `document.body`，不要恢复旧 `#import-portal`。
- `eslint.config.js` 与 `src/components/ui/architecture.test.ts` 校验上述边界；包装组件 smoke/a11y 测试位于 `components.test.tsx`。
- jsdom 全局 polyfill 集中在 `src/test/setup.ts`，其中禁止注入全局 `matchMedia` stub。特定测试可局部 stub `matchMedia`，但必须像 `AppShell.test.tsx` 一样在 `afterEach` 恢复原值，避免泄漏到其他测试。

## 8. 目录速查

| 路径 | 职责 |
|---|---|
| `src/pages/` | 页面与页面级子组件/样式 |
| `src/layout/` | AppShell、导航配置、登录后引导门与响应式行为 |
| `src/router.tsx` | 路由表、懒加载与 `RequireAuth` |
| `src/client.ts`、`src/store/session.ts` | API 组合根与内存会话 |
| `src/data/` | QueryClient、queryKeys 与服务端偏好数据流 |
| `src/charts/` | SVG 趋势图、几何白名单、偏好条与零口径门禁 |
| `src/pages/**/*Nivo.tsx` | 懒加载 Nivo 实现；外层非 Nivo 文件负责数据投影 |
| `src/components/ui/` | Radix 二次封装层与架构/smoke 测试 |
| `src/ui/` | 通用表格、错误态、状态、格式、命令面板等 |
| `src/assistant/` | 星星助手、SSE 增量显示与回放轨迹 |
| `src/theme/`、`src/styles/` | 偏好读写、tokens、Tailwind 与打印样式 |
| `src/guide/` | 独立使用引导页及 SSR 预渲染入口 |
| `src/test/setup.ts` | jsdom 全局最小 polyfill |

## 门禁命令

```bash
cd frontend && pnpm --filter web lint
cd frontend && pnpm --filter web typecheck
cd frontend && pnpm --filter web test
cd frontend && pnpm --filter web build
cd frontend && pnpm -r build && pnpm budget   # 首屏预算需完整构建产物
```
