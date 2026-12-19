import { execFileSync } from "node:child_process";

import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

/**
 * 认知策略 P1：评估「取消中」提示与按钮禁用（fix2 新 UI）+ 排队中取消 + 在途 409。
 *
 * 稳定复现需要先暂停 worker（`make worker` 停掉），让新建评估停留在 queued：
 *   E2E_STRATEGY_CANCEL=1 E2E_BROWSER_CHANNEL=chrome npx playwright test tests/strategies-cancel.spec.ts
 * 未设置 E2E_STRATEGY_CANCEL 时整组 SKIP。
 *
 * 说明：worker 在 execute 中取消时后端只置 `platform.job.cancel_requested`（run 保持 running），
 * 这里在 queued 态直接写入同一旗标来复现「取消中」UI（run 仍非终态），不改业务代码。
 */
const API_BASE = process.env.E2E_API_URL ?? "http://127.0.0.1:8000";
const STRATEGY_TITLE = process.env.E2E_STRATEGY_TITLE ?? "验收低频持有策略";
const CANCEL_COPY = "取消请求已提交，任务将在安全点停止；已提交结果不会回滚。";

function psql(sql: string): string {
  return execFileSync(
    "psql",
    ["-h", "127.0.0.1", "-p", "5433", "-U", "stock_owner", "-d", "stock_analyze", "-tAc", sql],
    { env: { ...process.env, PGPASSWORD: "stock_owner_pw" }, encoding: "utf8" },
  ).trim();
}

test.describe.configure({ mode: "serial" });

test.skip(process.env.E2E_STRATEGY_CANCEL !== "1", "需要先暂停 worker（见文件头注释）");

test("取消中提示/按钮禁用 + 在途重复创建 409 + 取消落地", async ({ page, request }) => {
  const login = await request.post(`${API_BASE}/api/v1/auth/login`, {
    data: { email: "1234@dev.com", password: "1234" },
  });
  const { access_token: token } = (await login.json()) as { access_token: string };
  const listResponse = await request.get(`${API_BASE}/api/v1/strategies?limit=50`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  const list = (await listResponse.json()) as { items: Array<{ strategy_id: string; title: string }> };
  const strategy = list.items.find((item) => item.title === STRATEGY_TITLE);
  test.skip(!strategy, `缺少验收种子策略「${STRATEGY_TITLE}」（先执行 /tmp/prep_strategy.py）`);
  const strategyId = strategy!.strategy_id;

  await loginAsSeed(page);
  await page.goto(`/strategies/${strategyId}/evaluations`);
  await expect(page.getByRole("region", { name: "新建评估" })).toBeVisible({ timeout: 20_000 });

  await page.getByLabel("开始日期").fill("2025-07-04");
  await page.getByLabel("结束日期").fill("2026-06-25");
  await page.getByLabel("强制重跑（忽略同输入复用）").check();
  await page.getByRole("button", { name: "创建评估" }).click();
  await expect(page.getByText("评估已入队")).toBeVisible({ timeout: 20_000 });

  const queuedRow = page.locator("tbody tr").filter({ hasText: "2025-07-04 ~ 2026-06-25" }).first();
  await expect(queuedRow).toContainText("排队中", { timeout: 30_000 });

  // 在途重复创建 → 409
  await page.getByRole("button", { name: "创建评估" }).click();
  await expect(page.getByText("已有评估在途，请等待完成或取消")).toBeVisible({ timeout: 20_000 });

  // 写入 cancel_requested（模拟 worker 已接受取消但任务尚未终止）→ 列表取消中 + 按钮禁用
  const jobId = psql(
    `select job_id from review.strategy_eval_run where strategy_id = '${strategyId}' and period_start = '2025-07-04' order by created_at desc limit 1`,
  );
  expect(jobId).not.toBe("");
  psql(`update platform.job set cancel_requested = true where id = '${jobId}'`);

  await page.reload();
  const cancelRow = page.locator("tbody tr").filter({ hasText: "2025-07-04 ~ 2026-06-25" }).first();
  await expect(cancelRow).toContainText(`取消中：${CANCEL_COPY}`, { timeout: 20_000 });
  const cancelButton = cancelRow.getByRole("button", { name: "已提交取消请求" });
  await expect(cancelButton).toBeVisible();
  await expect(cancelButton).toBeDisabled();

  await cancelRow.getByRole("link", { name: "报告" }).click();
  await expect(page.getByText(CANCEL_COPY)).toBeVisible({ timeout: 20_000 });
  const reportCancel = page.getByRole("button", { name: "已提交取消请求" });
  await expect(reportCancel).toBeVisible();
  await expect(reportCancel).toBeDisabled();

  // 取消落地：API 取消 → 已取消，且不写结果
  const runs = await request.get(
    `${API_BASE}/api/v1/strategy-evaluations?strategy_id=${strategyId}&limit=10`,
    { headers: { Authorization: `Bearer ${token}` } },
  );
  const items = ((await runs.json()) as { items: Array<{ run_id: string; period_start: string }> }).items;
  const run = items.find((item) => item.period_start === "2025-07-04");
  expect(run).toBeTruthy();
  const cancelled = await request.post(
    `${API_BASE}/api/v1/strategy-evaluations/${run!.run_id}/cancel`,
    { headers: { Authorization: `Bearer ${token}`, "Idempotency-Key": `e2e-cancel-${Date.now()}` } },
  );
  expect([200, 202]).toContain(cancelled.status());

  const resultCount = psql(
    `select count(*) from review.strategy_eval_result where run_id = '${run!.run_id}'`,
  );
  expect(resultCount).toBe("0");
});
