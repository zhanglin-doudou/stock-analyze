import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

/**
 * fix6 复验：`/chat` 复用星星助手同一会话，以及悬浮组与弹窗 tooltip。
 *
 * 覆盖：
 *   - /chat 为完整对话页（输入框可用），无右下角悬浮主/次按钮，桌面与 390px 无横向溢出
 *   - /chat 与悬浮弹窗展示同一后端会话（同一条种子提问两处可见）
 *   - /settings 悬浮组可见；次级按钮「页面对话」hover/focus tooltip，点击跳 /chat 后悬浮组消失
 *   - 弹窗「问答助手」「关闭」tooltip 可见，Esc 可关闭
 *   - /chat/history 与导航入口（星星助手 / 问答历史）正常
 *
 * 前置：seed-full（含聊天回放）+ API(8000)/Web(5173)。
 */
const SEED_QUESTION = "我最近 3 个月的收益怎么样？";

test.describe.configure({ mode: "serial" });

test("/chat：完整对话、无悬浮组、桌面无横向溢出", async ({ page }) => {
  await loginAsSeed(page);
  await page.goto("/chat");
  await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByLabel("向星星助手提问")).toBeVisible();
  await expect(page.locator(".sa-assistant-fab-group")).toHaveCount(0);
  await expect(page.locator(".sa-assistant-fab")).toHaveCount(0);
  await expect(page.locator(".sa-assistant-fab-secondary")).toHaveCount(0);
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);
});

test("/chat 390px 无横向溢出", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await loginAsSeed(page);
  await page.goto("/chat");
  await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 20_000 });
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);
});

test("/chat 与悬浮弹窗是同一会话", async ({ page }) => {
  await loginAsSeed(page);
  await page.goto("/dashboard");
  await page.getByRole("button", { name: "打开星星助手" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible({ timeout: 20_000 });
  await expect(dialog.getByText(SEED_QUESTION).first()).toBeVisible({ timeout: 20_000 });
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();

  await page.goto("/chat");
  await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText(SEED_QUESTION).first()).toBeVisible({ timeout: 20_000 });
});

test("/settings 悬浮组与「页面对话」tooltip，跳转后悬浮组消失", async ({ page }) => {
  await loginAsSeed(page);
  await page.goto("/settings");
  const group = page.locator(".sa-assistant-fab-group");
  await expect(group).toBeVisible({ timeout: 20_000 });

  const pageChat = page.getByRole("link", { name: "页面对话" });
  await expect(pageChat).toHaveAttribute("href", "/chat");
  const tooltip = page.getByRole("tooltip").filter({ hasText: "页面对话" });
  await pageChat.hover();
  await expect(tooltip).toBeVisible();
  await pageChat.evaluate((node) => (node as HTMLElement).blur());
  await page.mouse.move(5, 5);
  await pageChat.focus();
  await expect(tooltip).toBeVisible();

  await pageChat.click();
  await expect(page).toHaveURL(/\/chat$/);
  await expect(page.getByTestId("chat-page")).toBeVisible({ timeout: 20_000 });
  await expect(page.locator(".sa-assistant-fab-group")).toHaveCount(0);
});

test("弹窗：「问答助手」「关闭」tooltip 可见，Esc 可关闭", async ({ page }) => {
  await loginAsSeed(page);
  await page.goto("/dashboard");
  await page.getByRole("button", { name: "打开星星助手" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible({ timeout: 20_000 });

  const help = dialog.locator(".sa-assistant-icon-help");
  await help.hover();
  await expect(page.getByRole("tooltip").filter({ hasText: "问答助手" })).toBeVisible();

  const close = dialog.getByRole("button", { name: "关闭" });
  await close.hover();
  await expect(page.getByRole("tooltip").filter({ hasText: "关闭" })).toBeVisible();

  // tooltip 打开时 Esc 先关 tooltip，再按一次关闭弹窗
  await page.keyboard.press("Escape");
  await expect(page.getByRole("tooltip").filter({ hasText: "关闭" })).toBeHidden();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
});

test("/chat/history 与导航入口正常", async ({ page }) => {
  await loginAsSeed(page);
  await page.goto("/chat/history");
  await expect(page.getByTestId("chat-history-page")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByLabel("问答轮次")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("alert")).toHaveCount(0);

  await page.goto("/dashboard");
  // 中屏导航默认只显示图标，需展开「数据」分组后再断言入口
  await page.getByRole("button", { name: "数据", exact: true }).click();
  const navChat = page.getByRole("link", { name: "星星助手" }).first();
  await expect(navChat).toHaveAttribute("href", "/chat");
  const navHistory = page.getByRole("link", { name: "问答历史" }).first();
  await expect(navHistory).toHaveAttribute("href", "/chat/history");
});
