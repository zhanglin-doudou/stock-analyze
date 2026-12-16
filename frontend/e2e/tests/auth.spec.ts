import { expect, test } from "@playwright/test";

import {
  E2E_PASSWORD,
  SEED_EMAIL,
  SEED_PASSWORD,
  expectAuthenticated,
  loginViaUi,
  registerViaUi,
  uniqueEmail,
} from "./helpers";
test.describe("认证", () => {
  test("注册：唯一邮箱走 UI 注册后直接进入登录态", async ({ page }) => {
    const email = uniqueEmail();
    await registerViaUi(page, email);

    // 登录态落地页：有账单进看板，无账单进导入引导；两者都必须在 AppShell 内。
    await expect(page).toHaveURL(/\/(import|dashboard)/);
    await expectAuthenticated(page);

    // 再回登录页确认账号可复用（密码正确才放行），不修改既有账号数据。
    await loginViaUi(page, email, E2E_PASSWORD);
  });

  test("登录：本地 seed 账号 1234@dev.com 走 UI 登录成功", async ({ page }) => {
    await loginViaUi(page, SEED_EMAIL, SEED_PASSWORD);

    // seed 账号已导入账单，引导门应落到看板；若环境未 seed 则落到导入页，同样算登录成功。
    await expect(page).toHaveURL(/\/(dashboard|import)/);
    await expectAuthenticated(page);
  });
});
