import { existsSync } from "node:fs";
import { resolve } from "node:path";

import { expect, type Page } from "@playwright/test";

/** 测试账号：本地 seed（make seed-tenants）创建；如环境不同可用环境变量覆盖。 */
export const SEED_EMAIL = process.env.E2E_USER_EMAIL ?? "1234@dev.com";
export const SEED_PASSWORD = process.env.E2E_USER_PASSWORD ?? "1234";

/** 注册用密码：≥12 位且含大小写/数字/符号，满足后端 3 类字符策略。 */
export const E2E_PASSWORD = "E2ePassw0rd!23";

/** 华泰对账单样本（仓库内 fixture，大小写与目录以实际为准）。 */
export const BILL_PATH = resolve(process.cwd(), "../../fixtures/market/bill_huatai.xlsx");

/** seed-full 生成的 12 个月 E2E 账单（121 行：60 买 + 60 卖 + 1 笔留仓）。 */
export const BILL_FULL_PATH = resolve(process.cwd(), "../../fixtures/market/bill_e2e_12m.xlsx");

if (!existsSync(BILL_PATH)) {
  throw new Error(`找不到账单样本：${BILL_PATH}`);
}

if (!existsSync(BILL_FULL_PATH)) {
  throw new Error(`找不到 12 个月账单样本：${BILL_FULL_PATH}`);
}

/** 每次运行生成唯一邮箱，避免与既有用户冲突（注册用例不依赖外部状态）。 */
export function uniqueEmail(): string {
  const rand = Math.random().toString(36).slice(2, 10);
  return `e2e+${Date.now()}-${rand}@example.com`;
}

/** 断言已进入登录态：主导航（仅登录后的 AppShell 才有）可见。 */
export async function expectAuthenticated(page: Page): Promise<void> {
  await expect(page.getByRole("navigation", { name: "主导航" })).toBeVisible({ timeout: 20_000 });
}

/** 通过 UI 注册新账号（本地 EMAIL_VERIFICATION_ENABLED=false，无需验证码）。 */
export async function registerViaUi(page: Page, email: string): Promise<void> {
  await page.goto("/register");
  await page.getByLabel("邮箱").fill(email);
  await page.getByLabel("密码", { exact: true }).fill(E2E_PASSWORD);
  await page.getByLabel("确认密码").fill(E2E_PASSWORD);
  await page.getByLabel(/我已阅读并同意服务条款/).check();
  await page.getByRole("button", { name: "注册", exact: true }).click();
  // 注册成功即写 token 并跳根路径；新账号无账单，引导门会转到 /import。
  await expect(page).toHaveURL(/\/(import|dashboard)/, { timeout: 20_000 });
  await expectAuthenticated(page);
}

/** 通过 UI 登录。 */
export async function loginViaUi(page: Page, email: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("邮箱").fill(email);
  // 登录页密码框的可访问名是「密码 显示密码」（含显隐按钮文案），用控件类型定位更稳。
  await page.locator('input[type="password"]').fill(password);
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await expect(page).not.toHaveURL(/\/login/, { timeout: 20_000 });
  await expectAuthenticated(page);
}

/** 用 seed-full 固定账号登录，供资产/指标/回合/报告/助手等数据页用例复用。 */
export async function loginAsSeed(page: Page): Promise<void> {
  await loginViaUi(page, SEED_EMAIL, SEED_PASSWORD);
}

/** 导入向导里的可选确认弹窗（未映射列 / 不会导入的行）。 */
export async function dismissWizardDialogIfAny(page: Page): Promise<void> {
  const dialog = page.getByRole("alertdialog");
  const visible = await dialog.isVisible().catch(() => false);
  if (!visible) return;
  const ack = dialog.getByRole("button", { name: /确认继续|知悉，继续导入/ });
  await ack.click();
  await expect(dialog).toBeHidden();
}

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
export async function importBillViaUi(page: Page, billPath: string): Promise<number> {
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
