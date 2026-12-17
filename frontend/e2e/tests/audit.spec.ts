import { expect, test } from "@playwright/test";

import { BILL_PATH, importBillViaUi } from "./helpers";

test.describe("本人审计", () => {
  test("登录后查看审计列表、未记录来源与按动作筛选", async ({ page }) => {
    test.setTimeout(180_000);

    // 走真实导入（新账号）：同时产生 auth.register（source=api）与
    // import.commit（写路径未记录 source → null），覆盖「未记录」渲染。
    const inserted = await importBillViaUi(page, BILL_PATH);
    expect(inserted).toBeGreaterThan(0);

    await page.goto("/audit");
    await expect(page.getByRole("heading", { name: "本人审计", level: 1 })).toBeVisible();

    const table = page.getByRole("table", { name: "本人审计事件列表" });
    await expect(table).toBeVisible({ timeout: 60_000 });
    await expect(table.getByRole("row").nth(1)).toBeVisible();
    // source=null 必须显示「未记录」，不得伪装成 api。
    await expect(table.getByText("未记录").first()).toBeVisible();
    // 无错误层（ProblemView role=alert）。
    await expect(page.getByRole("alert")).toHaveCount(0);

    // 按注册表动作精确筛选：只剩本账号这一次 import.commit。
    await page.getByLabel("动作").fill("import.commit");
    await page.getByRole("button", { name: "查询" }).click();
    await expect(page.getByText(/本页 [1-9]\d* 条/)).toBeVisible({ timeout: 30_000 });
    await expect(table.getByText("import.commit")).toBeVisible();
  });
});
