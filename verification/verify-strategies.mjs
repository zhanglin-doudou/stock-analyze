// 前端验收取证（不属于交付物）：用已启动的桌面 Chrome(CDP) 跑关键路径并截图。
import { chromium } from "/workspace/stock-analyze-mf8ybh85/frontend/node_modules/.pnpm/playwright@1.66.0/node_modules/playwright/index.mjs";
import { mkdirSync } from "node:fs";

const BASE = "http://127.0.0.1:5173";
const OUT = "/workspace/stock-analyze-mf8ybh85/verification";
mkdirSync(OUT, { recursive: true });

const errors = [];
const browser = await chromium.connectOverCDP("http://127.0.0.1:9222");
const context = browser.contexts()[0] ?? (await browser.newContext());
const page = await context.newPage();
page.on("pageerror", (err) => errors.push(`pageerror: ${err.message}`));
page.on("console", (msg) => {
  if (msg.type() === "error") errors.push(`console: ${msg.text()}`);
});

async function shot(name) {
  await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: false });
}

async function login(email) {
  await page.goto(`${BASE}/login?next=%2Fstrategies`, { waitUntil: "networkidle" });
  await page.fill('input[type="email"]', email);
  await page.fill('input[type="password"]', "1234");
  await page.click('button[type="submit"]');
  await page.waitForURL(/\/strategies/, { timeout: 15000 });
}

const checks = [];
function check(name, ok, extra = "") {
  checks.push({ name, ok, extra });
  console.log(`${ok ? "PASS" : "FAIL"} ${name}${extra ? ` — ${extra}` : ""}`);
}

// 1) 中心
await login("1234@dev.com");
await page.waitForSelector("text=当前策略", { timeout: 15000 });
check("中心：当前策略卡", await page.locator("text=低频持有策略").first().isVisible());
check("中心：最新 N/M", (await page.locator("text=1/2").first().count()) > 0);
check("中心：待确认规则提示", await page.locator("text=待确认 1").first().isVisible());
await page.click('button[aria-label="分析"]');
check("中心：导航含认知策略", await page.locator('a.shell-sub-link[href="/strategies"]').first().isVisible());
await shot("01-center");

// 2) 详情概览
await page.goto(`${BASE}/strategies/s1`, { waitUntil: "networkidle" });
check("概览：当前版本", await page.locator("text=当前版本").first().isVisible());
check("概览：规则状态", await page.locator("text=规则状态").first().isVisible());
check("概览：最近评估", await page.locator("text=最近评估").first().isVisible());
await shot("02-overview");

// 3) 编辑 + 安全预览
await page.goto(`${BASE}/strategies/s1/edit`, { waitUntil: "networkidle" });
const editor = page.locator("textarea[aria-label='策略正文 Markdown']");
check("编辑：正文加载", (await editor.inputValue()).includes("组合暴露"));
await page.click('button:has-text("预览")');
check("编辑：Markdown 预览", await page.locator("text=止损 -8%").first().isVisible());
await shot("03-editor");

// 4) 规则审核
await page.goto(`${BASE}/strategies/s1/rules`, { waitUntil: "networkidle" });
check("规则：R01 标签", await page.locator("text=R01 · 单票权重上限").first().isVisible());
check("规则：R08 参数", await page.locator("text=止损线（%）").first().isVisible());
await shot("04-rules");
await page.locator("li.strategy-rule-card", { hasText: "R08" }).locator('button:has-text("编辑阈值")').click();
check("规则：编辑弹窗", await page.locator("text=编辑规则阈值").first().isVisible());
await shot("05-rule-edit-dialog");
await page.keyboard.press("Escape");
await page.click('button:has-text("手工创建规则")');
check("规则：手工创建弹窗", await page.locator("text=手工创建规则").first().isVisible());
await page.selectOption("select[aria-label='规则类型']", "max_trades_per_month");
await page.fill("input[aria-label='阈值']", "6");
await shot("06-rule-create-dialog");
await page.keyboard.press("Escape");

// 5) 评估列表
await page.goto(`${BASE}/strategies/s1/evaluations`, { waitUntil: "networkidle" });
check("评估：列表", (await page.locator("text=2026-01-01 ~ 2026-03-31").count()) > 0);
check("评估：N/M 列", (await page.locator("text=1 / 2").count()) > 0);
await shot("07-evaluations");

// 6) 报告 + 证据
await page.goto(`${BASE}/strategies/s1/evaluations/run1`, { waitUntil: "networkidle" });
check("报告：不出总体符合度（M<3）", await page.locator("text=暂不出总体符合度").first().isVisible());
check("报告：三种判定", (await page.locator("li.strategy-result-card").count()) === 3);
await shot("08-report");
await page.locator("li.strategy-result-card", { hasText: "R01" }).locator('button:has-text("证据")').click();
check("报告：证据抽屉", await page.locator("text=持仓权重 0.2015").first().isVisible());
check("报告：证据深链", (await page.locator("a:has-text(\"打开对应页面\")").count()) > 0);
await shot("09-evidence");
await page.keyboard.press("Escape");

// 7) 画像
await page.goto(`${BASE}/strategies/profile`, { waitUntil: "networkidle" });
check("画像：维度卡", await page.locator("text=仓位水平").first().isVisible());
check("画像：中性标签", await page.locator("text=仓位适中").first().isVisible());
check("画像：样本不足维度", (await page.locator("text=样本不足").count()) > 0);
await shot("10-persona");

// 8) 对比
await page.goto(`${BASE}/strategies/compare?strategy_id=s1`, { waitUntil: "networkidle" });
await page.waitForSelector("select[aria-label='评估'] option:nth-child(2)", { state: "attached" });
await page.selectOption("select[aria-label='评估']", "run1");
await page.click('button:has-text("开始对比")');
await page.waitForSelector("text=口径差异", { timeout: 15000 });
await page.waitForTimeout(1200);
check("对比：口径差异", (await page.getByText("行业映射覆盖").count()) > 0);
check("对比：明细", (await page.getByText("单票权重上限").count()) > 0);
await shot("11-compare");

// 9) 模板
await page.goto(`${BASE}/strategies/templates`, { waitUntil: "networkidle" });
check("模板：3 张卡", (await page.locator("article.strategy-template-card").count()) === 3);
await shot("12-templates");

// 10) 错误态（404）
await page.goto(`${BASE}/strategies/missing`, { waitUntil: "networkidle" });
await page.waitForSelector("text=策略不存在", { timeout: 15000 });
check("错误态：404 文案", await page.locator("text=策略不存在").first().isVisible());
await shot("13-error-404");

// 11) 空态（另一账号）
const emptyPage = await context.newPage();
emptyPage.on("pageerror", (err) => errors.push(`pageerror(empty): ${err.message}`));
await emptyPage.goto(`${BASE}/login?next=%2Fstrategies`, { waitUntil: "networkidle" });
await emptyPage.fill('input[type="email"]', "empty@demo.com");
await emptyPage.fill('input[type="password"]', "1234");
await emptyPage.click('button[type="submit"]');
await emptyPage.waitForURL(/\/strategies/, { timeout: 15000 });
await emptyPage.waitForSelector("text=还没有策略", { timeout: 15000 });
check("空态：中心", await emptyPage.locator("text=还没有策略").first().isVisible());
await emptyPage.screenshot({ path: `${OUT}/14-empty-center.png` });
await emptyPage.goto(`${BASE}/strategies/profile`, { waitUntil: "networkidle" });
check("空态：画像", await emptyPage.locator("text=还没有可展示的画像").first().isVisible());
await emptyPage.screenshot({ path: `${OUT}/15-empty-persona.png` });

console.log("---- console/page errors ----");
console.log(errors.length === 0 ? "(none)" : errors.join("\n"));
const failed = checks.filter((item) => !item.ok);
console.log(`---- ${checks.length - failed.length}/${checks.length} passed ----`);
await emptyPage.close();
await page.close();
await browser.close();
process.exit(failed.length === 0 ? 0 : 1);
