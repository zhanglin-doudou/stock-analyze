import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

/**
 * 认知策略 P1：评估「排队中 → 取消」与「在途 409」验收。
 *
 * 为稳定复现，需要在运行前暂停 worker（`make worker` 停掉），让新建评估停留在 queued：
 *   E2E_STRATEGY_CANCEL=1 E2E_BROWSER_CHANNEL=chrome npx playwright test tests/strategies-cancel.spec.ts
 * 未设置 E2E_STRATEGY_CANCEL 时整组 SKIP，避免在正常全局 E2E 中干扰 worker。
 */
const API_BASE = process.env.E2E_API_URL ?? "http://127.0.0.1:8000";
const STRATEGY_TITLE = process.env.E2E_STRATEGY_TITLE ?? "验收低频持有策略";

test.describe.configure({ mode: "serial" });

test.skip(process.env.E2E_STRATEGY_CANCEL !== "1", "需要先暂停 worker（见文件头注释）");

test("排队中可取消，且在途重复创建返回 409", async ({ page, request }) => {
  const login = await request.post(`${API_BASE}/api/v1/auth/login`, {
    data: { email: "1234@dev.com", password: "1234" },
  });
  expect(login.status()).toBe(200);
  const { access_token: token } = (await login.json()) as { access_token: string };
  const listResponse = await request.get(`${API_BASE}/api/v1/strategies?limit=50`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  const list = (await listResponse.json()) as { items: Array<{ strategy_id: string; title: string }> };
  const strategy = list.items.find((item) => item.title === STRATEGY_TITLE);
  expect(strategy, `种子策略「${STRATEGY_TITLE}」必须存在`).toBeTruthy();
  const strategyId = strategy!.strategy_id;

  await loginAsSeed(page);
  await page.goto(`/strategies/${strategyId}/evaluations`);
  await expect(page.getByRole("region", { name: "新建评估" })).toBeVisible({ timeout: 20_000 });

  // 选一段尚未评估过的期间，强制新建，确保进入 queued（worker 已暂停）
  await page.getByLabel("开始日期").fill("2025-07-04");
  await page.getByLabel("结束日期").fill("2026-06-25");
  await page.getByLabel("强制重跑（忽略同输入复用）").check();
  await page.getByRole("button", { name: "创建评估" }).click();
  await expect(page.getByText("评估已入队")).toBeVisible({ timeout: 20_000 });

  const queuedRow = page
    .locator("tbody tr")
    .filter({ hasText: "2025-07-04 ~ 2026-06-25" })
    .first();
  await expect(queuedRow).toContainText("排队中", { timeout: 30_000 });

  // 在途重复创建 → 409 STRATEGY_EVAL_IN_PROGRESS
  await page.getByRole("button", { name: "创建评估" }).click();
  await expect(page.getByText("已有评估在途，请等待完成或取消")).toBeVisible({ timeout: 20_000 });

  // 取消：202 → 行状态「已取消」，报告页显示「已取消」提示
  await queuedRow.getByRole("button", { name: "取消" }).click();
  await expect(page.getByText("已请求取消评估")).toBeVisible({ timeout: 20_000 });
  await expect(queuedRow).toContainText("已取消", { timeout: 30_000 });
  await queuedRow.getByRole("link", { name: "报告" }).click();
  await expect(page.getByText("已取消：未提交的结果不会写入，可重新创建评估。")).toBeVisible({
    timeout: 20_000,
  });
});
