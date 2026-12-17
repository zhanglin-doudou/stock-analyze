import { expect, test } from "@playwright/test";

import { BILL_FULL_PATH, BILL_PATH, importBillViaUi } from "./helpers";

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
});
