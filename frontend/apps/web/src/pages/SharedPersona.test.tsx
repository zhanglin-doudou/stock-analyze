import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useRoutes } from "react-router-dom";
import type { SharedPersonaOut } from "@sa/api-client";
import { appRoutes } from "../router";
import { api } from "../client";
import { clearSession } from "../store/session";
import { APP_SLOGAN } from "../components/SharedFooter";

vi.mock("../client", () => ({
  api: {
    personaShares: {
      getAnonymous: vi.fn(),
    },
    shares: {
      getAnonymous: vi.fn(),
    },
  },
}));

const getAnonymous = vi.mocked(api.personaShares.getAnonymous);

const SNAPSHOT: SharedPersonaOut["snapshot"] = {
  persona_id: "p_share_1",
  period_start: "2026-01-01",
  period_end: "2026-06-30",
  status: "partial",
  engine_version: "persona_engine@1.2.0",
  features_version: "features@1.1",
  inputs_hash: "0".repeat(64),
  sample: {
    period_kind: "half",
    days: 60,
    entries: 12,
    exits: 10,
    rounds: 10,
    flags: 4,
    rule_measurable: 1,
    rule_data_coverage: 55,
  },
  dimensions: [
    {
      dimension: "position_level",
      label: "仓位水平",
      status: "ok",
      sample: { n: 60, min: 40 },
      main_tag: {
        code: "position_mid",
        dimension: "position_level",
        label: "仓位适中",
        definition: "仓位定义",
        negativity: 0.5,
      },
      aux_tags: [],
      evidence: { avg_position_ratio_units: 60_000_000, scale: 8 },
    },
    {
      dimension: "rule_consistency",
      label: "知行一致度",
      status: "insufficient",
      sample: { n: 2, min: 3 },
      main_tag: null,
      aux_tags: [],
      evidence: {},
    },
  ],
  tags: [],
  missing: [{ code: "PERSONA_NO_EVAL_RUN", dimension: null }],
  computed_at: "2026-12-28T08:00:00+08:00",
};

const SHARED_OK: SharedPersonaOut = {
  snapshot: SNAPSHOT,
  comment: {
    status: "ok",
    text: "本期仓位适中，知行一致度样本不足。",
    reason_code: null,
    generated_at: "2026-12-28T08:00:00+08:00",
  },
};

function AppRoutes() {
  return useRoutes(appRoutes);
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <AppRoutes />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  clearSession();
  getAnonymous.mockResolvedValue(SHARED_OK);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.restoreAllMocks();
  document.head.querySelector('meta[name="robots"]')?.remove();
});

describe("公开人物画像分享页 /s?token=...&type=persona", () => {
  it("匿名只读：仅展示总体概览与数据源证据，无登录/写操作/对比历史", async () => {
    renderAt("/s?token=shr_persona_123&type=persona");

    expect(await screen.findByRole("heading", { name: "总体概览" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "数据源与证据" })).toBeTruthy();
    expect(screen.getByText(/本期仓位适中，知行一致度样本不足/)).toBeTruthy();
    expect(screen.getAllByText("仓位适中").length).toBeGreaterThan(0);
    expect(getAnonymous).toHaveBeenCalledWith("shr_persona_123");
    // 仅两个模块；不展示对比、历史、编辑/生成/调整策略等入口
    expect(screen.queryByRole("heading", { name: "与上期对比" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "历史年度卡片" })).toBeNull();
    expect(screen.queryByRole("button", { name: "生成短评" })).toBeNull();
    expect(screen.queryByRole("button", { name: "重试生成短评" })).toBeNull();
    expect(screen.queryByRole("link", { name: "调整认知策略" })).toBeNull();
    expect(screen.queryByRole("button", { name: "编辑提示词" })).toBeNull();
    expect(screen.queryByText("登录")).toBeNull();
    expect(document.title).toBe("人物画像分享 · 交易复盘");
    expect(document.head.querySelector('meta[name="robots"]')?.getAttribute("content")).toBe(
      "noindex, nofollow, noarchive",
    );
    // 分享页页脚：应用地址 + 宣传语
    expect(screen.getByText(APP_SLOGAN)).toBeTruthy();
    const appLink = screen.getByRole("link", { name: "应用地址" });
    expect(appLink.getAttribute("href")).toBe(window.location.origin);
    expect(appLink.textContent).toBe(window.location.origin);
    expect(screen.queryByRole("button", { name: "保存图片分享" })).toBeNull();
  });

  it("readOnly：非 ok 短评不展示短评块，也不展示生成按钮", async () => {
    getAnonymous.mockResolvedValue({
      snapshot: SNAPSHOT,
      comment: { status: "unavailable", text: null, reason_code: "LLM_RATE_LIMITED", generated_at: null },
    });
    renderAt("/s?token=shr_persona_123&type=persona");

    expect(await screen.findByRole("heading", { name: "总体概览" })).toBeTruthy();
    expect(screen.queryByTestId("persona-comment")).toBeNull();
    expect(screen.queryByRole("button", { name: "重试生成短评" })).toBeNull();
  });

  it.each([
    ["404", { status: 404, code: "NOT_FOUND" }],
    ["410", { status: 410, code: "SHARE_EXPIRED" }],
  ])("%s 撤销/未开启：前端跳转 /404 且不保留分享内容", async (_label, problem) => {
    getAnonymous.mockRejectedValue({
      type: "about:blank",
      title: "Gone",
      detail: "share gone",
      user_message: "分享链接已失效。",
      what_to_do: "向分享者索取新链接。",
      retryable: false,
      request_id: "req_share",
      ...problem,
    });
    renderAt("/s?token=shr_persona_123&type=persona");

    expect(await screen.findByRole("heading", { name: "页面不存在" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "总体概览" })).toBeNull();
    expect(document.title).toBe("页面不存在 · 交易复盘");
  });

  it("缺少 token 或 type 不符直接进入 /404", async () => {
    renderAt("/s?token=&type=persona");
    expect(await screen.findByRole("heading", { name: "页面不存在" })).toBeTruthy();
    expect(getAnonymous).not.toHaveBeenCalled();

    cleanup();
    renderAt("/s?token=shr_persona_123&type=report");
    expect(await screen.findByRole("heading", { name: "页面不存在" })).toBeTruthy();
    expect(getAnonymous).not.toHaveBeenCalled();
  });

  it("5xx/网络错误展示可重试错误态，不跳登录或 404；重试成功后展示内容", async () => {
    getAnonymous.mockRejectedValueOnce({
      type: "about:blank",
      title: "Server error",
      status: 500,
      code: "INTERNAL_ERROR",
      user_message: "服务暂时不可用，请稍后重试。",
      what_to_do: "稍后重试。",
      retryable: true,
      request_id: "req_500",
    });
    renderAt("/s?token=shr_persona_123&type=persona");

    expect(await screen.findByRole("heading", { name: "分享内容加载失败" })).toBeTruthy();
    expect(screen.getByText("服务暂时不可用，请稍后重试。")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    await waitFor(() => expect(getAnonymous).toHaveBeenCalledTimes(2));
    expect(await screen.findByRole("heading", { name: "总体概览" })).toBeTruthy();
  });
});
