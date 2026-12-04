# Electron 桌面端开发设计

> 日期：2026-12-03  
> 状态：设计稿（待评审）  
> 范围：`frontend/apps/desktop` 新增、`Makefile` 打包命令  
> **待定项**：渲染模式二选一——方案 A（本地产物复用，`loadFile`）/ 方案 B（远程站点壳，`loadURL` 访问 `https://www.xingst.site`），见 §2.1

---

## 1. 背景与目标

### 1.1 背景

现有前端为纯 Web SPA（`frontend/apps/web`，Vite + React + TS），通过浏览器访问。桌面端价值：

- **一键启动**：无需手动打开浏览器、输入 URL，降低本地用户使用门槛。
- **本地文件导入**：Electron 可提供系统级文件选择对话框，提升券商对账单导入体验。
- **独立窗口**：支持独立窗口尺寸记忆、全屏、系统快捷键，复盘时更专注。
- **离线壳**：后端未启动时仍显示应用外壳与引导提示，而非浏览器「无法访问此网站」。

### 1.2 目标

1. 在 `frontend/apps/desktop` 新增 Electron 应用，复用 `apps/web` 全部页面与组件。
2. 提供开发模式（Vite dev server + Electron 热重载）与生产打包（`electron-builder`）。
3. 在 `Makefile` 新增 `desktop-dev`、`desktop-build`、`desktop-pack` 命令。
4. 首版支持 macOS，预留 Windows / Linux 打包配置。

### 1.3 非目标

- 不实现自动更新（二期再评估）。
- 不改动 `apps/web` 业务页面逻辑（除必要的环境适配外）。
- 不引入第二套 UI 组件库，桌面端完全复用现有 tokens + Radix 封装。

---

## 2. 方案选型

| 维度 | 候选 | 选择 | 理由 |
|---|---|---|---|
| 桌面框架 | Electron / Tauri / NW.js | **Electron** | 团队零学习成本；生态最成熟；`electron-builder` 打包链路完整；现有 Web 技术栈直接复用。 |
| 构建工具 | electron-vite / 手动 tsc + vite | **electron-vite** | 官方模板成熟；主/preload/渲染三端配置统一；与现有 Vite 配置兼容。 |
| 打包工具 | electron-builder / electron-forge | **electron-builder** | 配置声明式；支持 dmg/nsis/AppImage；CI 集成文档完善。 |
| 进程语言 | JavaScript / TypeScript | **TypeScript** | 与全仓一致；主进程代码需类型安全。 |
| 渲染模式 | 方案 A：本地产物复用 / 方案 B：远程站点壳 | **待定（见 §2.1）** | 两种模式各有取舍，需根据是否需要离线、是否要改前端来决策。 |

---

### 2.1 渲染模式对比：方案 A vs 方案 B

桌面端有两种渲染模式，**二选一**（首版不混合）：

| 维度 | 方案 A：本地产物复用（`loadFile`） | 方案 B：远程站点壳（`loadURL`） |
|---|---|---|
| 渲染内容来源 | 打包时内嵌 `apps/web` 的 `dist/` 产物 | 运行时直接加载 `https://www.xingst.site` |
| 核心代码 | `win.loadFile(path.join(__dirname, "../renderer/index.html"))` | `win.loadURL("https://www.xingst.site")` |
| 包体积 | 大（含全部前端静态资源，约几 MB ~ 十几 MB） | 小（仅 Electron 运行时 + 主进程代码，约 100MB+ 但不含前端资源） |
| 前端改动 | 需适配 API base URL、路由回退、IPC 分支 | **零改动**（线上站点原样运行） |
| 离线可用性 | ✅ 前端可离线展示（后端 API 仍需联网） | ❌ 无网络即白屏 |
| UI 与线上一致性 | 需随发版重新打包 | 站点更新即时生效，壳无需发版 |
| 登录态 | 复用 `localStorage`（与 Web 一致） | 用 Electron `session`/`partition` 持久化 cookie |
| 路由刷新 | 需主进程拦截 `file://` 回退（见 §5.1） | 线上 nginx 已处理，无需额外逻辑 |
| API 地址 | 需运行时配置（见 §5.2） | 同源，无需配置 |
| 文件导入增强 | 可接系统文件对话框（IPC） | 受浏览器安全模型限制，仍用 `<input type="file">` |
| 自动更新前端 | 需重新打包发布 | 站点发布即同步 |
| 安全面 | 加载本地可信资源，攻击面小 | 加载远程内容，需严格 session/CSP/外链拦截 |
| 适用场景 | 需要离线壳、本地化增强、独立发版节奏 | 只想快速给线上站套个桌面壳、零前端改动 |

**关键决策点（需人工确认）**：

1. 桌面端是否需要**离线可用**？（后端不可用时仍能看到界面与历史数据）
2. 是否需要**桌面端特有的本地能力**（系统文件对话框、窗口控制按钮、托盘）？
3. 前端发版节奏是否要与桌面端**解耦**（站点更新不触发桌面端发版）？

- 若 1/2 为是 → 选 **方案 A**。
- 若 3 为是且 1/2 为否 → 选 **方案 B**（最快落地、零前端侵入）。

> 经验教训（来自历史 Electron 壳项目）：在未确认上述边界前直接落地，容易出现「域名不可解析回退 localhost」「为绕过混合内容关闭 webSecurity 放大攻击面」等偏航。本设计先冻结边界再编码。

---

## 2A. 方案 B 详细设计（远程站点壳模式）

> 本节仅在选定方案 B 时生效；选定方案 A 时可忽略。

### 2A.1 架构

```
┌──────────────────────────────────────────────┐
│ Electron 主进程                                │
│  ├── 窗口生命周期 / 尺寸记忆                    │
│  ├── session 管理（持久化 cookie，隔离分区）    │
│  ├── setWindowOpenHandler（外链 → 系统浏览器） │
│  ├── 权限请求拦截（媒体/通知按需允许或拒绝）    │
│  └── 菜单 / 快捷键                             │
└──────────────────────────────────────────────┘
                    │ loadURL
┌──────────────────────────────────────────────┐
│ 渲染进程（Chromium）加载 https://www.xingst.site │
│  └── 线上站点原样运行，零前端改动               │
└──────────────────────────────────────────────┘
```

### 2A.2 主进程核心代码

```typescript
// main/index.ts
import { app, BrowserWindow, shell, session } from "electron";
import path from "node:path";

const REMOTE_URL = process.env.STOCK_DESKTOP_REMOTE_URL ?? "https://www.xingst.site";
// 持久化分区：cookie/localStorage 跨启动保留，且与系统浏览器隔离
const PARTITION = "persist:stock-desktop";

function createWindow(): void {
  const win = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1024,
    minHeight: 640,
    titleBarStyle: "hiddenInset", // macOS
    webPreferences: {
      partition: PARTITION,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,          // 保持默认，不全局关闭
    },
  });

  // 外链（target=_blank / window.open）一律交给系统默认浏览器
  win.webContents.setWindowOpenHandler(({ url }) => {
    void shell.openExternal(url);
    return { action: "deny" };
  });

  // 权限请求白名单：仅允许通知，其余（摄像头/麦克风/地理位置）默认拒绝
  win.webContents.session.setPermissionRequestHandler((_wc, permission, callback) => {
    callback(permission === "notifications");
  });

  void win.loadURL(REMOTE_URL);
}

app.whenReady().then(createWindow);
```

### 2A.3 关键注意事项

1. **保持 `webSecurity: true`**：不全局关闭。线上站点为 HTTPS，不存在混合内容问题；若后续需加载本地 HTTP 资源，应针对特定域名/协议做白名单，而非全局关闭（历史教训）。
2. **`partition: "persist:stock-desktop"`**：cookie 与 localStorage 持久化且独立分区，避免污染系统浏览器，也避免多实例串号。
3. **URL 规范化**：`REMOTE_URL` 从环境变量读取，启动前用 `new URL()` 校验，失败则拒绝启动并提示（避免 `ERR_ABORTED` 类导航错误）。
4. **导航拦截**：`will-navigate` 事件可限制只能在 `xingst.site` 域内导航，防止被重定向到恶意站点。
5. **证书**：线上使用正规 CA 证书，无需 `certificate-error` 处理；若切换到自签证书环境，需明确用户知情后再针对性放行。
6. **加载失败兜底**：`did-fail-load` 时展示内嵌的离线提示页（本地 HTML），而非白屏。

### 2A.4 方案 B 的 Makefile

方案 B 不需要构建 `apps/web`，命令更简单：

```makefile
.PHONY: desktop-dev
desktop-dev:
	@cd frontend && pnpm --filter @sa/desktop dev

.PHONY: desktop-build
desktop-build:
	@cd frontend && pnpm --filter @sa/desktop build

.PHONY: desktop-pack
desktop-pack: desktop-build
	@cd frontend && pnpm --filter @sa/desktop dist
```

---

## 3. 总体架构

### 3.1 进程模型

```
┌─────────────────────────────────────────────────────────┐
│  Electron 主进程 (Node.js)                               │
│  ├── 窗口生命周期管理                                     │
│  ├── 系统菜单 / 快捷键                                    │
│  ├── IPC 服务（文件对话框、窗口控制、版本信息）             │
│  └── 静态文件服务（生产模式，拦截 file:// 路由回退）        │
└─────────────────────────────────────────────────────────┘
                           │ contextBridge (safe IPC)
┌─────────────────────────────────────────────────────────┐
│  Preload 脚本 (隔离上下文)                                │
│  └── 暴露 `window.electronAPI` 最小接口集                  │
└─────────────────────────────────────────────────────────┘
                           │
┌─────────────────────────────────────────────────────────┐
│  渲染进程 (Chromium)                                     │
│  └── 加载 `apps/web` 构建产物（CSR SPA）                  │
│      ├── 开发：http://127.0.0.1:5173                     │
│      └── 生产：file://.../dist/index.html                │
└─────────────────────────────────────────────────────────┘
```

### 3.2 与 `apps/web` 的关系

- **产物复用**：桌面端不新增任何业务页面。`apps/web` 执行 `vite build` 后，将 `dist/` 拷贝为桌面端渲染层资源。
- **SSR guide 页面**：`apps/web` 的 `guide/index.html` 为独立静态页，桌面端**不加载**该入口；启动后直接进入 SPA `/login` 或 `/`。
- **API base URL**：桌面端无法依赖 Vite dev proxy，需通过运行时配置指定后端地址（见 §5.2）。

---

## 4. 目录结构

```
frontend/apps/desktop/
├── package.json                  # name: "@sa/desktop"
├── electron.vite.config.ts       # 三端构建配置
├── electron-builder.yml          # 打包配置
├── tsconfig.json                 # 主/preload TS 配置
├── tsconfig.node.json
├── src/
│   ├── main/
│   │   ├── index.ts              # 主进程入口：app 生命周期、窗口创建
│   │   ├── window.ts             # 窗口选项、尺寸记忆、加载 URL/文件
│   │   ├── menu.ts               # 系统菜单（含刷新、开发者工具、全屏）
│   │   ├── ipc.ts                # IPC handler 注册
│   │   └── security.ts           # CSP、webContents 安全限制
│   ├── preload/
│   │   └── index.ts              # contextBridge 暴露 electronAPI
│   └── shared/
│       └── ipc.ts                # 主/渲染共享的 IPC channel 与类型
├── build/
│   ├── icon.icns                 # macOS 图标
│   ├── icon.ico                  # Windows 图标（预留）
│   └── icon.png                  # Linux 图标（预留）
└── scripts/
    └── copy-web-dist.mjs         # 构建后拷贝 apps/web/dist → desktop 资源目录
```

### 4.1 `package.json` 关键字段

```json
{
  "name": "@sa/desktop",
  "version": "0.1.0",
  "private": true,
  "type": "module",
  "main": "out/main/index.js",
  "scripts": {
    "dev": "electron-vite dev",
    "build": "electron-vite build && node scripts/copy-web-dist.mjs",
    "pack": "electron-builder --dir",
    "dist": "electron-builder",
    "dist:mac": "electron-builder --mac",
    "dist:win": "electron-builder --win",
    "dist:linux": "electron-builder --linux"
  }
}
```

---

## 5. 关键设计

### 5.1 路由适配（BrowserRouter → file:// 回退）

`apps/web` 使用 `react-router-dom` 的 `BrowserRouter`。在 Electron 生产模式下加载 `file://` 时，刷新 `/trades` 会指向不存在的文件。

**方案：主进程拦截导航，统一回退到 `index.html`。**

```typescript
// main/security.ts 或 window.ts
import { protocol } from "electron";

// 生产模式注册 file:// 协议拦截
protocol.registerFileProtocol("file", (request, callback) => {
  const pathname = decodeURIComponent(new URL(request.url).pathname);
  // 仅当请求路径无扩展名且不是静态资源时，回退到 index.html
  if (!pathname.includes(".") && !pathname.startsWith("/static/")) {
    return callback({ path: path.join(webDistPath, "index.html") });
  }
  return callback({ path: pathname });
});
```

> 备选方案：将 `apps/web` 路由改为 `HashRouter`。改动更小，但 URL 带 `#`，与 Web 版体验不一致。**推荐主进程拦截方案**，保持 URL 语义一致。

### 5.2 API Base URL 配置

桌面端渲染进程无法使用 Vite 的 `/api` proxy，需要运行时确定后端地址。

**方案：三级配置优先级**

1. **环境变量**：`STOCK_API_BASE_URL`（打包时注入，用于自定义部署）。
2. **用户设置**：桌面端「设置 → 连接」页面提供 API 地址输入框，持久化到 `localStorage`。
3. **默认值**：`http://127.0.0.1:8000`。

**实现方式**：

- `apps/web` 的 `api-client` 已支持传入 `baseUrl`。
- 桌面端 preload 暴露 `electronAPI.getApiBaseUrl()`，从主进程读取环境变量或返回默认值。
- 渲染进程在创建 `api-client` 前，先读取 `localStorage` 覆盖值，再读 `electronAPI`，最后 fallback。
- **注意**：`apps/web` 需要小幅修改 `api-client` 初始化逻辑，支持异步获取 baseUrl 或从外部读取配置。

### 5.3 认证 Token 存储

- **已变更（ADR-0027，2026-12-04）**：Web 端 access 只存内存、refresh 走 HttpOnly cookie，不再使用 `localStorage`。
- 桌面端复用同一方案：`persist:stock-desktop` 分区自带 cookie jar；加载远程站点（§2 方案 B）时天然同源；若改为本地壳 + 远程 API，需给 `createClient` 设 `credentials: "include"`，并注意 Chromium 对第三方 cookie 的限制。

### 5.4 窗口管理

- **默认尺寸**：1440 × 900，最小 1024 × 640。
- **尺寸记忆**：`BrowserWindow` 关闭时保存 bounds 到 `userData/window-bounds.json`，启动时恢复。
- **标题栏**：macOS 使用 `titleBarStyle: "hiddenInset"`，保留原生红绿灯；Windows/Linux 使用默认边框。
- **加载页**：窗口创建后先显示极简 loading HTML（内联），待 `did-finish-load` 后隐藏，避免白屏。

### 5.5 系统菜单与快捷键

| 菜单 | 功能 | 快捷键 |
|---|---|---|
| 应用 | 关于 / 退出 | `Cmd+Q` |
| 编辑 | 复制 / 粘贴 / 全选 | 系统默认 |
| 视图 | 刷新 / 强制刷新 / 开发者工具 / 全屏 | `Cmd+R` / `Cmd+Shift+R` / `Cmd+Alt+I` / `Ctrl+Cmd+F` |
| 窗口 | 最小化 / 关闭 | `Cmd+M` / `Cmd+W` |
| 帮助 | 打开使用指南（外链浏览器） | - |

### 5.6 安全策略

- `contextIsolation: true`
- `nodeIntegration: false`
- `sandbox: true`
- `webSecurity: true`
- `allowRunningInsecureContent: false`
- 禁止 `new-window` 事件直接创建窗口，统一通过 `shell.openExternal` 外链。
- 生产模式禁用开发者工具（可通过环境变量 `ELECTRON_ENABLE_DEVTOOLS=1` 临时开启）。

### 5.7 IPC 接口（首版最小集）

| Channel | 方向 | 说明 |
|---|---|---|
| `app:get-version` | 渲染 → 主 | 获取应用版本号 |
| `app:get-api-base-url` | 渲染 → 主 | 获取默认 API base URL |
| `window:minimize` | 渲染 → 主 | 最小化窗口 |
| `window:maximize` | 渲染 → 主 | 最大化/还原窗口 |
| `window:close` | 渲染 → 主 | 关闭窗口 |
| `dialog:open-file` | 渲染 → 主 | 打开系统文件选择对话框（用于导入对账单） |

---

## 6. 构建与打包流程

### 6.1 开发模式

```bash
make desktop-dev
```

执行链路：

1. `pnpm --filter web dev` 启动 Vite dev server（127.0.0.1:5173）。
2. `pnpm --filter @sa/desktop dev` 启动 electron-vite：
   - 编译主/preload 进程 TS。
   - 启动 Electron，加载 `http://127.0.0.1:5173`。
   - 主进程文件变更时自动重启 Electron；preload 变更时自动重载。

> 需要 `concurrently` 或手动双终端。Makefile 中使用 `$(MAKE) -j2 web desktop-dev` 并行启动。

### 6.2 生产构建

```bash
make desktop-build
```

执行链路：

1. `pnpm --filter web build` 生成 `apps/web/dist/`。
2. `pnpm --filter @sa/desktop build`：
   - `electron-vite build` 编译主/preload 到 `out/`。
   - `scripts/copy-web-dist.mjs` 将 `apps/web/dist` 拷贝到 `apps/desktop/out/renderer/`（或 electron-builder 的 `extraResources` 目录）。

### 6.3 打包分发

```bash
make desktop-pack        # 当前平台打包（macOS 上生成 dmg）
make desktop-pack-mac    # macOS dmg + zip
make desktop-pack-win    # Windows nsis（需在 Windows 或 CI 上执行）
make desktop-pack-linux  # Linux AppImage（需在 Linux 或 CI 上执行）
```

**electron-builder 关键配置**：

```yaml
appId: com.stockanalyze.desktop
productName: 交易复盘
directories:
  output: release
files:
  - out/**
  - package.json
extraResources:
  - from: ../web/dist
    to: renderer
mac:
  category: public.app-category.finance
  target:
    - target: dmg
      arch: [arm64, x64]
    - target: zip
      arch: [arm64, x64]
win:
  target:
    - target: nsis
      arch: [x64]
linux:
  target:
    - target: AppImage
      arch: [x64]
```

### 6.4 Makefile 新增命令

```makefile
# ── 桌面端 ──────────────────────────────────────────────────
.PHONY: desktop-dev
desktop-dev:
	@echo "→ 启动 Vite dev server + Electron 桌面端"
	@$(MAKE) -j2 web desktop-dev-only

.PHONY: desktop-dev-only
desktop-dev-only:
	@cd frontend && pnpm --filter @sa/desktop dev

.PHONY: desktop-build
desktop-build:
	@echo "→ 构建 Web 产物并编译 Electron 主/preload 进程"
	@cd frontend && pnpm --filter web build
	@cd frontend && pnpm --filter @sa/desktop build

.PHONY: desktop-pack
desktop-pack: desktop-build
	@cd frontend && pnpm --filter @sa/desktop dist

.PHONY: desktop-pack-mac
desktop-pack-mac: desktop-build
	@cd frontend && pnpm --filter @sa/desktop dist:mac

.PHONY: desktop-pack-win
desktop-pack-win: desktop-build
	@cd frontend && pnpm --filter @sa/desktop dist:win

.PHONY: desktop-pack-linux
desktop-pack-linux: desktop-build
	@cd frontend && pnpm --filter @sa/desktop dist:linux
```

---

## 7. 依赖变更

### 7.1 新增依赖（`frontend/apps/desktop/package.json`）

| 依赖 | 用途 |
|---|---|
| `electron` | 桌面框架 |
| `electron-vite` | 主/preload/渲染三端构建 |
| `electron-builder` | 打包分发 |
| `@types/node` | 主进程类型 |

### 7.2 现有依赖调整

- `frontend/pnpm-workspace.yaml` 已包含 `apps/*`，无需修改。
- `apps/web` 需要小幅修改以支持运行时 API base URL 配置（见 §5.2），不新增依赖。

---

## 8. 对现有代码的侵入性评估

| 改动点 | 文件 | 改动量 | 风险 |
|---|---|---|---|
| API base URL 外部化 | `apps/web/src/lib/api.ts` 或 `api-client` 初始化处 | 小（<50 行） | 低：保持默认行为不变，仅增加配置读取优先级 |
| 路由回退 | 仅桌面端主进程代码 | 无 | 无 |
| 文件选择对话框 | 新增 `apps/desktop` IPC + `apps/web` 导入页可选调用 | 中 | 低：Web 版保持原有 `<input type="file">`，桌面端通过 `electronAPI` 增强 |
| 窗口控制按钮 | 新增桌面端标题栏组件（可选） | 小 | 低：通过 `window.electronAPI` 判断环境，Web 版不渲染 |

> **原则**：所有桌面端特有逻辑通过 `window.electronAPI` 是否存在来分支，Web 版零感知。

---

## 9. 测试策略

| 层级 | 内容 | 工具 |
|---|---|---|
| 单元测试 | 主进程工具函数（路径处理、配置读取、窗口 bounds 持久化） | vitest |
| IPC 测试 | channel 名称与参数类型契约 | vitest（mock ipcMain） |
| 集成测试 | `make desktop-build` 成功，产物目录结构正确 | shell 脚本断言 |
| 手工验收 | 启动、登录、导入、路由跳转、窗口尺寸记忆、快捷键 | 人工 checklist |

---

## 10. 验收标准

- [ ] `make desktop-dev` 可同时启动 Vite 与 Electron，页面正常渲染。
- [ ] `make desktop-build` 成功生成 `out/main`、`out/preload` 与渲染资源。
- [ ] `make desktop-pack` 在 macOS 上生成可打开的 `.dmg`。
- [ ] 桌面端可正常登录、查看 Dashboard、导入对账单、切换路由。
- [ ] 生产模式下刷新 `/trades` 等子路由不会白屏/404。
- [ ] API base URL 默认指向 `http://127.0.0.1:8000`，可通过设置页修改。
- [ ] 窗口关闭后重新打开，尺寸与位置恢复。
- [ ] `make lint` / `make typecheck` 通过（含 desktop 包）。

---

## 11. 后续迭代方向

1. **自动更新**：接入 `electron-updater`，支持后台静默检查与增量更新。
2. **安全存储**：使用 `safeStorage` 加密 access/refresh token。
3. **离线缓存**：Service Worker 或 Electron 本地缓存，后端不可用时展示最近数据。
4. **系统托盘**：最小化到托盘，后台定时同步行情数据。
5. **多窗口**：独立窗口打开个股详情或对比分析。

---

## 12. 决策记录

| 决策 | 结论 | 备注 |
|---|---|---|
| **渲染模式（方案 A vs B）** | **待定，待人工确认** | 见 §2.1 三个边界问题；A=本地产物复用（需离线/本地能力选），B=远程站点壳（零前端改动/快速套壳选） |
| 是否引入 Electron | 引入 | 复用现有 Web 技术栈，成本最低 |
| 方案 A 下是否改动 `apps/web` 路由 | 不改 | 通过主进程 file:// 拦截回退解决（方案 B 下线上 nginx 已处理） |
| 方案 A 下是否改动 `apps/web` 业务页面 | 极少 | 仅 API base URL 配置读取需要适配（方案 B 下零改动） |
| 首版支持平台 | macOS 优先 | Windows/Linux 配置预留，CI 后续补 |
| 自动更新 | 一期不做 | 二期评估 |
