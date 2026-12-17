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
