# AGENTS.md — frontend workspace（Vite + React + TS）

**前置**：必读根目录 `AGENTS.md`。本文件只约定 pnpm workspace、跨包边界与 api-client；Web 页面、路由、图表和设计系统规则见 [apps/web/AGENTS.md](apps/web/AGENTS.md)。

## 定位与边界

| 层 | 路径 | 职责 |
|---|---|---|
| API client 传输层 | `packages/api-client/src/http.ts` | 手写 fetch：Bearer 注入、RFC 7807 解析、401 刷新重放、SSE 流 |
| API client 契约接入层 | `packages/api-client/src/contract.ts` | generated 类型的唯一引入口、DTO 别名与编译期契约断言 |
| API client 生成类型 | `packages/api-client/src/api/generated/schema.d.ts` | `openapi-typescript` 自动生成，勿手改 |
| Web 应用 | `apps/web/` | 页面、路由、数据请求、图表与设计系统；专属规则见本目录 `AGENTS.md` |

- Web 必须通过 `@sa/api-client` 访问后端，禁止在页面/组件中另写 `fetch`、axios 或重复 DTO。
- 金额、价格、数量、比率的定点字符串禁止转换为 `number` 参与业务算术；Web 零口径细节与例外见 `apps/web/AGENTS.md`。
- **图标优先使用 `@radix-ui/react-icons`**；页面/功能代码禁止直接 `import "@radix-ui/*"`，需要新图标时先在 `apps/web/src/components/ui/radix-icons.ts` 按需重导出，再按子模块路径消费。导航图标仍使用 `apps/web/src/ui/icons.tsx` 的自研线性图标集（形状唯一性门禁）。

## 1. SDK 类型只从后端契约生成

```bash
make api-snapshot   # 仓库根目录：后端先更新 contracts/openapi.json
make sdk            # 仓库根目录：生成 schema.d.ts
```

- 禁止直接编辑 `packages/api-client/src/api/generated/schema.d.ts`。
- generated 类型只能由 `packages/api-client/src/contract.ts` 引用；客户端 DTO 只能是生成类型的别名或有断言保护的收窄/增强，禁止维护第二份独立契约。
- 接口变更顺序：API-Catalog → OpenAPI 快照 → `make sdk` → 前端接入。

## 2. HTTP 错误统一使用 `ApiProblemError`

```typescript
import { isApiProblemError } from "@sa/api-client";

try {
  await api.imports.commit(body, idempotencyKey);
} catch (err) {
  if (isApiProblemError(err)) {
    const problem = err.problem;
    showError(problem.user_message, problem.what_to_do);
  }
}
```

- UI 直接展示后端 RFC 7807 的 `code/user_message/what_to_do/retryable/request_id/errors`。
- 禁止在 catch 中读取 `err.response.data.message` 或自行猜测后端错误结构。

## 3. 会话与 401 刷新

```typescript
const client = createClient({
  baseUrl: "/api/v1",
  getToken: getTokens,
  onTokens: saveTokens,
  onUnauthorized: () => {
    // 清会话并跳登录；Web 的全局组合根是 apps/web/src/client.ts
  },
});
```

- access token 只存内存；refresh token 由后端 HttpOnly cookie 承载，前端不读、不传。
- 禁止把 access/refresh 写入 `localStorage`/`sessionStorage`；`apps/web/src/store/session.ts` 会清理历史令牌键。主题等非敏感偏好不受此限制。
- 普通请求与通用 `stream` 对可刷新的 401 自动刷新一次并重放；刷新失败触发 `onUnauthorized`。
- 页面刷新后由 `api.session.restore()` 通过 cookie 静默恢复会话。

## 4. SSE 使用 fetch 流，不使用 `EventSource`

- `EventSource` 不能携带 Bearer 头；api-client 使用 `fetch` + `ReadableStream` 解析 `event/data/id`。
- 任务进度断线续传通过 `Last-Event-ID`；调用方保存最后收到的事件 id。
- SSE 只是优化，任务终态必须有 `GET /jobs/{id}` 低频轮询兜底；Web 公共实现位于 `apps/web/src/lib/useJobCompletion.ts`，不要为每个页面复制一套流解析和轮询。

## Web 规则入口

进入 `apps/web/` 前必须阅读 [apps/web/AGENTS.md](apps/web/AGENTS.md)，其中包含：

- 零口径与 SVG + Nivo 图表边界；
- 报告页 `/reports` 已真实化：详情用 `ReactMarkdown`（不启用 raw HTML）渲染后端 `content`，执行过程复用 `assistant/timeline.tsx` 的 `TraceDetailTimeline` + trace API（events / tool_calls / llm_calls 与问答历史同源），不整页复用 `ChatHistory`；
- 报告分享（2026-12-18）：`/reports` 右侧栏分享卡走 API-130/043/045，`/s/:token` 是 `RequireAuth` 之外的公开只读路由（API-044），正文与登录页共用 `src/ui/ReportBody.tsx`；公开页不渲染 trace/工具/账号信息，并设置 `noindex`；
- 人物画像分享（2026-12-28）：`/persona` 页头统一 `components/SharePopover.tsx`（与报告分享共用，按钮无活跃链接为「生成分享链接」、已有链接为「查看分享链接」，弹层仅提示分享内容安全）走 API-169/168/170，`/s?token=xxx&type=persona` 是公开只读路由（API-171），仅复用「总体概览」「数据源与证据」两模块（`pages/persona/PersonaSections.tsx`，`readOnly` 隐藏写操作/跳转）；404/410 由前端 `replace` 跳 `/404`，429/5xx 留页可重试；nginx 白名单已加入 `/s` 与 `/404`；公开分享页共用 `SharedFooter`（应用地址 + 宣传语，不含下载按钮）；图片下载在登录侧 `SharePopover` 的「图片分享」（下载图标，API-172：Playwright 2x 截图，按 `html title_时间戳.png` 下载，移动端请求 `device=mobile` 以 440 设备宽度生成）；
- 本人审计页 `/audit` 是独立顶层语义路由（API-065）：只读本人事件列表 + `action`/`target_type`/`from`/`to` 过滤 + 服务端游标分页；`source=null` 显示「未记录」；不做导出、图表与 admin 聚合（API-066 仍为 API-only），不引入新状态库；
- TanStack Query 迁移期规则与登录守卫；
- tokens、主题、导航与板块页约定；
- Tailwind、Radix 包装层与测试边界。

## 关键文件

| 路径 | 职责 |
|---|---|
| `packages/api-client/src/http.ts` | fetch 传输、错误、认证、SSE 与 API 方法 |
| `packages/api-client/src/contract.ts` | generated 类型唯一接入与契约断言 |
| `packages/api-client/src/api/generated/schema.d.ts` | 自动生成的 OpenAPI 类型，勿手改 |
| `apps/web/src/client.ts` | Web 全局 api-client 组合根 |
| `apps/web/AGENTS.md` | Web 应用专属规范 |
| `scripts/check-budget.mjs` | 首屏入口 chunk 性能预算 |
| `../.github/workflows/frontend.yml` | 前端 CI：lint/typecheck/test/build/budget |

## 门禁命令

```bash
cd frontend && pnpm -r lint        # Web ESLint + 两个包的 TypeScript 检查
cd frontend && pnpm -r typecheck   # api-client + Web（含 Vite/node 配置）
cd frontend && pnpm -r test        # Vitest
cd frontend && pnpm -r build       # TypeScript + Vite；含 guide SSR 预渲染
cd frontend && pnpm budget         # 需先 build；首屏 JS ≤220KB gzip / CSS ≤30KB gzip
make sdk                           # 仓库根目录；后端接口变更后同步 TS 类型
```
