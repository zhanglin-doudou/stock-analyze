import { expect, test } from "@playwright/test";

import { BILL_FULL_PATH, BILL_PATH, importBillViaUi, loginAsSeed } from "./helpers";

test.describe("账单导入", () => {
  test("上传华泰对账单并完成导入", async ({ page }) => {
    test.setTimeout(120_000);
    const inserted = await importBillViaUi(page, BILL_PATH);
    expect(inserted).toBeGreaterThan(0);
  });

  test("导入 seed-full 生成的 12 个月账单", async ({ page }) => {
    test.setTimeout(180_000);
    // 12 个月账单 = 60 组买卖 + 1 笔留仓买入（121 行），断言整份账单落库。
    const inserted = await importBillViaUi(page, BILL_FULL_PATH);
    expect(inserted).toBe(121);
  });

  test("导入记录列表时间使用绝对格式", async ({ page }) => {
    test.setTimeout(120_000);
    await loginAsSeed(page);
    await page.goto("/imports");

    const table = page.getByRole("table", { name: "导入批次列表" });
    await expect(table).toBeVisible({ timeout: 30_000 });
    // 列表内时间统一 YYYY-MM-DD HH:mm:ss，不出现 ISO 串或相对时间。
    await expect(table).toContainText(/\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}/);
    await expect(table).not.toContainText(/\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/);
    await expect(table).not.toContainText(/\d+\s*(分钟|小时|天|个月|年)(前|内)/);
  });
});
