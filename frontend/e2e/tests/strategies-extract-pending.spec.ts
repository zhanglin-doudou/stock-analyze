import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

/**
 * fix3 复验：抽取任务在途时按钮必须禁用并显示「抽取中…」。
 *
 * 前置：**worker 已暂停**（无 stock_worker 进程）且 API / stub LLM 正常运行，
 * 抽取任务会停留在 queued，详情 `extraction_status=pending`。
 * 运行：
 *   E2E_WORKER_PAUSED=1 E2E_BROWSER_CHANNEL=chrome npx playwright test tests/strategies-extract-pending.spec.ts
 * 未设置 E2E_WORKER_PAUSED 时整条 SKIP（`make e2e` 不会误跑）。
 */
const API_BASE = process.env.E2E_API_URL ?? "http://127.0.0.1:8000";

test.skip(process.env.E2E_WORKER_PAUSED !== "1", "需要暂停 worker（见文件头前置条件）");

test("抽取在途：按钮显示「抽取中…」且禁用，详情 extraction_status=pending", async ({
  page,
  request,
}) => {
  const login = await request.post(`${API_BASE}/api/v1/auth/login`, {
    data: { email: "1234@dev.com", password: "1234" },
  });
  expect(login.status()).toBe(200);
  const { access_token: token } = (await login.json()) as { access_token: string };
  const auth = { Authorization: `Bearer ${token}` };

  const created = await request.post(`${API_BASE}/api/v1/strategies`, {
    data: { title: `抽取在途验收 ${Date.now()}`, template_code: "low_frequency_v1" },
    headers: { ...auth, "Idempotency-Key": `e2e-pending-${Date.now()}` },
  });
  expect(created.status()).toBe(201);
  const { strategy_id: strategyId } = (await created.json()) as { strategy_id: string };

  await loginAsSeed(page);
  await page.goto(`/strategies/${strategyId}/edit`);
  const extractButton = page.getByRole("button", { name: "抽取规则" });
  await expect(extractButton).toBeEnabled({ timeout: 20_000 });

  await extractButton.click();

  // 在途：按钮文案切换为「抽取中…」并禁用，防止重复提交 409
  const pendingButton = page.getByRole("button", { name: "抽取中…" });
  await expect(pendingButton).toBeVisible({ timeout: 20_000 });
  await expect(pendingButton).toBeDisabled();
  await expect(page.getByRole("button", { name: "抽取规则" })).toHaveCount(0);
  await expect(page.getByText(/当前 v\d+ · 抽取中$/)).toBeVisible();

  // 后端详情：extraction_status 保持 pending（worker 暂停，任务仍在队列）
  const detailResponse = await request.get(`${API_BASE}/api/v1/strategies/${strategyId}`, {
    headers: auth,
  });
  expect(detailResponse.status()).toBe(200);
  const detail = (await detailResponse.json()) as {
    current_version: { extraction_status: string } | null;
  };
  expect(detail.current_version?.extraction_status).toBe("pending");

  // 刷新后仍禁用（回读 pending，不依赖内存中的 jobRunning）
  await page.reload();
  await expect(page.getByRole("button", { name: "抽取中…" })).toBeDisabled({ timeout: 20_000 });
});
