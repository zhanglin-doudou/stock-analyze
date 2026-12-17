import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

test.describe("指标", () => {
  test("按月查看 seed-full 指标结果", async ({ page }) => {
    test.setTimeout(120_000);
    await loginAsSeed(page);

    // 12 个月账单覆盖 2025-07~2026-06；固定期间避免依赖运行当天年份。
    await page.goto("/metrics?period=2026-06");
    await expect(page.getByRole("heading", { name: "指标", level: 1 })).toBeVisible();
    await expect(page.getByTestId("metrics-summary")).toContainText("2026-06", {
      timeout: 60_000,
    });
    await expect(page.getByText(/共 [1-9]\d* 个指标/)).toBeVisible();
    await expect(page.getByRole("table", { name: "指标列表" })).toBeVisible();
  });
});
