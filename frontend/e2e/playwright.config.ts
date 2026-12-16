import { defineConfig, devices } from "@playwright/test";

/**
 * 端到端用例配置。
 *
 * 默认指向本地 `make dev` 的 web（Vite dev server），可用 `E2E_BASE_URL` 覆盖；
 * 不硬编码任何生产地址。E2E 是独立包：`pnpm -r test` 不会跑它（包内脚本名为 `e2e`）。
 */
const baseURL = process.env.E2E_BASE_URL ?? "http://127.0.0.1:5173";

/**
 * 可选：`E2E_BROWSER_CHANNEL=chrome` 复用本机安装的 Chrome/Chromium，
 * 用于无法下载 Playwright 自带浏览器包的环境；默认仍用 Playwright Chromium。
 */
const channel = process.env.E2E_BROWSER_CHANNEL;

export default defineConfig({
  testDir: "./tests",
  // 本地后端共用一套库；串行执行避免注册/导入互相干扰。
  workers: 1,
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  // CI 最多重试 1 次，本地不重试。
  retries: process.env.CI ? 1 : 0,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: [["list"], ["html", { open: "never" }]],
  use: {
    baseURL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    // 录像依赖 Playwright 自带 ffmpeg；用本机 Chrome（E2E_BROWSER_CHANNEL）且未装 ffmpeg 时自动关闭，避免误报。
    video: channel ? "off" : "retain-on-failure",
    locale: "zh-CN",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"], ...(channel ? { channel } : {}) },
    },
  ],
});
