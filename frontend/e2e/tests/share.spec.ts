import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

test.describe("报告分享", () => {
  test("创建分享、匿名查看、撤销失效与再生成", async ({ page, browser }) => {
    test.setTimeout(240_000);
    await loginAsSeed(page);

    // 打开 seed-full 的 2026-06 成功月报（与 reports.spec 同一路径）。
    await page.goto("/reports");
    await expect(page.getByRole("heading", { name: "报告", level: 1 })).toBeVisible();
    await page.getByRole("button", { name: /^切换报告期间/ }).click();
    await page.getByRole("button", { name: /^选择年份，当前 \d{4}年$/ }).click();
    await page.getByRole("gridcell", { name: "2026年" }).click();
    await page.getByRole("gridcell", { name: "2026年6月" }).click();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("heading", { name: "2026-06 月报" })).toBeVisible({
      timeout: 60_000,
    });

    const card = page.getByRole("region", { name: "报告分享" });
    await expect(card).toBeVisible();
    await card.getByRole("button", { name: /^分享/ }).click();
    const popover = page.getByRole("dialog", { name: "分享链接" });
    await expect(popover).toBeVisible();

    const urlInput = popover.getByLabel("分享链接地址");
    const revokeButton = popover.getByRole("button", { name: "撤销分享" });

    // 复用环境可能已有活跃链接：先撤销，保证走完整的创建→撤销→再生成链路。
    if (await revokeButton.isVisible().catch(() => false)) {
      await revokeButton.click();
      await page
        .getByRole("alertdialog", { name: "撤销这个分享链接？" })
        .getByRole("button", { name: "确认撤销" })
        .click();
      await expect(popover.getByText("上一版链接已失效，可重新生成。")).toBeVisible();
    }

    await popover.getByRole("button", { name: "生成分享链接" }).click();
    await expect(urlInput).toBeVisible({ timeout: 30_000 });
    const shareUrl = await urlInput.inputValue();
    expect(shareUrl).toMatch(/\/s\/shr_[A-Za-z0-9]+$/);
    await expect(popover.getByRole("alert")).toHaveCount(0);

    // 全新上下文（无登录 cookie）打开分享页：不跳登录，标题与正文可见。
    const anonCtx = await browser.newContext();
    const anon = await anonCtx.newPage();
    await anon.goto(shareUrl);
    await expect(anon).toHaveURL(/\/s\/shr_[A-Za-z0-9]+$/);
    await expect(anon.getByRole("heading", { name: "2026-06 月报" })).toBeVisible();
    await expect(anon.getByText("一句话结论")).toBeVisible();

    // 撤销（AlertDialog）后旧链接失效，并可重新生成新链接。
    await popover.getByRole("button", { name: "撤销分享" }).click();
    const confirm = page.getByRole("alertdialog", { name: "撤销这个分享链接？" });
    await expect(confirm).toBeVisible();
    await confirm.getByRole("button", { name: "确认撤销" }).click();
    await expect(popover.getByText("上一版链接已失效，可重新生成。")).toBeVisible();
    await expect(popover.getByRole("alert")).toHaveCount(0);

    await anon.reload();
    await expect(anon.getByRole("heading", { name: "这个分享链接已失效" })).toBeVisible({
      timeout: 30_000,
    });

    await popover.getByRole("button", { name: "生成分享链接" }).click();
    await expect(urlInput).toBeVisible();
    await expect.poll(async () => urlInput.inputValue()).not.toBe(shareUrl);
    await anonCtx.close();
  });
});
