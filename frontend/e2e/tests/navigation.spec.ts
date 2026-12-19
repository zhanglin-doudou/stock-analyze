import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

/**
 * 导航与返回按钮复验（fix4，2026-12-19）：
 *   - 桌面三级页面包屑 4 段，中间层级是 router Link（真实 href + SPA 不整页刷新），
 *     根「交易复盘」与当前页不可点
 *   - 二级/三级页左上角「返回上级」可见，点击回到真实上级路由
 *   - 滚动越过顶栏后返回按钮 sticky 吸附在 topbar 底部（data-stuck=true）
 *   - 移动端 /rounds-insights 是一级入口（导航可点、无返回按钮、无横向溢出）
 *   - /chat 预留页可打开并链接到 /chat/history；问答历史正常加载
 *
 * 前置：seed-full（含回合与聊天回放）+ API/Web 运行；用例自建策略，不依赖 fix3 的 prep 数据。
 * 运行：E2E_BROWSER_CHANNEL=chrome npx playwright test tests/navigation.spec.ts
 */
const API_BASE = process.env.E2E_API_URL ?? "http://127.0.0.1:8000";

async function seedToken(request: import("@playwright/test").APIRequestContext): Promise<string> {
  const res = await request.post(`${API_BASE}/api/v1/auth/login`, {
    data: { email: "1234@dev.com", password: "1234" },
  });
  expect(res.status()).toBe(200);
  return ((await res.json()) as { access_token: string }).access_token;
}

test.describe.configure({ mode: "serial" });

test("桌面三级页：4 段面包屑、中间 Link、根/当前不可点、返回上级", async ({ page, request }) => {
  const auth = { Authorization: `Bearer ${await seedToken(request)}` };
  const created = await request.post(`${API_BASE}/api/v1/strategies`, {
    data: { title: `导航面包屑验收 ${Date.now()}`, template_code: "low_frequency_v1" },
    headers: { ...auth, "Idempotency-Key": `e2e-nav-${Date.now()}` },
  });
  expect(created.status()).toBe(201);
  const { strategy_id: strategyId } = (await created.json()) as { strategy_id: string };

  await loginAsSeed(page);
  await page.goto(`/strategies/${strategyId}/rules`);

  const crumb = page.getByRole("navigation", { name: "面包屑" });
  await expect(crumb).toBeVisible({ timeout: 20_000 });
  await expect(crumb.locator(".shell-crumb-item")).toHaveCount(4);
  await expect(crumb).toContainText("交易复盘");
  await expect(crumb).toContainText("认知策略");
  await expect(crumb).toContainText("策略详情");
  await expect(crumb.locator(".shell-crumb-current")).toHaveAttribute("aria-current", "page");
  await expect(crumb.locator(".shell-crumb-current")).toHaveText("规则确认");

  // 根与当前页不可点：不是链接（只在面包屑范围内判断）
  await expect(crumb.getByRole("link", { name: "交易复盘" })).toHaveCount(0);
  await expect(crumb.getByRole("link", { name: "规则确认" })).toHaveCount(0);

  // 中间层级必须是 router Link：真实 href + SPA 不整页刷新
  const strategiesLink = crumb.getByRole("link", { name: "认知策略" });
  const detailLink = crumb.getByRole("link", { name: "策略详情" });
  await expect(strategiesLink).toHaveAttribute("href", "/strategies");
  await expect(detailLink).toHaveAttribute("href", `/strategies/${strategyId}`);
  await page.evaluate(() => {
    (window as unknown as { __navSpa: number }).__navSpa = 1;
  });
  await strategiesLink.click();
  await expect(page).toHaveURL(/\/strategies$/);
  expect(
    await page.evaluate(() => (window as unknown as { __navSpa?: number }).__navSpa ?? 0),
  ).toBe(1);

  // 返回按钮：返回到真实上级「策略详情」
  await page.goto(`/strategies/${strategyId}/rules`);
  const back = page.locator(".back-to-parent");
  await expect(back).toBeVisible({ timeout: 20_000 });
  await expect(back).toContainText("返回策略详情");
  await expect(back.locator("a")).toHaveAttribute("href", `/strategies/${strategyId}`);
  await back.locator("a").click();
  await expect(page).toHaveURL(new RegExp(`/strategies/${strategyId}$`));
});

test("滚动后返回按钮 sticky 吸附在 topbar 底部", async ({ page, request }) => {
  // 压低视口让内容必然可滚动，从而在真实滚动位置验证 sticky 吸附。
  await page.setViewportSize({ width: 1280, height: 480 });
  const auth = { Authorization: `Bearer ${await seedToken(request)}` };
  const rounds = await request.get(`${API_BASE}/api/v1/rounds?limit=1`, { headers: auth });
  expect(rounds.status()).toBe(200);
  const roundId = ((await rounds.json()) as { items: { round_id: string }[] }).items[0]!.round_id;

  await loginAsSeed(page);
  await page.goto(`/rounds/${roundId}`);
  const back = page.locator(".back-to-parent");
  await expect(back).toBeVisible({ timeout: 20_000 });
  await expect(back).toContainText("返回回合");
  // 等详情内容（FIFO 配对与流水）加载完成后再判断可滚动高度。
  await expect(page.getByRole("heading", { name: "FIFO 配对明细" })).toBeVisible({
    timeout: 20_000,
  });
  await expect(page.getByRole("heading", { name: "买卖流水与事后表现" })).toBeVisible({
    timeout: 20_000,
  });

  const scrollable = await page.evaluate(() => {
    const scroller = document.scrollingElement ?? document.documentElement;
    return scroller.scrollHeight > window.innerHeight + 200;
  });
  expect(scrollable).toBe(true);

  await page.evaluate(() => window.scrollTo(0, 600));
  await expect(back).toHaveAttribute("data-stuck", "true");
  const topbarHeight = await page
    .locator(".shell-topbar")
    .evaluate((element) => element.getBoundingClientRect().height);
  const box = await back.boundingBox();
  expect(box).not.toBeNull();
  expect(Math.abs(box!.y - topbarHeight)).toBeLessThanOrEqual(2);
});

test("移动端：/rounds-insights 一级入口可点、无返回按钮、无横向溢出", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await loginAsSeed(page);
  await page.goto("/rounds-insights");
  await expect(page.getByRole("heading", { name: "回合洞察" }).first()).toBeVisible({
    timeout: 20_000,
  });
  await expect(page.locator(".back-to-parent")).toHaveCount(0);

  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);

  // 导航入口：窄屏先展开分组 flyout，再点「回合洞察」
  await page.goto("/dashboard");
  await page.getByRole("button", { name: "核心", exact: true }).click();
  const navLink = page.getByRole("link", { name: "回合洞察" });
  await expect(navLink).toHaveAttribute("href", "/rounds-insights");
  await navLink.click();
  await expect(page).toHaveURL(/\/rounds-insights$/);
  await expect(page.locator(".back-to-parent")).toHaveCount(0);
});

test("/chat 预留页与 /chat/history 正常", async ({ page }) => {
  await loginAsSeed(page);
  await page.goto("/chat");
  const reserved = page.getByTestId("chat-reserved");
  await expect(reserved).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("heading", { name: "星星助手" })).toBeVisible();
  await expect(reserved.getByRole("link", { name: "查看问答历史" })).toHaveAttribute(
    "href",
    "/chat/history",
  );
  await reserved.getByRole("link", { name: "查看问答历史" }).click();
  await expect(page).toHaveURL(/\/chat\/history$/);
  await expect(page.getByTestId("chat-history-page")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByLabel("问答轮次")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("alert")).toHaveCount(0);
  // 二级页：返回按钮回到 /chat
  const back = page.locator(".back-to-parent");
  await expect(back).toContainText("返回星星助手");
  await expect(back.locator("a")).toHaveAttribute("href", "/chat");
});
