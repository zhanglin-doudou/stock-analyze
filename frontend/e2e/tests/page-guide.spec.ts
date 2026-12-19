import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

/**
 * fix7 复验：通用 PageGuide 抽取后的账单导入指南（/import 底部）。
 *
 * 覆盖：
 *   - 默认折叠；展开后渲染 Markdown 表格，上传区与文件选择仍可用
 *   - 桌面与 390px 无横向溢出，表格容器可横向滚动
 *   - 折叠回默认态不影响上传控件
 *
 * 前置：seed-full + API(8000)/Web(5173)。
 */
test.describe.configure({ mode: "serial" });

function guide(page: import("@playwright/test").Page) {
  return page.locator('section[aria-label="账单导入指南"]');
}

test("/import：账单导入指南默认折叠、展开有表格、上传可用", async ({ page }) => {
  await loginAsSeed(page);
  await page.goto("/import");

  const section = guide(page);
  await expect(section).toBeVisible({ timeout: 20_000 });
  const toggle = section.locator(".page-guide-toggle");
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(section.locator(".page-guide-action")).toHaveText("展开");
  await expect(section.locator(".page-guide-body")).toHaveCount(0);

  // 上传区与文件选择未被指南影响
  const choose = page.getByRole("button", { name: "选择账单文件" });
  await expect(choose).toBeEnabled();
  await expect(page.locator('input[type="file"]')).toBeEnabled();

  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  const body = section.locator(".page-guide-body");
  await expect(body).toBeVisible();
  await expect(body.locator("table")).not.toHaveCount(0);
  const tables = await body.locator("table").count();
  expect(tables).toBeGreaterThanOrEqual(3);
  await expect(body.locator('[target="_blank"]')).toHaveCount(0);

  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);

  const containersScrollable = await body
    .locator(".page-guide-table")
    .evaluateAll((nodes) =>
      nodes.every((node) => ["auto", "scroll"].includes(getComputedStyle(node).overflowX)),
    );
  expect(containersScrollable).toBe(true);

  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(section.locator(".page-guide-body")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "选择账单文件" })).toBeEnabled();
});

test("/import 390px：无横向溢出且表格容器可滚", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await loginAsSeed(page);
  await page.goto("/import");
  const section = guide(page);
  await expect(section).toBeVisible({ timeout: 20_000 });
  await section.locator(".page-guide-toggle").click();
  const body = section.locator(".page-guide-body");
  await expect(body).toBeVisible();

  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);

  const scrollable = await body
    .locator(".page-guide-table")
    .evaluateAll((nodes) => nodes.some((node) => node.scrollWidth > node.clientWidth));
  expect(scrollable).toBe(true);
});
