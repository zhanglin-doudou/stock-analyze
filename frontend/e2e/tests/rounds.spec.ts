import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

test.describe("回合", () => {
  test("回合列表展示 seed-full 的 FIFO 配对结果", async ({ page }) => {
    test.setTimeout(120_000);
    await loginAsSeed(page);

    await page.goto("/rounds");
    await expect(page.getByRole("heading", { name: "回合", level: 1 })).toBeVisible();
    // seed-full：每账号 60 个已平仓回合 + 1 个持仓中，列表默认第一页应有数据。
    await expect(page.getByText(/本页 [1-9]\d* 条/)).toBeVisible({ timeout: 60_000 });
    const table = page.getByRole("table", { name: "回合列表" });
    await expect(table).toBeVisible();
    await expect(table.getByRole("row").nth(1)).toBeVisible();
  });
});
