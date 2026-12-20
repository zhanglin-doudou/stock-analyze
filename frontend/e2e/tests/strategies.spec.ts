import { execFileSync } from "node:child_process";

import { expect, test } from "@playwright/test";

import { loginAsSeed, registerViaUi, uniqueEmail } from "./helpers";

/**
 * 认知策略 P1 最终复验（fix2 累计补丁）真实后端 E2E。
 *
 * 前置：`make dev`（api/worker/web）+ `make seed-full` + `/tmp/prep_strategy.py` 造数
 * （`验收低频持有策略`：v1 模板正文，R01 已确认且带抽取原文/span/置信度 920000，
 *  R03/R04/R08 已确认，R06 待确认；2025-08-01~2026-06-30 评估成功；画像已重建）。
 *
 * 覆盖 fix1 五项（空白新建 201、superseded 只读、当前版本计数/409 引导、job 错误码、
 * 规则列表仅当前版本）与新 UI 五项（模板正文预览/复制、规则原文高亮+置信度、
 * 取消中提示与按钮禁用、403 文案、版本行级 diff）。
 */
const STRATEGY_TITLE = process.env.E2E_STRATEGY_TITLE ?? "验收低频持有策略";
const API_BASE = process.env.E2E_API_URL ?? "http://127.0.0.1:8000";
const DB = {
  host: "127.0.0.1",
  port: "5433",
  user: "stock_owner",
  password: "stock_owner_pw",
  name: "stock_analyze",
};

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
  job_id?: string | null;
  cancel_requested?: boolean;
}

function psql(sql: string): string {
  const args = ["-h", DB.host, "-p", DB.port, "-U", DB.user, "-d", DB.name, "-tAc", sql];
  return execFileSync("psql", args, {
    env: { ...process.env, PGPASSWORD: DB.password },
    encoding: "utf8",
  }).trim();
}

async function apiLogin(request: import("@playwright/test").APIRequestContext): Promise<string> {
  const response = await request.post(`${API_BASE}/api/v1/auth/login`, {
    data: { email: "1234@dev.com", password: "1234" },
  });
  expect(response.status()).toBe(200);
  return ((await response.json()) as { access_token: string }).access_token;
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

async function seedStrategy(
  request: import("@playwright/test").APIRequestContext,
  token: string,
): Promise<StrategySummary & { strategy_id: string }> {
  const list = await apiGet<{ items: StrategySummary[] }>(request, token, "/strategies?limit=50");
  const strategy = list.items.find((item) => item.title === STRATEGY_TITLE);
  // `make e2e` 只跑 seed-full，不造策略数据；缺种子时按 SKIP 处理，避免污染全局 E2E。
  test.skip(!strategy, `缺少验收种子策略「${STRATEGY_TITLE}」（先执行 /tmp/prep_strategy.py）`);
  return strategy!;
}

test.describe.configure({ mode: "serial" });

test("中心/导航/模板正文预览与复制/404（清单 1–5、25、26 + 模板新 UI）", async ({ page, context, request }) => {
  const token = await apiLogin(request);
  const strategy = await seedStrategy(request, token);

  await loginAsSeed(page);
  await page.goto("/strategies");

  const currentCard = page.getByRole("region", { name: "当前策略" });
  await expect(currentCard).toBeVisible({ timeout: 20_000 });
  await expect(currentCard.getByRole("heading", { name: STRATEGY_TITLE })).toBeVisible();
  // 列表（策略中心）内更新时间用绝对格式。
  await expect(currentCard).toContainText(/更新于 \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}/);

  const latestRuns = await apiGet<{ items: Array<EvalRun & { summary?: Record<string, unknown> }> }>(
    request,
    token,
    `/strategy-evaluations?strategy_id=${strategy.strategy_id}&limit=5`,
  );
  const latest = latestRuns.items[0];
  const n = typeof latest?.summary?.["N"] === "number" ? latest.summary["N"] : "—";
  const m = typeof latest?.summary?.["M"] === "number" ? latest.summary["M"] : "—";
  await expect(currentCard.getByText("最新评估")).toBeVisible();
  await expect(currentCard.locator(".strategy-kpi strong").nth(1)).toHaveText(`${n}/${m}`, {
    timeout: 20_000,
  });
  await expect(currentCard.getByText(/有\s*\d+\s*条待确认规则/)).toBeVisible();

  const analysisGroup = page
    .getByRole("navigation", { name: "主导航" })
    .getByRole("button", { name: /分析/ });
  if (await analysisGroup.isVisible().catch(() => false)) {
    const expanded = await analysisGroup.getAttribute("aria-expanded");
    if (expanded === "false") await analysisGroup.click();
  }
  await expect(page.getByRole("link", { name: "认知策略" })).toBeVisible();

  // 模板：3 张卡 + 正文预览（API-151 content_md）+ 复制正文
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/strategies/templates");
  await expect(page.getByRole("heading", { name: "策略模板库" })).toBeVisible();
  await expect(page.locator(".strategy-template-card")).toHaveCount(3);
  await page.getByRole("button", { name: "查看正文" }).first().click();
  const preview = page.getByRole("dialog", { name: /模板正文：/ });
  await expect(preview).toBeVisible();
  await expect(preview).toContainText("组合暴露");
  await expect(preview).toContainText("止损");
  await preview.getByRole("button", { name: "复制正文" }).click();
  await expect(preview.getByRole("button", { name: "已复制" })).toBeVisible({ timeout: 20_000 });
  await page.keyboard.press("Escape");
  await expect(preview).toBeHidden();

  await page.goto("/strategies/00000000-0000-4000-8000-000000000000");
  const problem = page.getByRole("alert").first();
  await expect(problem).toBeVisible({ timeout: 20_000 });
  await expect(problem.getByText("找不到该资源。")).toBeVisible();
  await expect(problem.getByText("NOT_FOUND", { exact: true })).toBeVisible();
});

test("概览/文档/规则：仅当前版本、原文高亮+置信度、superseded 之外的操作、422", async ({ page, request }) => {
  const token = await apiLogin(request);
  const strategy = await seedStrategy(request, token);
  const strategyId = strategy.strategy_id;

  const detail = await apiGet<{ current_version_no: number }>(
    request,
    token,
    `/strategies/${strategyId}`,
  );

  await loginAsSeed(page);
  await page.goto(`/strategies/${strategyId}`);
  await expect(page.getByRole("region", { name: "当前版本" })).toBeVisible({ timeout: 20_000 });
  // 非列表（概览）时间用相对时间，hover 给出完整 YYYY-MM-DD HH:mm:ss。
  const overviewTime = page.locator(".strategy-dl time").first();
  await expect(overviewTime).toHaveText(/(前|内)$/);
  await overviewTime.hover();
  await expect(page.getByRole("tooltip")).toHaveText(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/);
  // 当前版本口径：标题带版本号
  await expect(
    page.getByRole("heading", { name: `规则状态 · 当前版本 v${detail.current_version_no}` }),
  ).toBeVisible();
  await expect(page.getByText(`仅统计当前版本 v${detail.current_version_no}`)).toBeVisible();

  await page.goto(`/strategies/${strategyId}/edit`);
  const editor = page.getByLabel("策略正文 Markdown");
  await expect(editor).toHaveValue(/组合暴露/);
  await page.getByRole("button", { name: "预览" }).click();
  await expect(page.locator(".strategy-preview")).toContainText("止损 -10%");
  await page.getByRole("button", { name: "编辑", exact: true }).click();

  // 规则：仅当前版本（同名规则只有一张卡）
  await page.goto(`/strategies/${strategyId}/rules`);
  await expect(page.getByText(`仅当前版本 v${detail.current_version_no}`)).toBeVisible({
    timeout: 20_000,
  });
  const r01Cards = page
    .locator(".strategy-rule-card")
    .filter({ hasText: "R01 · 单票权重上限（占总资产）" });
  await expect(r01Cards).toHaveCount(1);
  const r01Card = r01Cards.first();
  await expect(r01Card).toContainText("置信度 高 · 920000 ppm");
  const highlight = r01Card.getByLabel("原文高亮");
  await expect(highlight).toBeVisible();
  await expect(highlight.locator("mark")).toContainText("单票权重（占总资产）");
  await expect(r01Card).toContainText("来源版本 v1");
  await expect(r01Card).toContainText("span");

  const r08Card = page
    .locator(".strategy-rule-card")
    .filter({ hasText: "R08 · 止损触达后延迟退出天数上限" })
    .first();
  await expect(r08Card.getByText("止损线（%）")).toBeVisible();
  await expect(r08Card).toContainText("无置信度（手工/旧数据）");
  await expect(r08Card).toContainText("手工创建或旧数据：没有抽取原文与定位。");

  // 422：非法阈值
  await page.getByRole("button", { name: "手工创建规则" }).click();
  const createDialog = page.getByRole("dialog", { name: "手工创建规则" });
  await createDialog
    .getByRole("combobox", { name: "规则类型" })
    .selectOption("max_single_position_weight");
  await createDialog.getByLabel("阈值").fill("abc");
  await createDialog.getByRole("button", { name: "创建规则" }).click();
  const dialogProblem = createDialog.getByRole("alert");
  await expect(dialogProblem).toContainText("请求参数有问题。", { timeout: 20_000 });
  await expect(dialogProblem).toContainText("VALIDATION_ERROR");
  await createDialog.getByRole("button", { name: "取消" }).click();
});

test("评估列表与报告、证据、判定筛选", async ({ page, request }) => {
  const token = await apiLogin(request);
  const strategy = await seedStrategy(request, token);
  const runs = await apiGet<{ items: EvalRun[] }>(
    request,
    token,
    `/strategy-evaluations?strategy_id=${strategy.strategy_id}&limit=20`,
  );
  const run = runs.items.find((item) => item.status === "succeeded");
  expect(run, "至少一次成功评估").toBeTruthy();

  await loginAsSeed(page);
  await page.goto(`/strategies/${strategy.strategy_id}/evaluations`);
  const runRow = page.locator("tbody tr").filter({ hasText: `${run!.period_start} ~ ${run!.period_end}` });
  await expect(runRow).toBeVisible({ timeout: 20_000 });
  await expect(runRow).toContainText("2 / 3");
  // 列表（评估列表）内创建时间用绝对格式。
  await expect(runRow).toContainText(/\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}/);

  await page.goto(`/strategies/${strategy.strategy_id}/evaluations/${run!.run_id}`);
  const conclusion = page.getByRole("region", { name: "结论条" });
  await expect(conclusion).toContainText("2/3", { timeout: 20_000 });
  await expect(conclusion).toContainText("规则覆盖 75%，数据覆盖 100%。");
  await expect(page.locator(".strategy-result-card")).toHaveCount(4);

  // 证据只挂在实际有样本的结果上；取「违背」卡（R04 仓位区间）验证抽屉内容
  const violationCard = page.locator(".strategy-result-card").filter({ hasText: "违背" }).first();
  await violationCard.getByRole("button", { name: "证据" }).click();
  const evidenceDialog = page.getByRole("dialog", { name: /证据 · / });
  await expect(evidenceDialog).toContainText("打开对应页面");
  await expect(evidenceDialog).toContainText(/值 0\.\d+/);
  await page.keyboard.press("Escape");
  await expect(evidenceDialog).toBeHidden();

  await page.getByRole("button", { name: "违背", exact: true }).click();
  await expect(page.locator(".strategy-result-card")).toHaveCount(1);
});

test("人物画像与三种对比", async ({ page, request }) => {
  const token = await apiLogin(request);
  const strategy = await seedStrategy(request, token);

  await loginAsSeed(page);
  await page.goto("/strategies/profile");
  await page.getByLabel("开始日期").fill("2025-08-01");
  await page.getByLabel("结束日期").fill("2026-06-30");
  const positionCard = page.locator(".strategy-dimension-grid article").filter({ hasText: "仓位水平" });
  await expect(positionCard).toBeVisible({ timeout: 20_000 });
  await expect(positionCard).toContainText("仓位偏低");
  await expect(
    page.locator(".strategy-dimension-grid article").filter({ hasText: "入场时机" }),
  ).toContainText("样本不足");

  await page.goto(`/strategies/compare?strategy_id=${strategy.strategy_id}`);
  await page.getByRole("combobox", { name: "评估" }).selectOption({ index: 1 });
  await page.getByRole("button", { name: "开始对比" }).click();
  await expect(page.getByRole("region", { name: "口径差异" })).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("region", { name: "对比结论" })).toContainText("存在与声明不一致的规则");
  await expect(page.getByRole("table", { name: "对比明细" })).toContainText("单票权重上限（占总资产）");
});

test("403 文案与空账号空态", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("邮箱").fill("admin@demo.example.com");
  await page.locator('input[type="password"]').fill("1234");
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await expect(page).not.toHaveURL(/\/login/, { timeout: 20_000 });
  await page.goto("/strategies");
  const denied = page.getByRole("alert").first();
  await expect(denied).toBeVisible({ timeout: 20_000 });
  await expect(denied).toContainText("管理员账号不能查看该策略数据。");
  await expect(denied).toContainText("用数据所有者账号访问。");
  await expect(denied).toContainText("ADMIN_CANNOT_READ_TRADES");

  await registerViaUi(page, uniqueEmail());
  await page.goto("/strategies");
  await expect(page.getByRole("region", { name: "空策略" })).toContainText("还没有策略", {
    timeout: 20_000,
  });
  await page.goto("/strategies/profile");
  await expect(page.getByRole("region", { name: "画像空态" })).toContainText("还没有可展示的画像", {
    timeout: 20_000,
  });
});

test("抽取失败：job 错误码映射为 LLM_UNAVAILABLE 人话", async ({ page, request }) => {
  test.skip(process.env.E2E_LLM_DISABLED !== "1", "仅在 LLM_PROVIDER=none 的环境校验失败回显");
  const token = await apiLogin(request);
  const strategy = await seedStrategy(request, token);

  await loginAsSeed(page);
  await page.goto(`/strategies/${strategy.strategy_id}/edit`);
  await expect(page.getByLabel("策略正文 Markdown")).toBeVisible({ timeout: 20_000 });
  await page.getByRole("button", { name: "抽取规则" }).click();
  await expect(page.getByRole("progressbar", { name: "任务进度" })).toBeVisible({
    timeout: 20_000,
  });
  await expect(page.getByText(/任务 job_.*：100% · failed/)).toBeVisible({ timeout: 60_000 });
  const jobProblem = page.locator(".job-progress").getByRole("alert");
  await expect(jobProblem).toContainText("LLM 未启用或暂不可用，本次抽取没有执行。", {
    timeout: 60_000,
  });
  await expect(jobProblem).toContainText("在设置里启用模型供应商，或稍后重试。");
  await expect(jobProblem).toContainText("LLM_UNAVAILABLE");
});

test("空白新建策略返回 201 并进入编辑器", async ({ page }) => {
  await loginAsSeed(page);
  await page.goto("/strategies");
  await page.getByRole("button", { name: "新建策略" }).first().click();
  const dialog = page.getByRole("dialog", { name: "新建策略" });
  await dialog.getByLabel("策略名称").fill(`空白验收 ${Date.now()}`);
  await dialog.getByRole("button", { name: "创建并编辑" }).click();
  await expect(page.getByText("已创建空白策略")).toBeVisible({ timeout: 20_000 });
  await expect(page).toHaveURL(/\/strategies\/[0-9a-f-]+\/edit/, { timeout: 20_000 });
  await expect(page.getByLabel("策略正文 Markdown")).toHaveValue(/# 我的策略/);
});

test("文档保存新版本：当前版本计数归零 + 409 引导 + 规则仅当前版本", async ({ page, request }) => {
  const token = await apiLogin(request);
  const strategy = await seedStrategy(request, token);
  const strategyId = strategy.strategy_id;
  const before = await apiGet<{ current_version_no: number; current_version_id: string }>(
    request,
    token,
    `/strategies/${strategyId}`,
  );
  const nextVersion = before.current_version_no + 1;

  await loginAsSeed(page);
  await page.goto(`/strategies/${strategyId}/edit`);
  const editor = page.getByLabel("策略正文 Markdown");
  await expect(editor).toBeVisible({ timeout: 20_000 });
  const original = await editor.inputValue();
  const changed = original.replace(
    "单票权重（占总资产）≤ 25%（示例/可调）",
    "单票权重（占总资产）≤ 20%（示例/可调）",
  );
  await editor.fill(`${changed}\n\n## 6. 验收追加\n\n- E2E 保存于真实后端（If-Match 乐观锁）。\n`);
  await page.getByLabel("变更说明").fill(`E2E 保存 v${nextVersion}`);
  await page.getByRole("button", { name: "保存新版本" }).click();
  await expect(page.getByText("已保存；如内容有变化会生成新版本")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("region", { name: "文档编辑" })).toContainText(`当前 v${nextVersion}`, {
    timeout: 20_000,
  });

  // 概览：当前版本计数归零 + 409 引导
  await page.goto(`/strategies/${strategyId}`);
  await expect(
    page.getByRole("heading", { name: `规则状态 · 当前版本 v${nextVersion}` }),
  ).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("当前版本还没有规则", { exact: false })).toBeVisible();
  await expect(page.getByText(/当前版本没有已确认规则，发起评估会被后端拒绝/)).toBeVisible();
  const ruleKpis = page.getByRole("region", { name: "规则状态" }).locator(".strategy-kpi strong");
  await expect(ruleKpis.nth(0)).toHaveText("0");

  // 评估：409 STRATEGY_EVAL_NOT_READY + toast
  await page.goto(`/strategies/${strategyId}/evaluations`);
  await page.getByRole("button", { name: "创建评估" }).click();
  await expect(page.getByText("评估未就绪：需要激活策略、至少 1 条已确认规则且资产已构建")).toBeVisible({
    timeout: 20_000,
  });
  await expect(page.getByRole("alert").first()).toContainText("STRATEGY_EVAL_NOT_READY");

  // 新版本补一条规则后，规则页只显示当前版本（按当前版本查询，历史版本规则不算）
  const detailAfter = await apiGet<{ current_version_id: string }>(
    request,
    token,
    `/strategies/${strategyId}`,
  );
  const rulesOnNew = await request.get(
    `${API_BASE}/api/v1/strategies/${strategyId}/rules?version_id=${detailAfter.current_version_id}&limit=200`,
    { headers: { Authorization: `Bearer ${token}` } },
  );
  const newVersionRules = ((await rulesOnNew.json()) as { items: Array<{ rule_type: string }> }).items;
  if (!newVersionRules.some((item) => item.rule_type === "min_cash_ratio")) {
    const created = await request.post(`${API_BASE}/api/v1/strategies/${strategyId}/rules`, {
      headers: {
        Authorization: `Bearer ${token}`,
        "Idempotency-Key": `e2e-v${nextVersion}-${Date.now()}`,
      },
      data: {
        rule_type: "min_cash_ratio",
        threshold: { value: "0.05000000", scale: 8 },
        sample_min: 3,
      },
    });
    expect(created.status()).toBe(201);
    const rule = (await created.json()) as { rule_id: string; rule_version: number };
    await request.post(
      `${API_BASE}/api/v1/strategies/${strategyId}/rules/${rule.rule_id}/confirm`,
      {
        headers: {
          Authorization: `Bearer ${token}`,
          "If-Match": String(rule.rule_version),
          "Idempotency-Key": `e2e-v${nextVersion}-confirm-${Date.now()}`,
        },
      },
    );
  }

  await page.goto(`/strategies/${strategyId}/rules`);
  await expect(page.getByText(`仅当前版本 v${nextVersion}`)).toBeVisible({ timeout: 20_000 });
  await expect(page.locator(".strategy-rule-card")).toHaveCount(1);
  await expect(
    page.locator(".strategy-rule-card").filter({ hasText: "R01 · 单票权重上限（占总资产）" }),
  ).toHaveCount(0);
});

test("superseded 规则只读（隐藏确认/拒绝/编辑）", async ({ page, request }) => {
  const token = await apiLogin(request);
  const suffix = Date.now();
  const created = await request.post(`${API_BASE}/api/v1/strategies`, {
    headers: {
      Authorization: `Bearer ${token}`,
      "Idempotency-Key": `e2e-sup-${suffix}`,
    },
    data: { title: `E2E superseded ${suffix}`, template_code: "low_frequency_v1" },
  });
  expect(created.status()).toBe(201);
  const strategyId = ((await created.json()) as StrategySummary).strategy_id;

  const ruleResponse = await request.post(
    `${API_BASE}/api/v1/strategies/${strategyId}/rules`,
    {
      headers: {
        Authorization: `Bearer ${token}`,
        "Idempotency-Key": `e2e-sup-rule-${suffix}`,
      },
      data: {
        rule_type: "max_single_position_weight",
        threshold: { value: "0.20000000", scale: 8 },
        sample_min: 3,
      },
    },
  );
  const rule = (await ruleResponse.json()) as { rule_id: string; rule_version: number };
  await request.post(`${API_BASE}/api/v1/strategies/${strategyId}/rules/${rule.rule_id}/confirm`, {
    headers: {
      Authorization: `Bearer ${token}`,
      "If-Match": String(rule.rule_version),
      "Idempotency-Key": `e2e-sup-confirm-${suffix}`,
    },
  });

  await loginAsSeed(page);
  await page.goto(`/strategies/${strategyId}/rules`);
  const card = page
    .locator(".strategy-rule-card")
    .filter({ hasText: "R01 · 单票权重上限（占总资产）" })
    .first();
  await expect(card).toContainText("已确认", { timeout: 20_000 });

  // UI 编辑阈值 → 生成新 draft，旧行 superseded
  await card.getByRole("button", { name: "编辑阈值" }).click();
  const dialog = page.getByRole("dialog", { name: "编辑规则阈值" });
  await dialog.getByLabel("阈值").fill("0.15000000");
  await dialog.getByRole("button", { name: "保存新版本" }).click();
  await expect(page.getByText("规则已更新（新版本待确认）")).toBeVisible({ timeout: 20_000 });

  const superseded = page
    .locator(".strategy-rule-card")
    .filter({ hasText: "已替代" })
    .first();
  await expect(superseded).toBeVisible({ timeout: 20_000 });
  await expect(superseded).toContainText("该规则已被同版本重抽取替代，只读");
  await expect(superseded.getByRole("button", { name: "确认", exact: true })).toHaveCount(0);
  await expect(superseded.getByRole("button", { name: "拒绝", exact: true })).toHaveCount(0);
  await expect(superseded.getByRole("button", { name: "编辑阈值" })).toHaveCount(0);
});

test("版本行级 diff（v1 → vN 含增删行）", async ({ page, request }) => {
  const token = await apiLogin(request);
  const strategy = await seedStrategy(request, token);
  const detail = await apiGet<{ current_version_no: number }>(
    request,
    token,
    `/strategies/${strategy.strategy_id}`,
  );
  test.skip(detail.current_version_no < 2, "需要至少 2 个版本（先跑文档保存用例）");

  await loginAsSeed(page);
  await page.goto(`/strategies/${strategy.strategy_id}/versions`);
  await page.getByRole("combobox", { name: "左侧版本" }).selectOption("1");
  await page.getByRole("combobox", { name: "右侧版本" }).selectOption(String(detail.current_version_no));
  const table = page.getByRole("table", { name: "版本并排 diff" });
  await expect(table).toBeVisible({ timeout: 20_000 });
  await expect(table.locator(".strategy-diff-row.is-remove").first()).toBeVisible();
  await expect(table.locator(".strategy-diff-row.is-add").first()).toBeVisible();
  await expect(table).toContainText("单票权重（占总资产）≤ 25%");
  await expect(table).toContainText("单票权重（占总资产）≤ 20%");

  await page.getByRole("button", { name: "渲染预览" }).click();
  await expect(page.locator(".strategy-diff").or(page.getByText("渲染预览").first())).toBeVisible();
});

test("409 规则版本冲突（并发编辑后确认旧版本）", async ({ page, request }) => {
  const token = await apiLogin(request);
  const suffix = Date.now();
  const created = await request.post(`${API_BASE}/api/v1/strategies`, {
    headers: { Authorization: `Bearer ${token}`, "Idempotency-Key": `e2e-409-${suffix}` },
    data: { title: `E2E 409 ${suffix}`, template_code: "low_frequency_v1" },
  });
  const strategyId = ((await created.json()) as StrategySummary).strategy_id;
  const ruleResponse = await request.post(`${API_BASE}/api/v1/strategies/${strategyId}/rules`, {
    headers: { Authorization: `Bearer ${token}`, "Idempotency-Key": `e2e-409-rule-${suffix}` },
    data: {
      rule_type: "max_single_position_weight",
      threshold: { value: "0.20000000", scale: 8 },
      sample_min: 3,
    },
  });
  const rule = (await ruleResponse.json()) as { rule_id: string; rule_version: number };

  await loginAsSeed(page);
  await page.goto(`/strategies/${strategyId}/rules`);
  const card = page
    .locator(".strategy-rule-card")
    .filter({ hasText: "R01 · 单票权重上限（占总资产）" })
    .first();
  await expect(card).toContainText("待确认", { timeout: 20_000 });

  // 模拟另一路并发：直接把 rule_version +1，页面仍持旧 If-Match
  psql(
    `update review.strategy_rule set rule_version = rule_version + 1 where id = '${rule.rule_id}'`,
  );
  await card.getByRole("button", { name: "确认", exact: true }).click();
  await expect(page.getByText("规则已变化，请刷新后重试")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("alert").first()).toContainText("VERSION_CONFLICT");
});
