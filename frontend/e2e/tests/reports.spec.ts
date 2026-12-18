import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

test.describe("报告", () => {
  test("从期间日历打开 seed-full 的历史月报", async ({ page }) => {
    test.setTimeout(180_000);
    await loginAsSeed(page);

    await page.goto("/reports");
    await expect(page.getByRole("heading", { name: "报告", level: 1 })).toBeVisible();

    // 期间日历：先平铺年份 → 选 2026 → 选 6 月（seed-full 的 2026-06 月报）。
    await page.getByRole("button", { name: /^切换报告期间/ }).click();
    await page.getByRole("button", { name: /^选择年份，当前 \d{4}年$/ }).click();
    await page.getByRole("gridcell", { name: "2026年" }).click();
    await page.getByRole("gridcell", { name: "2026年6月" }).click();
    await page.keyboard.press("Escape");

    // 选中期间后自动打开最新成功报告：详情 + Markdown 正文 + 过程时间线入口。
    await expect(page.getByRole("heading", { name: "2026-06 月报" })).toBeVisible({
      timeout: 60_000,
    });
    await expect(page.getByRole("heading", { name: "一句话结论" })).toBeVisible();
    await expect(page.getByText(/期末总资产/)).toBeVisible();
    await expect(page.getByText("生成过程（工具与模型调用）")).toBeVisible();
  });
});
