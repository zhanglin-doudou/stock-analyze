import { expect, test } from "@playwright/test";

import { loginAsSeed, registerViaUi, uniqueEmail } from "./helpers";

/**
 * 认知策略 P1（T-CS-19）真实后端 E2E。
 *
 * 对应前端 `verification/README.md` 的 28 条路径清单，mock 专用断言已按真实后端数据调整：
 * - 种子策略：`验收低频持有策略`（low_frequency_v1 模板复制；04b34b 手工规则 R01/R03/R04/R08 已确认、R06 待确认）；
 * - 最新评估：2025-08-01 ~ 2026-06-30，N/M = 2/3，规则覆盖 75%，数据覆盖 100%；
 * - 画像：2025-08-01 ~ 2026-06-30（仓位水平 = 仓位偏低，入场时机 = 样本不足）；
 * - 对比：声明 vs 实际口径差异为空（后端一致性口径）。
 *
 * 前置：`make dev`（api/worker/web）+ `make seed-full`，以及上表策略数据（由验收脚本 `/tmp/mkdata.py` 准备）。
 * 浏览器：无 Playwright 自带 Chromium 时用 `E2E_BROWSER_CHANNEL=chrome` 复用本机 Chrome。
 */
const STRATEGY_TITLE = process.env.E2E_STRATEGY_TITLE ?? "验收低频持有策略";
const API_BASE = process.env.E2E_API_URL ?? "http://127.0.0.1:8000";

interface StrategySummary {
  strategy_id: string;
  title: string;
  status: string;
}

interface EvalRun {
  run_id: string;
  status: string;
  period_start: string;
  period_end: string;
}

async function apiLogin(request: import("@playwright/test").APIRequestContext): Promise<string> {
  const response = await request.post(`${API_BASE}/api/v1/auth/login`, {
    data: { email: "1234@dev.com", password: "1234" },
  });
  expect(response.status()).toBe(200);
  const body = (await response.json()) as { access_token: string };
  return body.access_token;
}

async function apiGet<T>(
  request: import("@playwright/test").APIRequestContext,
  token: string,
  path: string,
): Promise<T> {
  const response = await request.get(`${API_BASE}/api/v1${path}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(response.status(), `${path} 应返回 200`).toBe(200);
  return (await response.json()) as T;
}

test.describe.configure({ mode: "serial" });

test("认知策略中心、导航、模板与 404（清单 1–5、25、26）", async ({ page, request }) => {
  const token = await apiLogin(request);
  const list = await apiGet<{ items: StrategySummary[] }>(request, token, "/strategies?limit=50");
  const strategy = list.items.find((item) => item.title === STRATEGY_TITLE);
  expect(strategy, `种子策略「${STRATEGY_TITLE}」必须存在`).toBeTruthy();

  await loginAsSeed(page);
  await page.goto("/strategies");

  // 1 · 当前策略卡
  const currentCard = page.getByRole("region", { name: "当前策略" });
  await expect(currentCard).toBeVisible({ timeout: 20_000 });
  await expect(currentCard.getByRole("heading", { name: STRATEGY_TITLE })).toBeVisible();

  // 2 · 最新评估 N/M（取评估列表首条，按后端 summary 原样渲染；取消/排队中的 run 显示 —）
  const latestRuns = await apiGet<{ items: Array<EvalRun & { summary?: Record<string, unknown> }> }>(
    request,
    token,
    `/strategy-evaluations?strategy_id=${strategy!.strategy_id}&limit=5`,
  );
  const latest = latestRuns.items[0];
  const n = typeof latest?.summary?.["N"] === "number" ? latest.summary["N"] : "—";
  const m = typeof latest?.summary?.["M"] === "number" ? latest.summary["M"] : "—";
  await expect(currentCard.getByText("最新评估")).toBeVisible();
  await expect(currentCard.locator(".strategy-kpi strong").nth(1)).toHaveText(`${n}/${m}`, {
    timeout: 20_000,
  });

  // 3 · 待确认规则提示（R06 仍为 draft；数量以详情 rule_counts 为准）
  await expect(currentCard.getByText(/有\s*\d+\s*条待确认规则/)).toBeVisible();

  // 4–5 · 导航「分析」组展开后含「认知策略」
  const analysisGroup = page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: /分析/ });
  if (await analysisGroup.isVisible().catch(() => false)) {
    const expanded = await analysisGroup.getAttribute("aria-expanded");
    if (expanded === "false") await analysisGroup.click();
  }
  await expect(page.getByRole("link", { name: "认知策略" })).toBeVisible();

  // 25 · 模板库 3 张模板卡
  await page.goto("/strategies/templates");
  await expect(page.getByRole("heading", { name: "策略模板库" })).toBeVisible();
  await expect(page.locator(".strategy-template-card")).toHaveCount(3);
  await expect(page.getByRole("heading", { name: "均衡配置" })).toBeVisible();

  // 26 · 404：不存在的策略 ID（真实后端 user_message 为「找不到该资源。」）
  await page.goto("/strategies/00000000-0000-4000-8000-000000000000");
  const problem = page.getByRole("alert").first();
  await expect(problem).toBeVisible({ timeout: 20_000 });
  await expect(problem.getByText("找不到该资源。")).toBeVisible();
  await expect(problem.getByText("NOT_FOUND", { exact: true })).toBeVisible();
});

test("概览、文档正文/预览与规则审核（清单 6–13、422）", async ({ page, request }) => {
  const token = await apiLogin(request);
  const list = await apiGet<{ items: StrategySummary[] }>(request, token, "/strategies?limit=50");
  const strategy = list.items.find((item) => item.title === STRATEGY_TITLE);
  expect(strategy).toBeTruthy();
  const strategyId = strategy!.strategy_id;

  await loginAsSeed(page);

  // 6–7 · 概览三块
  await page.goto(`/strategies/${strategyId}`);
  await expect(page.getByRole("region", { name: "当前版本" })).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("region", { name: "规则状态" })).toBeVisible();
  await expect(page.getByRole("region", { name: "最近评估" })).toBeVisible();
  await expect(page.getByText("N / M", { exact: true })).toBeVisible();

  // 8–9 · 文档正文加载 + Markdown 预览（模板正文：组合暴露 / 止损 -10%）
  await page.goto(`/strategies/${strategyId}/edit`);
  const editor = page.getByLabel("策略正文 Markdown");
  await expect(editor).toBeVisible({ timeout: 20_000 });
  await expect(editor).toHaveValue(/组合暴露/);
  await page.getByRole("button", { name: "预览" }).click();
  await expect(page.locator(".strategy-preview")).toContainText("止损 -10%");
  await page.getByRole("button", { name: "编辑", exact: true }).click();

  // 10–13 · 规则审核：R01 标签、R08 参数区、编辑与手工创建弹窗
  await page.goto(`/strategies/${strategyId}/rules`);
  await expect(page.getByRole("heading", { name: "规则审核" })).toBeVisible({ timeout: 20_000 });
  // 规则列表按全部来源版本返回（v1/v2 可能各有一条），同名规则取第一条即可。
  const r01Card = page
    .locator(".strategy-rule-card")
    .filter({ hasText: "R01 · 单票权重上限（占总资产）" })
    .first();
  await expect(r01Card).toBeVisible();
  const r08Card = page
    .locator(".strategy-rule-card")
    .filter({ hasText: "R08 · 止损触达后延迟退出天数上限" })
    .first();
  await expect(r08Card.getByText("止损线（%）")).toBeVisible();
  await expect(r08Card.locator("dd").filter({ hasText: /^-\d+$/ }).first()).toBeVisible();

  await page.getByRole("button", { name: "编辑阈值" }).first().click();
  const editDialog = page.getByRole("dialog", { name: "编辑规则阈值" });
  await expect(editDialog).toBeVisible();
  await editDialog.getByRole("button", { name: "取消" }).click();
  await expect(editDialog).toBeHidden();

  await page.getByRole("button", { name: "手工创建规则" }).click();
  const createDialog = page.getByRole("dialog", { name: "手工创建规则" });
  await expect(createDialog).toBeVisible();
  // 422 · 非法阈值（后端 VALIDATION_ERROR，弹窗内展示 errors[]）
  await createDialog
    .getByRole("combobox", { name: "规则类型" })
    .selectOption("max_single_position_weight");
  await createDialog.getByLabel("阈值").fill("abc");
  await createDialog.getByRole("button", { name: "创建规则" }).click();
  const dialogProblem = createDialog.getByRole("alert");
  await expect(dialogProblem).toContainText("请求参数有问题。", { timeout: 20_000 });
  await expect(dialogProblem).toContainText("VALIDATION_ERROR");
  await expect(dialogProblem).toContainText("value 不是十进制数");
  await createDialog.getByRole("button", { name: "取消" }).click();
});

test("评估列表与报告、证据、判定筛选（清单 14–19）", async ({ page, request }) => {
  const token = await apiLogin(request);
  const list = await apiGet<{ items: StrategySummary[] }>(request, token, "/strategies?limit=50");
  const strategy = list.items.find((item) => item.title === STRATEGY_TITLE);
  expect(strategy).toBeTruthy();
  const strategyId = strategy!.strategy_id;
  const runs = await apiGet<{ items: EvalRun[] }>(
    request,
    token,
    `/strategy-evaluations?strategy_id=${strategyId}&limit=20`,
  );
  const run = runs.items.find((item) => item.status === "succeeded");
  expect(run, "至少一次成功评估").toBeTruthy();

  await loginAsSeed(page);

  // 14–15 · 评估列表：期间行 + N/M 列
  await page.goto(`/strategies/${strategyId}/evaluations`);
  const runRow = page.locator("tbody tr").filter({ hasText: `${run!.period_start} ~ ${run!.period_end}` });
  await expect(runRow).toBeVisible({ timeout: 20_000 });
  await expect(runRow).toContainText("2 / 3");
  await expect(runRow).toContainText("75%");
  await expect(runRow).toContainText("100%");

  // 16 · M≥3 时展示总体符合度（真实后端 M=3，与 mock 的「暂不出」不同）
  await page.goto(`/strategies/${strategyId}/evaluations/${run!.run_id}`);
  const conclusion = page.getByRole("region", { name: "结论条" });
  await expect(conclusion).toContainText("2/3", { timeout: 20_000 });
  await expect(conclusion).toContainText("规则覆盖 75%，数据覆盖 100%。");

  // 17 · 四种判定结果卡（rules_total=4：pass 2 / violation 1 / not_applicable 1）
  await expect(page.locator(".strategy-result-card")).toHaveCount(4);
  await expect(page.getByText("不适用", { exact: true }).first()).toBeVisible();

  // 18–19 · 证据抽屉：实测值 +「打开对应页面」深链
  await page.getByRole("button", { name: "证据" }).first().click();
  const evidenceDialog = page.getByRole("dialog", { name: /证据 · / });
  await expect(evidenceDialog).toBeVisible();
  await expect(evidenceDialog).toContainText("打开对应页面");
  await expect(evidenceDialog).toContainText(/值 0\.\d+/);
  await expect(evidenceDialog).toContainText("口径版本");
  await page.keyboard.press("Escape");
  await expect(evidenceDialog).toBeHidden();

  // 判定筛选：违背 → 1 条
  await page.getByRole("button", { name: "违背", exact: true }).click();
  await expect(page.locator(".strategy-result-card")).toHaveCount(1);
  await expect(page.locator(".strategy-result-card").first()).toContainText("违背");
});

test("人物画像与三种对比（清单 20–24）", async ({ page, request }) => {
  const token = await apiLogin(request);
  const list = await apiGet<{ items: StrategySummary[] }>(request, token, "/strategies?limit=50");
  const strategy = list.items.find((item) => item.title === STRATEGY_TITLE);
  expect(strategy).toBeTruthy();
  const strategyId = strategy!.strategy_id;

  await loginAsSeed(page);

  // 20–22 · 画像：先看默认季度空态，再切到有评估的期间
  await page.goto("/strategies/profile");
  await expect(page.getByRole("heading", { name: "人物画像" })).toBeVisible({ timeout: 20_000 });
  await page.getByLabel("开始日期").fill("2025-08-01");
  await page.getByLabel("结束日期").fill("2026-06-30");
  const positionCard = page.locator(".strategy-dimension-grid article").filter({ hasText: "仓位水平" });
  await expect(positionCard).toBeVisible({ timeout: 20_000 });
  await expect(positionCard).toContainText("仓位偏低");
  const insufficientCard = page.locator(".strategy-dimension-grid article").filter({ hasText: "入场时机" });
  await expect(insufficientCard).toContainText("样本不足");
  await expect(page.getByRole("region", { name: "画像历史" })).toBeVisible();

  // 23–24 · 对比：声明 vs 实际
  await page.goto(`/strategies/compare?strategy_id=${strategyId}`);
  await expect(page.getByRole("heading", { name: "策略对比" })).toBeVisible({ timeout: 20_000 });
  await page.getByRole("combobox", { name: "评估" }).selectOption({ index: 1 });
  await page.getByRole("button", { name: "开始对比" }).click();
  await expect(page.getByRole("region", { name: "口径差异" })).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("region", { name: "口径差异" })).toContainText("两侧口径一致");
  await expect(page.getByRole("region", { name: "对比结论" })).toContainText("存在与声明不一致的规则");
  const detailTable = page.getByRole("table", { name: "对比明细" });
  await expect(detailTable).toContainText("单票权重上限（占总资产）");
  await expect(detailTable).toContainText("止损触达后延迟退出天数上限");
});

test("admin 403 与空账号空态（清单 27–28）", async ({ page }) => {
  // 403 · admin 读业务数据
  await page.goto("/login");
  await page.getByLabel("邮箱").fill("admin@demo.example.com");
  await page.locator('input[type="password"]').fill("1234");
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await expect(page).not.toHaveURL(/\/login/, { timeout: 20_000 });
  await page.goto("/strategies");
  const denied = page.getByRole("alert").first();
  await expect(denied).toBeVisible({ timeout: 20_000 });
  await expect(denied).toContainText("ADMIN_CANNOT_READ_TRADES");
  await expect(denied).toContainText("管理员账号不能查看交易明细。");

  // 27 · 空账号策略中心
  await registerViaUi(page, uniqueEmail());
  await page.goto("/strategies");
  await expect(page.getByRole("region", { name: "空策略" })).toContainText("还没有策略", { timeout: 20_000 });

  // 28 · 空账号画像空态
  await page.goto("/strategies/profile");
  await expect(page.getByRole("region", { name: "画像空态" })).toContainText("还没有可展示的画像", {
    timeout: 20_000,
  });
});

test("抽取任务失败按 job 状态回显（LLM 未配置）", async ({ page, request }) => {
  test.skip(process.env.E2E_LLM_DISABLED !== "1", "仅在 LLM_PROVIDER=none 的环境校验失败回显");

  const token = await apiLogin(request);
  const list = await apiGet<{ items: StrategySummary[] }>(request, token, "/strategies?limit=50");
  const strategy = list.items.find((item) => item.title === STRATEGY_TITLE);
  expect(strategy).toBeTruthy();

  await loginAsSeed(page);
  await page.goto(`/strategies/${strategy!.strategy_id}/edit`);
  await expect(page.getByLabel("策略正文 Markdown")).toBeVisible({ timeout: 20_000 });
  await page.getByRole("button", { name: "抽取规则" }).click();
  const progress = page.getByRole("progressbar", { name: "任务进度" });
  await expect(progress).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("抽取失败；可修正正文后重试")).toBeVisible({ timeout: 60_000 });
  // 版本状态标记为「抽取失败」，任务条进入 failed 终态
  await expect(page.getByText(/当前 v\d+ · 抽取失败/)).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText(/任务 job_.*：100% · failed/)).toBeVisible({ timeout: 60_000 });
});

test("409 规则版本冲突与文档保存（If-Match）", async ({ page, request }) => {
  const token = await apiLogin(request);
  const list = await apiGet<{ items: StrategySummary[] }>(request, token, "/strategies?limit=50");
  const strategy = list.items.find((item) => item.title === STRATEGY_TITLE);
  expect(strategy).toBeTruthy();
  const strategyId = strategy!.strategy_id;

  // 独立策略承载 409：编辑已确认规则会保留 superseded 旧行，旧行的确认请求返回 409 VERSION_CONFLICT。
  const created = await request.post(`${API_BASE}/api/v1/strategies`, {
    headers: {
      Authorization: `Bearer ${token}`,
      "Idempotency-Key": `e2e-409-${Date.now()}-${Math.random().toString(36).slice(2)}`,
    },
    data: { title: `E2E 409 校验策略 ${Date.now()}`, template_code: "low_frequency_v1" },
  });
  expect(created.status()).toBe(201);
  const conflictStrategy = (await created.json()) as StrategySummary;

  const ruleResponse = await request.post(
    `${API_BASE}/api/v1/strategies/${conflictStrategy.strategy_id}/rules`,
    {
      headers: {
        Authorization: `Bearer ${token}`,
        "Idempotency-Key": `e2e-409-rule-${Date.now()}-${Math.random().toString(36).slice(2)}`,
      },
      data: {
        rule_type: "max_single_position_weight",
        threshold: { value: "0.20000000", scale: 8 },
        sample_min: 3,
      },
    },
  );
  expect(ruleResponse.status()).toBe(201);
  const manualRule = (await ruleResponse.json()) as { rule_id: string; rule_version: number };

  const confirmedRule = await request.post(
    `${API_BASE}/api/v1/strategies/${conflictStrategy.strategy_id}/rules/${manualRule.rule_id}/confirm`,
    {
      headers: {
        Authorization: `Bearer ${token}`,
        "If-Match": String(manualRule.rule_version),
        "Idempotency-Key": `e2e-409-confirm-${Date.now()}-${Math.random().toString(36).slice(2)}`,
      },
    },
  );
  expect(confirmedRule.status()).toBe(200);

  await loginAsSeed(page);
  await page.goto(`/strategies/${conflictStrategy.strategy_id}/rules`);
  const confirmedCard = page
    .locator(".strategy-rule-card")
    .filter({ hasText: "R01 · 单票权重上限（占总资产）" })
    .first();
  await expect(confirmedCard).toContainText("已确认", { timeout: 20_000 });

  // 模拟另一路并发编辑：旧行保留为 superseded，页面仍指向旧 rule_id
  const edited = await request.patch(
    `${API_BASE}/api/v1/strategies/${conflictStrategy.strategy_id}/rules/${manualRule.rule_id}`,
    {
      headers: { Authorization: `Bearer ${token}`, "If-Match": String(manualRule.rule_version) },
      data: {
        threshold: { value: "0.15000000", scale: 8 },
        sample_min: 3,
        explanation: "E2E 并发冲突准备",
      },
    },
  );
  expect(edited.status(), "PATCH 应成功生成新规则版本").toBe(200);

  await page.reload();
  const supersededCard = page
    .locator(".strategy-rule-card")
    .filter({ hasText: "R01 · 单票权重上限（占总资产）" })
    .filter({ hasText: "已替代" })
    .first();
  await expect(supersededCard).toBeVisible({ timeout: 20_000 });
  await supersededCard.getByRole("button", { name: "确认", exact: true }).click();
  await expect(page.getByText("规则已变化，请刷新后重试")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("alert").first()).toContainText("VERSION_CONFLICT");

  // 文档保存：新增一行 → 生成新版本 v2（If-Match 乐观锁）
  await page.goto(`/strategies/${strategyId}/edit`);
  const editor = page.getByLabel("策略正文 Markdown");
  await expect(editor).toBeVisible({ timeout: 20_000 });
  const original = await editor.inputValue();
  await editor.fill(`${original}\n\n## 6. 验收追加\n\n- E2E 保存于真实后端（If-Match 乐观锁）。\n`);
  await page.getByLabel("变更说明").fill("E2E 保存验证");
  await page.getByRole("button", { name: "保存新版本" }).click();
  await expect(page.getByText("已保存；如内容有变化会生成新版本")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("region", { name: "文档编辑" })).toContainText(/当前 v[2-9]\d*/, {
    timeout: 20_000,
  });
});
