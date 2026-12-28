import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

/**
 * fix3 前端修复复验（真实后端）：
 *   1) Compare：版本空选校验、切换策略重置、查询错误（422）不残留旧结论
 *   2) 版本冲突：VERSION_CONFLICT 后提示 + 重新加载最新版本（回读）
 *   3) Persona：`*_units` 按 scale 格式化为小数，不展示裸整数
 *
 * 前置：seed-full + prep（验收低频持有策略、评估、画像），worker 使用 stub LLM 运行。
 * 运行：E2E_BROWSER_CHANNEL=chrome npx playwright test tests/strategies-fix3.spec.ts
 */
const API_BASE = process.env.E2E_API_URL ?? "http://127.0.0.1:8000";

async function token(request: import("@playwright/test").APIRequestContext): Promise<string> {
  const res = await request.post(`${API_BASE}/api/v1/auth/login`, {
    data: { email: "1234@dev.com", password: "1234" },
  });
  expect(res.status()).toBe(200);
  return ((await res.json()) as { access_token: string }).access_token;
}

test.describe.configure({ mode: "serial" });

test("Compare：版本空选提示、切换策略重置、查询错误不残留结论", async ({ page, request }) => {
  const auth = { Authorization: `Bearer ${await token(request)}` };
  // 第二条策略用于验证「切策略重置」
  const switchTitle = `切换重置验收 ${Date.now()}`;
  const created = await request.post(`${API_BASE}/api/v1/strategies`, {
    data: { title: switchTitle, template_code: "low_frequency_v1" },
    headers: { ...auth, "Idempotency-Key": `e2e-switch-${Date.now()}` },
  });
  expect(created.status()).toBe(201);

  await loginAsSeed(page);
  await page.goto("/strategies/compare");
  await expect(page.getByRole("region", { name: "对比条件" })).toBeVisible({ timeout: 20_000 });

  const strategySelect = page.getByLabel("策略", { exact: true });
  await strategySelect.selectOption({ label: "验收低频持有策略" });
  await page.getByLabel("对比模式").selectOption("version");

  // 1) 版本空选：只提示校验错误，不出结论
  await expect(page.getByLabel("版本 A")).toHaveValue("");
  await expect(page.getByLabel("版本 B")).toHaveValue("");
  await page.getByRole("button", { name: "开始对比" }).click();
  await expect(page.getByText("版本 A/B 需要选择正整数版本号")).toBeVisible();
  await expect(page.getByRole("region", { name: "对比结论" })).toHaveCount(0);

  // 2) v1 vs v1：同版本对比可出结论，口径差异仍标注「版本对比不判断更好」
  await expect(page.getByLabel("版本 A").locator("option", { hasText: "v1" })).toHaveCount(1);
  await page.getByLabel("版本 A").selectOption("1");
  await page.getByLabel("版本 B").selectOption("1");
  await page.getByLabel("期间开始").fill("2025-08-01");
  await page.getByLabel("期间结束").fill("2026-06-30");
  await page.getByRole("button", { name: "开始对比" }).click();
  await expect(page.getByRole("region", { name: "对比结论" })).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("region", { name: "口径差异" })).toContainText(
    "两个策略版本口径不同",
  );

  // 3) 切策略：版本选择清空、旧结论消失
  await strategySelect.selectOption({ label: switchTitle });
  await expect(page.getByLabel("版本 A")).toHaveValue("");
  await expect(page.getByLabel("版本 B")).toHaveValue("");
  await expect(page.getByRole("region", { name: "对比结论" })).toHaveCount(0);

  // 4) 查询错误（真实后端 422）：期间倒挂，报错且不残留旧结论
  await page.getByLabel("对比模式").selectOption("period");
  await page.getByLabel("期间 A 开始").fill("2026-06-30");
  await page.getByLabel("期间 A 结束").fill("2025-01-01");
  await page.getByLabel("期间 B 开始").fill("2025-08-01");
  await page.getByLabel("期间 B 结束").fill("2026-06-30");
  await page.getByRole("button", { name: "开始对比" }).click();
  await expect(page.getByRole("alert")).toBeVisible({ timeout: 20_000 });
  await expect(page.locator(".problem-code")).toHaveText("VALIDATION_ERROR");
  await expect(page.getByRole("region", { name: "对比结论" })).toHaveCount(0);
});

test("文档保存 409：VERSION_CONFLICT 提示可重新加载最新版本", async ({ page, request }) => {
  const auth = { Authorization: `Bearer ${await token(request)}` };
  const created = await request.post(`${API_BASE}/api/v1/strategies`, {
    data: { title: `冲突回读验收 ${Date.now()}`, template_code: "low_frequency_v1" },
    headers: { ...auth, "Idempotency-Key": `e2e-conflict-${Date.now()}` },
  });
  expect(created.status()).toBe(201);
  const { strategy_id: strategyId } = (await created.json()) as { strategy_id: string };

  await loginAsSeed(page);
  await page.goto(`/strategies/${strategyId}/edit`);
  await expect(page.getByText("当前 v1")).toBeVisible({ timeout: 20_000 });

  // 外部先保存一次，推进文档版本
  const detail = (await (
    await request.get(`${API_BASE}/api/v1/strategies/${strategyId}`, { headers: auth })
  ).json()) as {
    version: number;
    current_version_no: number;
    current_version: { content_md: string };
  };
  const baseContent = detail.current_version.content_md;
  const external = await request.put(`${API_BASE}/api/v1/strategies/${strategyId}`, {
    data: { content_md: `${baseContent}\n\n外部新增段落。` },
    headers: { ...auth, "If-Match": JSON.stringify(detail.version) },
  });
  expect(external.status()).toBe(200);

  // 页面仍持旧 If-Match：保存必 409，并提示回读
  const editor = page.getByLabel("策略正文 Markdown");
  await expect(editor).toBeVisible();
  await editor.fill(`${baseContent}\n\n页面编辑段落。`);
  await page.getByRole("button", { name: "保存新版本" }).click();
  await expect(page.getByText("版本冲突：文档已被其他操作更新")).toBeVisible({ timeout: 20_000 });
  await expect(page.locator(".problem-code")).toHaveText("VERSION_CONFLICT");

  await page.getByRole("button", { name: "重新加载最新版本" }).click();
  await expect(page.getByText("当前 v2")).toBeVisible({ timeout: 20_000 });
  await expect(editor).toHaveValue(/外部新增段落/);
});

test("Persona：`*_units` 渲染为小数，不出现裸整数与字段名", async ({ page }) => {
  await loginAsSeed(page);
  await page.goto("/persona");
  await page.getByLabel("期间类型").selectOption("custom");
  await page.getByLabel("开始日期").fill("2025-08-01");
  await page.getByLabel("结束日期").fill("2026-06-30");
  const overview = page.getByRole("region", { name: "总体概览" });
  await expect(overview).toBeVisible({ timeout: 30_000 });

  const positionCard = page
    .getByTestId("persona-evidence-card")
    .filter({ has: page.getByRole("heading", { name: "仓位水平" }) });
  const row = positionCard
    .locator(".persona-fact-row")
    .filter({ hasText: "平均仓位（比例）" });
  await expect(row).toHaveCount(1);
  const value = (await row.locator("dd").innerText()).trim();
  expect(value).toMatch(/^0\.\d+$/);
  expect(value).not.toMatch(/84147750/);

  const body = await page.locator("main, .strategy-page").first().innerText();
  expect(body).not.toContain("_units");
  expect(body).not.toContain("avg_position_ratio_units");
});
