import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

/**
 * fix5 复验：/strategies 底部「认知策略使用指南」与卡片问号 tooltip。
 *
 * 覆盖：
 *   - 指南默认折叠、展开/收起、17 个 h2 / 12 个表格 / 16 个链接、无 target="_blank"
 *   - 桌面与 390px 无横向溢出；表格容器可横向滚动
 *   - 问号 hover / focus / 键盘 Enter / 移动端 tap 四种方式显示 tooltip
 *   - 策略中心「最新评估：规则符合 1/2」与 N/M 口径解释
 *
 * 前置：seed-full + 验收数据（策略「指南验收策略」N=1/M=2，见 prep_guide.py）；
 * API(8000)/Web(5173) 运行。
 */
const API_BASE = process.env.E2E_API_URL ?? "http://127.0.0.1:8000";

async function seedToken(request: import("@playwright/test").APIRequestContext): Promise<string> {
  const res = await request.post(`${API_BASE}/api/v1/auth/login`, {
    data: { email: "1234@dev.com", password: "1234" },
  });
  expect(res.status()).toBe(200);
  return ((await res.json()) as { access_token: string }).access_token;
}

async function currentStrategyId(
  request: import("@playwright/test").APIRequestContext,
): Promise<string> {
  const auth = { Authorization: `Bearer ${await seedToken(request)}` };
  const res = await request.get(`${API_BASE}/api/v1/strategies?limit=1`, { headers: auth });
  expect(res.status()).toBe(200);
  const { items } = (await res.json()) as { items: { strategy_id: string }[] };
  expect(items.length).toBeGreaterThan(0);
  return items[0]!.strategy_id;
}

test.describe.configure({ mode: "serial" });

test("指南：默认折叠、展开/收起与文档结构", async ({ page, request }) => {
  const strategyId = await currentStrategyId(request);
  await loginAsSeed(page);
  await page.goto(`/strategies/${strategyId}`);

  const guide = page.locator(".strategy-guide");
  await expect(guide).toBeVisible({ timeout: 20_000 });
  const toggle = guide.locator(".page-guide-toggle");
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(guide.locator(".page-guide-action")).toHaveText("展开");
  await expect(page.locator(".page-guide-body")).toHaveCount(0);

  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(guide.locator(".page-guide-action")).toHaveText("收起");
  const body = page.locator(".page-guide-body");
  await expect(body).toBeVisible();

  await expect(body.locator("h2")).toHaveCount(17);
  await expect(body.locator('h2[id="8-nm-与覆盖率"]')).toHaveCount(1);

  // 目录锚点：16 条目录链接都能命中实际标题 id，点击后 URL 带 hash
  const badAnchors = await body.locator('a[href^="#"]').evaluateAll((nodes) =>
    nodes
      .map((node) => (node.getAttribute("href") ?? "").slice(1))
      .map((raw) => decodeURIComponent(raw))
      .filter((id) => id.length === 0 || document.getElementById(id) === null),
  );
  expect(badAnchors).toEqual([]);
  const firstAnchor = body.locator('a[href^="#"]').first();
  const firstHash = await firstAnchor.getAttribute("href");
  await firstAnchor.click();
  await expect(page).toHaveURL(new RegExp(`${firstHash}$`));
  await expect(body.locator(".page-guide-table")).toHaveCount(12);
  await expect(body.locator("a[href]")).toHaveCount(16);
  await expect(body.locator('[target="_blank"]')).toHaveCount(0);

  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);

  // 表格容器具备横向滚动能力（宽表不撑破页面；390px 下会实际溢出，见下一条）
  const containersScrollable = await body.locator(".page-guide-table").evaluateAll((nodes) =>
    nodes.every((node) => ["auto", "scroll"].includes(getComputedStyle(node).overflowX)),
  );
  expect(containersScrollable).toBe(true);

  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(page.locator(".page-guide-body")).toHaveCount(0);
});

test("指南：390px 无横向溢出且表格容器可滚", async ({ page, request }) => {
  const strategyId = await currentStrategyId(request);
  await page.setViewportSize({ width: 390, height: 844 });
  await loginAsSeed(page);
  await page.goto(`/strategies/${strategyId}`);
  const toggle = page.locator(".page-guide-toggle");
  await expect(toggle).toBeVisible({ timeout: 20_000 });
  await toggle.click();
  const body = page.locator(".page-guide-body");
  await expect(body).toBeVisible();

  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);

  const scrollable = await body.locator(".page-guide-table").evaluateAll((nodes) =>
    nodes.some((node) => node.scrollWidth > node.clientWidth),
  );
  expect(scrollable).toBe(true);
});

test("卡片问号：hover / focus / 键盘 Enter / 移动端 tap 显示 tooltip", async ({ page }) => {
  await loginAsSeed(page);
  await page.goto("/strategies");

  const help = page.getByRole("button", { name: "当前策略说明" });
  await expect(help).toBeVisible({ timeout: 20_000 });
  const tooltipText = "当前查看的策略；优先显示已激活策略，没有则显示列表第一条。";

  // hover
  await help.hover();
  await expect(page.getByRole("tooltip").filter({ hasText: tooltipText })).toBeVisible();

  // 移开鼠标后收尾（关闭动画不参与断言），再用键盘验证 focus 路径
  await page.mouse.move(5, 5);
  await page.keyboard.press("Escape");

  // 键盘 focus
  await help.focus();
  await expect(page.getByRole("tooltip").filter({ hasText: tooltipText })).toBeVisible();

  // 键盘 Enter：保持可见，不因点击 toggle 而关闭
  await page.keyboard.press("Enter");
  await expect(page.getByRole("tooltip").filter({ hasText: tooltipText })).toBeVisible();

  await page.keyboard.press("Escape");
  await expect(page.getByRole("tooltip").filter({ hasText: tooltipText })).toBeHidden();
});

test.describe("移动端 tap", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("卡片问号：tap 显示 tooltip", async ({ page }) => {
    await loginAsSeed(page);
    await page.goto("/strategies");
    const help = page.getByRole("button", { name: "当前策略说明" });
    await expect(help).toBeVisible({ timeout: 20_000 });
    await help.tap();
    await expect(
      page
        .getByRole("tooltip")
        .filter({ hasText: "当前查看的策略；优先显示已激活策略，没有则显示列表第一条。" }),
    ).toBeVisible();
  });
});

test("策略中心：最新评估 1/2 与 N/M 口径说明", async ({ page }) => {
  await loginAsSeed(page);
  await page.goto("/strategies");
  const kpi = page.locator(".strategy-kpi", { hasText: "最新评估：规则符合" });
  await expect(kpi).toBeVisible({ timeout: 20_000 });
  await expect(kpi.locator("strong")).toHaveText("1/2");
  await expect(kpi).toContainText("N/M（符合规则数 / 可判定规则数）");
});
