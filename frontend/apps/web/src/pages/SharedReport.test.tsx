import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import type { SharedReportOut } from "@sa/api-client";
import { appRoutes } from "../router";
import { api } from "../client";

import { APP_SLOGAN } from "../components/SharedFooter";

vi.mock("../client", () => ({
  api: {
    shares: {
      getAnonymous: vi.fn(),
    },
  },
}));

const getAnonymous = vi.mocked(api.shares.getAnonymous);

const SHARED: SharedReportOut = {
  report: {
    type: "monthly",
    period: "2026-05",
    data_as_of: "2026-05-29",
    generated_at: "2026-06-01T08:00:00Z",
  },
  content: "## 本月概览\n\n本期**收益平稳**，详见表格。",
  expires_at: null,
};

function renderShare(token = "shr_token_123") {
  const router = createMemoryRouter(appRoutes, { initialEntries: [`/s/${token}`] });
  return render(<RouterProvider router={router} />);
}

beforeEach(() => {
  getAnonymous.mockResolvedValue(SHARED);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  document.head.querySelector('meta[name="robots"]')?.remove();
});

describe("公开报告分享页 /s/:token", () => {
  it("匿名可读：展示期间、生成时间、数据截至与 Markdown 正文，不跳登录", async () => {
    renderShare();

    expect(await screen.findByRole("heading", { name: "2026-05 月报" })).toBeTruthy();
    expect(screen.getByText("收益平稳")).toBeTruthy();
    expect(screen.getByText(/生成于 2026-06-01/)).toBeTruthy();
    expect(screen.getByText(/数据截至 2026-05-29/)).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "登录" })).toBeNull();
    expect(screen.getByRole("link", { name: "交易复盘首页" }).getAttribute("href")).toBe("/");
    expect(screen.getByRole("link", { name: "使用引导" }).getAttribute("href")).toBe("/guide");
    expect(getAnonymous).toHaveBeenCalledWith("shr_token_123");
    expect(document.head.querySelector('meta[name="robots"]')?.getAttribute("content")).toBe(
      "noindex, nofollow, noarchive",
    );
    expect(screen.getByText(APP_SLOGAN)).toBeTruthy();
    expect(screen.getByRole("link", { name: "应用地址" }).getAttribute("href")).toBe(
      window.location.origin,
    );
    expect(screen.queryByRole("button", { name: "保存图片分享" })).toBeNull();
  });

  it("410 SHARE_EXPIRED：展示友好失效页与 Guide CTA", async () => {
    getAnonymous.mockRejectedValue({
      type: "about:blank",
      title: "Gone",
      status: 410,
      detail: "share revoked",
      code: "SHARE_EXPIRED",
      user_message: "分享链接已失效。",
      what_to_do: "向分享者索取新链接。",
      retryable: false,
      request_id: "req_410",
    });

    renderShare();

    expect(await screen.findByRole("heading", { name: "这个分享链接已失效" })).toBeTruthy();
    expect(screen.getByText("可能已被分享者撤销，或链接已过期。")).toBeTruthy();
    expect(screen.getByRole("link", { name: "了解交易复盘" }).getAttribute("href")).toBe("/guide");
    expect(screen.queryByRole("button", { name: "重试" })).toBeNull();
  });

  it("404：同形态失效页，不区分不存在原因", async () => {
    getAnonymous.mockRejectedValue({
      type: "about:blank",
      title: "Not Found",
      status: 404,
      detail: "share not found",
      code: "NOT_FOUND",
      user_message: "分享链接不存在。",
      what_to_do: "确认链接完整。",
      retryable: false,
      request_id: "req_404",
    });

    renderShare();

    expect(await screen.findByRole("heading", { name: "链接不存在或已失效" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "了解交易复盘" }).getAttribute("href")).toBe("/guide");
    expect(screen.queryByRole("button", { name: "重试" })).toBeNull();
  });
});
