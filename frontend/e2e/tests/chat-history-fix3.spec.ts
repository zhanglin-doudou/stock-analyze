import { expect, test } from "@playwright/test";

import { loginAsSeed } from "./helpers";

/**
 * fix3：问答历史渲染复验（真实后端）。
 *   - 预览与详情都不出现 `[[`：已知引用渲染为上标，未知标记直接移除
 *   - 查询错误与空态互斥（错误时不显示「还没有问答记录」）
 *
 * 数据前置：seed-full 的会话中存在一条 assistant 消息，正文含 `[[1]]` 与 `[[unknown]]`，
 * `content_json.citations` 含 1 条引用（prep_strategy.py 注入）。
 * 运行：E2E_BROWSER_CHANNEL=chrome npx playwright test tests/chat-history-fix3.spec.ts
 */
const API_BASE = process.env.E2E_API_URL ?? "http://127.0.0.1:8000";

test.describe.configure({ mode: "serial" });

test("问答历史：引用上标化、无 `[[` 泄漏，错误与空态互斥", async ({ page }) => {
  await loginAsSeed(page);
  await page.goto("/chat/history");
  await expect(page.getByLabel("问答轮次")).toBeVisible({ timeout: 20_000 });

  // 预览：无 `[[` 残留
  const preview = page.locator(".chat-turn-preview").first();
  await expect(preview).toBeVisible();
  await expect(preview).not.toContainText("[[");
  await expect(preview).toContainText("85%");

  // 详情：已知引用变上标，未知标记被移除
  await page.locator(".chat-turn-button").first().click();
  const detail = page.locator(".chat-detail-answer");
  await expect(detail).toBeVisible();
  await expect(detail).not.toContainText("[[");
  await expect(detail).not.toContainText("unknown");
  await expect(detail).toContainText("另有未登记标记");
  const marker = detail.locator("sup.chat-cite-marker");
  await expect(marker).toHaveCount(1);
  await expect(marker).toHaveAttribute("title", /单票权重/);
  await expect(page.getByText("数据来源（1）")).toBeVisible();

  // 错误与空态互斥：接口 500 时只出错误，不出空态文案
  await page.route("**/api/v1/chat/conversation**", (route) =>
    route.fulfill({
      status: 500,
      contentType: "application/problem+json",
      body: JSON.stringify({
        type: "about:blank",
        title: "服务暂时不可用",
        status: 500,
        code: "INTERNAL_ERROR",
        user_message: "服务暂时不可用，请稍后重试",
        what_to_do: "稍后刷新重试",
        retryable: true,
        request_id: "e2e",
      }),
    }),
  );
  await page.reload();
  await expect(page.getByRole("alert")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("还没有问答记录")).toHaveCount(0);
  await expect(page.locator(".chat-history-empty")).toHaveCount(0);
});
