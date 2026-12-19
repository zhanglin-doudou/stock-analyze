import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

/**
 * 抽取成功路径（P0 修复后）：趋势跟随模板 UI 新建 → 触发抽取 → 12 条 draft。
 *
 * 前置：
 *   1) API 与 worker 使用**同一组** LLM env：
 *      LLM_PROVIDERS_FILE=<playwright-stub/providers.stub.json> LLM_PROVIDER=stub STUB_LLM_API_KEY=stub
 *   2) stub LLM 已启动：python3 playwright-stub/stub_llm.py（默认 127.0.0.1:18091）
 *   3) 数据：seed-full 即可（用例自建策略，不依赖 prep 数据）
 *
 * 运行：
 *   E2E_LLM_STUB=1 E2E_BROWSER_CHANNEL=chrome npx playwright test tests/strategies-extract.spec.ts
 * 未设置 E2E_LLM_STUB 时整条 SKIP（`make e2e` 不会误跑）。
 */
const API_BASE = process.env.E2E_API_URL ?? "http://127.0.0.1:8000";

interface RuleItem {
  rule_id: string;
  rule_type: string;
  status: string;
  rule_version: number;
  source_version_id: string | null;
  source_span: { start: number; end: number } | null;
  source_quote: string | null;
  confidence_ppm: number | null;
}

test.describe.configure({ mode: "serial" });

test.skip(process.env.E2E_LLM_STUB !== "1", "需要 stub LLM（见文件头前置条件）");

test("趋势跟随模板新建 → 抽取成功 → 12 条 draft 且 span/quote 正确", async ({ page, request }) => {
  const login = await request.post(`${API_BASE}/api/v1/auth/login`, {
    data: { email: "1234@dev.com", password: "1234" },
  });
  expect(login.status()).toBe(200);
  const { access_token: token } = (await login.json()) as { access_token: string };
  const auth = { Authorization: `Bearer ${token}` };

  await loginAsSeed(page);

  // 1) 模板库：趋势跟随模板卡 → 复制并新建
  await page.goto("/strategies/templates");
  const trendCard = page
    .locator(".strategy-template-card")
    .filter({ has: page.getByRole("heading", { name: "趋势跟随" }) });
  await expect(trendCard).toBeVisible({ timeout: 20_000 });
  await expect(trendCard.locator("code").first()).toHaveText("trend_following_v1");
  await trendCard.getByRole("button", { name: "复制并新建" }).click();

  const copyDialog = page.getByRole("dialog", { name: /复制模板：趋势跟随/ });
  await expect(copyDialog).toBeVisible();
  const title = `趋势跟随抽取验收 ${Date.now()}`;
  await copyDialog.getByLabel("策略名称").fill(title);
  await copyDialog.getByRole("button", { name: "复制并打开规则审核" }).click();
  await expect(page.getByText("已复制模板；规则需要逐条确认")).toBeVisible({ timeout: 20_000 });
  await expect(page).toHaveURL(/\/strategies\/[0-9a-f-]+\/rules/, { timeout: 20_000 });
  const strategyId = page.url().split("/strategies/")[1]!.split("/")[0]!;

  // 模板副本：复制后规则为空，抽取前没有任何规则卡
  await expect(page.getByText(`仅当前版本 v1`)).toBeVisible({ timeout: 20_000 });
  await expect(page.locator(".strategy-rule-card")).toHaveCount(0);

  // 2) 编辑器：正文来自模板（含模板 code），点击抽取
  await page.goto(`/strategies/${strategyId}/edit`);
  const editor = page.getByLabel("策略正文 Markdown");
  await expect(editor).toBeVisible({ timeout: 20_000 });
  await expect(editor).toHaveValue(/模板 code：trend_following_v1/);
  const content = await editor.inputValue();
  await page.getByRole("button", { name: "抽取规则" }).click();
  await expect(page.getByRole("progressbar", { name: "任务进度" })).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("抽取完成，请逐条确认")).toBeVisible({ timeout: 90_000 });

  // 3) 规则页：12 条 draft（待确认），且每条来源原文/置信度齐备
  await page.goto(`/strategies/${strategyId}/rules`);
  const cards = page.locator(".strategy-rule-card");
  await expect(cards).toHaveCount(12, { timeout: 20_000 });
  await expect(page.locator(".strategy-rule-card").filter({ hasText: "待确认" })).toHaveCount(12);
  await expect(page.getByText(`仅当前版本 v1`)).toBeVisible();

  // 4) API 侧校验：12 条 draft、span 落在模板正文内且 quote 与切片逐字符一致
  const rulesResponse = await request.get(
    `${API_BASE}/api/v1/strategies/${strategyId}/rules?limit=200`,
    { headers: auth },
  );
  expect(rulesResponse.status()).toBe(200);
  const rules = ((await rulesResponse.json()) as { items: RuleItem[] }).items;
  expect(rules).toHaveLength(12);
  expect(rules.every((rule) => rule.status === "draft")).toBe(true);
  const ruleTypes = new Set(rules.map((rule) => rule.rule_type));
  expect(ruleTypes.size).toBe(12);
  const detailResponse = await request.get(`${API_BASE}/api/v1/strategies/${strategyId}`, {
    headers: auth,
  });
  const detail = (await detailResponse.json()) as {
    current_version_id: string;
    rules: RuleItem[];
  };
  const versions = await request.get(
    `${API_BASE}/api/v1/strategies/${strategyId}/versions/1`,
    { headers: auth },
  );
  const version = (await versions.json()) as { version_id: string; content_md: string };
  expect(version.content_md).toBe(content);
  for (const rule of detail.rules) {
    expect(rule.source_version_id).toBe(detail.current_version_id);
    expect(rule.source_span).not.toBeNull();
    expect(rule.source_quote).not.toBeNull();
    expect(rule.confidence_ppm).toBe(900000);
    const { start, end } = rule.source_span!;
    expect(version.content_md.slice(start, end)).toBe(rule.source_quote);
    expect(rule.source_quote!.startsWith("- ")).toBe(true);
  }

  // 5) UI 高亮：R01 卡片展示 mark 原文与置信度分档
  const r01 = page
    .locator(".strategy-rule-card")
    .filter({ hasText: "R01 · 单票权重上限（占总资产）" });
  await expect(r01).toHaveCount(1);
  await expect(r01).toContainText("置信度 高 · 900000 ppm");
  await expect(r01).toContainText("来源版本 v1");
  await expect(r01.getByLabel("原文高亮").locator("mark")).toContainText("单票权重");
  const r08 = page
    .locator(".strategy-rule-card")
    .filter({ hasText: "R08 · 止损触达后延迟退出天数上限" });
  await expect(r08).toContainText("止损线（%）");
  await expect(r08).toContainText("-8");
});
