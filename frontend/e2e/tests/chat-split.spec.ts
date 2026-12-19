import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

/**
 * fix8 复验：/chat 拆分布局——页面级 header + 独立消息 viewport + 固定 composer。
 *
 * 覆盖：
 *   - /chat 无 `.sa-assistant-header`，有页面级 `.sa-chat-head`
 *   - 整页无纵向/横向滚动；长消息时仅 `.sa-assistant-viewport` 滚动，header/composer 位置不变
 *   - 1280 与 390px 两种视口；弹窗仍保留 `.sa-assistant-header`、星星图标与「关闭」tooltip
 *   - /chat 无悬浮主/次按钮，其他页 `CardStackPlus`「页面对话」正常
 *
 * 前置：seed-full（含聊天回放）+ API(8000)/Web(5173)；需要在 /chat 发一条长消息撑高会话。
 */
const LONG_TEXT =
  "请按持有期和盈亏帮我复盘一遍这段长消息布局验收：".padEnd(40, "布局") +
  "，并保持这一条消息足够长，用来验证只有消息区域滚动而页面头部和输入框保持不动。".repeat(6);

async function sendLongMessage(page: import("@playwright/test").Page) {
  const input = page.getByLabel("向星星助手提问");
  await expect(input).toBeVisible({ timeout: 20_000 });
  await input.fill(LONG_TEXT);
  await page.getByRole("button", { name: "发送" }).click();
  await expect(page.getByText(LONG_TEXT.slice(0, 24)).first()).toBeVisible({ timeout: 20_000 });
}

test.describe.configure({ mode: "serial" });

test("/chat 1280：无弹窗 header，整页不滚动，只有 viewport 滚动", async ({ page }) => {
  await loginAsSeed(page);
  await page.goto("/chat");
  await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 20_000 });
  await expect(page.locator(".sa-chat-head")).toBeVisible();
  await expect(page.locator(".sa-assistant-header")).toHaveCount(0);

  const viewport = page.locator(".sa-assistant-viewport");
  await expect(viewport).toBeVisible();
  await sendLongMessage(page);
  await expect
    .poll(async () => viewport.evaluate((node) => node.scrollHeight > node.clientHeight + 50))
    .toBe(true);

  // 流式回复/字体加载会让布局短暂变化，轮询到「整页不可滚动」稳定态再断言
  await expect
    .poll(
      async () =>
        page.evaluate(
          () => document.scrollingElement!.scrollHeight - window.innerHeight,
        ),
      { timeout: 10_000 },
    )
    .toBeLessThanOrEqual(1);
  expect(
    await page.evaluate(
      () => document.scrollingElement!.scrollWidth - window.innerWidth,
    ),
  ).toBeLessThanOrEqual(1);

  const head = page.locator(".sa-chat-head");
  const composer = page.locator(".sa-assistant-composer");
  const before = {
    head: (await head.boundingBox())!,
    composer: (await composer.boundingBox())!,
  };

  await viewport.evaluate((node) => {
    node.scrollTop = Math.min(400, node.scrollHeight - node.clientHeight);
  });
  await expect.poll(async () => viewport.evaluate((node) => node.scrollTop)).toBeGreaterThan(0);
  expect(await page.evaluate(() => window.scrollY)).toBe(0);

  const after = {
    head: (await head.boundingBox())!,
    composer: (await composer.boundingBox())!,
  };
  expect(Math.abs(after.head.y - before.head.y)).toBeLessThanOrEqual(1);
  expect(Math.abs(after.composer.y - before.composer.y)).toBeLessThanOrEqual(1);
  expect(after.composer.y + after.composer.height).toBeLessThanOrEqual(await page.evaluate(() => window.innerHeight) as number);
});

test("/chat 390：整页不滚动，header 与 composer 保持在视口内", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await loginAsSeed(page);
  await page.goto("/chat");
  await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 20_000 });

  const viewport = page.locator(".sa-assistant-viewport");
  await expect(viewport).toBeVisible();
  await expect(viewport).toHaveCSS("overflow-y", "auto");
  await expect
    .poll(async () => viewport.evaluate((node) => node.scrollHeight > node.clientHeight))
    .toBe(true);

  const metrics = await page.evaluate(() => ({
    vertical: document.scrollingElement!.scrollHeight - window.innerHeight,
    horizontal: document.scrollingElement!.scrollWidth - window.innerWidth,
  }));
  expect(metrics.vertical).toBeLessThanOrEqual(1);
  expect(metrics.horizontal).toBeLessThanOrEqual(1);

  const head = (await page.locator(".sa-chat-head").boundingBox())!;
  const composer = (await page.locator(".sa-assistant-composer").boundingBox())!;
  expect(head.y).toBeGreaterThanOrEqual(0);
  expect(composer.y + composer.height).toBeLessThanOrEqual(844);

  await viewport.evaluate((node) => {
    node.scrollTop = node.scrollHeight;
  });
  await expect.poll(async () => viewport.evaluate((node) => node.scrollTop)).toBeGreaterThan(0);
  const headAfter = (await page.locator(".sa-chat-head").boundingBox())!;
  const composerAfter = (await page.locator(".sa-assistant-composer").boundingBox())!;
  expect(Math.abs(headAfter.y - head.y)).toBeLessThanOrEqual(1);
  expect(Math.abs(composerAfter.y - composer.y)).toBeLessThanOrEqual(1);
});

test("弹窗保留 header/星星/关闭 tooltip；/chat 无悬浮按钮，其他页「页面对话」正常", async ({ page }) => {
  await loginAsSeed(page);
  await page.goto("/dashboard");
  await page.getByRole("button", { name: "打开星星助手" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible({ timeout: 20_000 });
  await expect(dialog.locator(".sa-assistant-header")).toBeVisible();
  await expect(dialog.locator(".sa-assistant-icon-help svg")).toBeVisible();

  const close = dialog.getByRole("button", { name: "关闭" });
  await close.hover();
  await expect(page.getByRole("tooltip").filter({ hasText: "关闭" })).toBeVisible();
  // tooltip 打开时 Esc 先关 tooltip，再按一次关闭弹窗
  await page.keyboard.press("Escape");
  await expect(page.getByRole("tooltip").filter({ hasText: "关闭" })).toBeHidden();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();

  const pageChat = page.getByRole("link", { name: "页面对话" });
  await expect(pageChat).toHaveAttribute("href", "/chat");
  await pageChat.hover();
  await expect(page.getByRole("tooltip").filter({ hasText: "页面对话" })).toBeVisible();
  await page.mouse.move(5, 5);
  await page.keyboard.press("Escape");

  await page.goto("/chat");
  await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 20_000 });
  await expect(page.locator(".sa-assistant-fab-group")).toHaveCount(0);
  await expect(page.locator(".sa-assistant-fab")).toHaveCount(0);
});
