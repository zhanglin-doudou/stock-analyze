import { expect, test, type Page } from "@playwright/test";

import {
  BILL_FULL_PATH,
  BILL_PATH,
  dismissWizardDialogIfAny,
  registerViaUi,
  uniqueEmail,
} from "./helpers";

/**
 * 步骤推进：点击后可能先弹确认弹窗（未映射列 / 不会导入的行），
 * 也可能直接进入下一步；用「弹窗或下一步」二选一等待，避免固定 sleep。
 */
async function advance(page: Page, nextText: RegExp): Promise<void> {
  const dialog = page.getByRole("alertdialog");
  const next = page.getByText(nextText);
  // 下一步卡片与确认弹窗可能同时出现（如「有 N 行不会导入」叠在确认页上），先关弹窗再等下一步。
  await expect(dialog.or(next).first()).toBeVisible({ timeout: 30_000 });
  if (await dialog.isVisible().catch(() => false)) {
    await dismissWizardDialogIfAny(page);
  }
  await expect(next).toBeVisible({ timeout: 30_000 });
}

/** 新账号登录后，经导入向导上传指定账单，返回批次统计里的插入行数。 */
async function importBillViaUi(page: Page, billPath: string): Promise<number> {
  // 每次用全新账号，避免与既有账单/映射冲突。
  await registerViaUi(page, uniqueEmail());
  await page.goto("/import");

  // 1 · 上传：选中华泰模板后上传样本文件。
  await page.getByRole("combobox", { name: "券商" }).click();
  await page.getByRole("option", { name: "华泰证券" }).click();
  await page.locator('input[type="file"]').setInputFiles(billPath);

  // 2 · 列对应 / 3 · 账单类型：华泰预设可自动映射时直接进入类型确认，需兼容两条路径。
  const mappingStep = page.getByText("2 · 列对应");
  const typesStep = page.getByText("3 · 账单类型");
  await expect(mappingStep.or(typesStep)).toBeVisible({ timeout: 60_000 });
  if (await mappingStep.isVisible()) {
    await page.getByRole("button", { name: "继续", exact: true }).click();
    await advance(page, /3 · 账单类型/);
  }

  // 3 · 账单类型：华泰预设应已解析出类型；预置无法识别的类型按业务归类到「其他」。
  for (let guard = 0; guard < 10; guard += 1) {
    const unselected = page
      .getByRole("combobox", { name: /^分类 / })
      .filter({ hasText: "（未选择）" });
    if ((await unselected.count()) === 0) break;
    await unselected.first().click();
    await page.getByRole("option", { name: "其他", exact: true }).click();
  }
  const confirmTypes = page.getByRole("button", { name: "确认这些类型并继续" });
  await expect(confirmTypes).toBeEnabled();
  await confirmTypes.click();
  await advance(page, /4 · 确认导入/);

  // 4 · 确认导入：提交后进入结果页（后台 job 异步执行）。
  await page.getByRole("button", { name: "确认导入", exact: true }).click();
  await advance(page, /5 · 导入结果/);

  // 5 · 导入结果：等待 job 完成后的批次统计，插入行数必须大于 0。
  const batchLine = page.getByText(/批次号.*插入 \d+ 行/);
  await expect(batchLine).toBeVisible({ timeout: 120_000 });
  const parseInserted = async (): Promise<number> => {
    const text = (await batchLine.textContent()) ?? "";
    return Number(/插入 (\d+)/.exec(text)?.[1] ?? 0);
  };
  await expect
    .poll(parseInserted, { message: "导入批次应有插入行", timeout: 120_000 })
    .toBeGreaterThan(0);
  const inserted = await parseInserted();

  // 数据落库后可进入流水页（列表来自导入结果）。
  await page.goto("/trades");
  await expect(page.getByRole("heading", { name: "交易流水" })).toBeVisible({ timeout: 30_000 });
  return inserted;
}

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
