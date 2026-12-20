import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

/**
 * 基准三线看板（真实后端 seed-full）。
 * 桌面 1280 + 移动 390：三线图例、原始值表、窗口切换、无横向溢出。
 */
test.describe("基准三线看板", () => {
  test("桌面 1280：三线图例 / 原始表 / 窗口切换 / 无横向溢出", async ({ page }) => {
    test.setTimeout(240_000);
    await page.setViewportSize({ width: 1280, height: 900 });
    await loginAsSeed(page);

    // seed-full 已派生资产；若正在自动构建，先等按钮可点再补一次构建，容忍 noop。
    await page.goto("/assets");
    await expect(page.getByTestId("assets-summary")).toBeVisible({ timeout: 60_000 });
    const buildButton = page.getByRole("button", { name: /^(构建|更新)资产表$/ });
    await expect(buildButton).toBeEnabled({ timeout: 180_000 });
    await buildButton.click();
    await expect(page.getByTestId("assets-notice")).toContainText(
      /资产表已是最新|已构建 \d+ 天资产记录|增量更新完成|资产表构建完成/,
      { timeout: 180_000 },
    );

    await page.goto("/dashboard");
    const heading = page.getByRole("heading", { name: "总资产 · 累积收益 · 基准" });
    await expect(heading).toBeVisible({ timeout: 60_000 });

    // 图例含「累积收益」与「基准」，且图表有 aria-label 三线说明。
    const legend = page.getByTestId("chart-legend");
    await expect(legend).toBeVisible();
    await expect(legend).toContainText("累积收益");
    await expect(legend).toContainText("基准");
    const chartSvg = page.locator("svg[aria-label*='三线']");
    await expect(chartSvg.first()).toBeVisible();

    // 原始值表（后端原始值，前端零口径）默认折叠在 details，展开后至少一行数据。
    const tableWrap = page.locator("details.dash-chart-data");
    await expect(tableWrap.locator("summary")).toContainText("查看数据表");
    await tableWrap.locator("summary").click();
    const table = tableWrap.locator(".dash-chart-table-wrap table");
    await expect(table).toBeVisible();
    await expect(table.locator("tbody tr").first()).toBeVisible();

    // 窗口切换 200 ↔ 500。
    const windowSelect = page.getByLabel("三线窗口");
    await windowSelect.selectOption("500");
    await expect(heading).toBeVisible();

    // 无页面级横向溢出。
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(1);
  });

  test("移动 390：三线可见且无横向溢出", async ({ page }) => {
    test.setTimeout(240_000);
    await page.setViewportSize({ width: 390, height: 844 });
    await loginAsSeed(page);
    await page.goto("/dashboard");
    const heading = page.getByRole("heading", { name: "总资产 · 累积收益 · 基准" });
    await expect(heading).toBeVisible({ timeout: 60_000 });
    await expect(page.getByTestId("chart-legend")).toBeVisible();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(1);
  });
});
