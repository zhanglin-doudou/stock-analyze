import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

test.describe("星星助手", () => {
  test("打开助手读取历史回放并查看能力介绍", async ({ page }) => {
    test.setTimeout(120_000);
    await loginAsSeed(page);

    await page.getByRole("button", { name: "打开星星助手" }).click();
    const dialog = page.getByRole("dialog", { name: "星星助手" });
    await expect(dialog).toBeVisible();

    // seed-full 写入的问答回放（含 tool/LLM trace）：历史消息与输入框可用。
    await expect(dialog.getByText("我最近 3 个月的收益怎么样？")).toBeVisible({
      timeout: 60_000,
    });
    await expect(dialog.getByText(/最近 3 个月时间加权收益 \+6\.2%/)).toBeVisible();
    await expect(dialog.getByLabel("向星星助手提问")).toBeEnabled();

    // 能力介绍（API-120）弹窗与示例问法，来自后端 /chat/capabilities。
    await dialog.getByRole("button", { name: "能力介绍" }).click();
    const caps = page.getByRole("dialog", { name: "能力介绍" });
    await expect(caps).toBeVisible({ timeout: 30_000 });
    await expect(caps.getByText(/我不能给买卖建议/)).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(caps).toBeHidden();

    // 问答历史轮次列表的时间用绝对 YYYY-MM-DD HH:mm:ss。
    await page.goto("/chat/history");
    const turnMeta = page.locator(".chat-turn-meta").first();
    await expect(turnMeta).toBeVisible({ timeout: 30_000 });
    await expect(turnMeta.locator("span").last()).toHaveText(
      /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/,
    );
  });
});
