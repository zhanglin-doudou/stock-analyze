import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

test.describe("资产与看板", () => {
  test("资产表构建完成后看板展示总资产", async ({ page }) => {
    test.setTimeout(240_000);
    await loginAsSeed(page);

    await page.goto("/assets");
    await expect(page.getByRole("heading", { name: "资产表", level: 1 })).toBeVisible();

    // seed-full 已有资产；若页面正在自动构建，先等按钮恢复可点击。
    const buildButton = page.getByRole("button", { name: /^(构建|更新)资产表$/ });
    await expect(page.getByTestId("assets-summary")).toBeVisible({ timeout: 60_000 });
    await expect(buildButton).toBeEnabled({ timeout: 180_000 });
    await buildButton.click();

    // 构建闭环：noop（已是最新）或完成提示均算成功，文案全部来自后端 build 摘要。
    await expect(page.getByTestId("assets-notice")).toContainText(
      /资产表已是最新|已构建 \d+ 天资产记录|增量更新完成|资产表构建完成/,
      { timeout: 180_000 },
    );

    await page.goto("/dashboard");
    await expect(page.getByRole("heading", { name: "看板" })).toBeVisible();
    await expect(page.getByTestId("asset-overview")).toBeVisible({ timeout: 60_000 });
    // 总资产必须是有数值的定点字符串，不能是缺失占位「—」。
    await expect(page.getByTestId("kpi-total-assets")).toContainText(/\d/);
  });
});
