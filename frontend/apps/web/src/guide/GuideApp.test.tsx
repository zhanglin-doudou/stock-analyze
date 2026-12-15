import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within, act } from "@testing-library/react";
import { GuideApp } from "./GuideApp";
import { clearSession, saveTokens } from "../store/session";

const mocks = vi.hoisted(() => ({
  login: vi.fn(),
  restore: vi.fn(() => Promise.resolve(false)),
}));

vi.mock("../client", () => ({
  api: { auth: { login: mocks.login }, session: { restore: mocks.restore } },
}));

afterEach(() => {
  cleanup();
  clearSession();
  window.localStorage.clear();
  window.history.replaceState({}, "", "/");
  document.documentElement.removeAttribute("data-theme");
});

describe("GuideApp", () => {
  it("展示主链路、账单对比图片与显著的合规声明", () => {
    render(<GuideApp />);

    expect(screen.getByRole("heading", { name: /把券商对账单/ })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "导入账单：一份对账单的解析之旅" })).toBeTruthy();
    expect(screen.getByAltText(/华泰证券对账单原始表格/).getAttribute("src")).toBe("/guide/bill-raw.png");
    expect(screen.getByAltText(/解析后的结构化账本表格/).getAttribute("src")).toBe("/guide/bill-parsed.png");

    const compliance = screen.getByRole("note");
    expect(within(compliance).getByText(/不构成任何投资建议/)).toBeTruthy();
    expect(within(compliance).getByText(/历史业绩不代表未来表现/)).toBeTruthy();
    expect(screen.getByText("本系统不构成任何投资建议。投资有风险，入市需谨慎。")).toBeTruthy();

    const icp = screen.getByRole("link", { name: "蜀ICP备2026075080号-1" });
    expect(icp.getAttribute("href")).toBe("https://beian.miit.gov.cn/");
    expect(icp.getAttribute("target")).toBe("_blank");
  });

  it("未登录时提供登录与注册入口", () => {
    render(<GuideApp />);

    expect(screen.getByRole("link", { name: "登录" }).getAttribute("href")).toBe("/login");
    expect(screen.getByRole("link", { name: "注册" }).getAttribute("href")).toBe("/register");
    expect(screen.queryByRole("link", { name: "返回工作台" })).toBeNull();
  });

  it("登录后返回工作台，并保留安全的来源路径", async () => {
    saveTokens({ access_token: "access-token" });
    window.history.replaceState({}, "", "/guide?next=%2Fassets%3Fperiod%3D2026-01");
    render(<GuideApp />);

    const back = await screen.findByRole("link", { name: "返回工作台" });
    expect(back.getAttribute("href")).toBe("/assets?period=2026-01");
    expect(screen.getByRole("link", { name: "立即导入账单" }).getAttribute("href")).toBe("/import");
  });

  it("拒绝把站外 next 用作返回地址", async () => {
    saveTokens({ access_token: "access-token" });
    window.history.replaceState({}, "", "/guide?next=https%3A%2F%2Fevil.example");
    render(<GuideApp />);

    const back = await screen.findByRole("link", { name: "返回工作台" });
    expect(back.getAttribute("href")).toBe("/");
  });
});

describe("GuideApp · 星星助手介绍", () => {
  it("展示星星助手的能力与合规提示", () => {
    render(<GuideApp />);

    expect(screen.getByRole("heading", { name: "星星助手：直接问你的账单" })).toBeTruthy();
    expect(screen.getByText(/只答你的数据/)).toBeTruthy();
    expect(screen.getByText(/随叫随到/)).toBeTruthy();

    const demo = screen.getByLabelText("星星助手对话示意");
    expect(within(demo).getByText(/不构成投资建议/)).toBeTruthy();
  });
});

describe("GuideApp · 月报与年报介绍", () => {
  it("介绍期间差异、生成步骤、详情与历史深链", () => {
    render(<GuideApp />);

    const section = document.querySelector("#reports");
    expect(section).toBeTruthy();

    expect(screen.getByRole("heading", { name: "月报与年报：把复盘沉淀成一份报告" })).toBeTruthy();
    expect(within(section as HTMLElement).getByRole("heading", { name: "月报" })).toBeTruthy();
    expect(within(section as HTMLElement).getByRole("heading", { name: "年报" })).toBeTruthy();
    expect(within(section as HTMLElement).getByText(/适合每月固定回看一次/)).toBeTruthy();
    expect(within(section as HTMLElement).getByText(/适合年末回顾与来年规划/)).toBeTruthy();

    // 生成入口、期间选择、页面级状态与详情
    expect(within(section as HTMLElement).getByText(/左侧「数据 → 月报」/)).toBeTruthy();
    expect(within(section as HTMLElement).getByText(/年份平铺浏览/)).toBeTruthy();
    expect(within(section as HTMLElement).getByText(/排队中与生成中状态/)).toBeTruthy();
    expect(within(section as HTMLElement).getByText(/生成过程/)).toBeTruthy();

    // 深链与账单覆盖、期间差异说明
    expect(within(section as HTMLElement).getByText(/reportId/)).toBeTruthy();
    const insufficient = within(section as HTMLElement).getByText("账单没覆盖本期").closest("tr");
    expect(insufficient?.textContent).toContain("先导入对应期间的账单");
    const annualVsMonthly = within(section as HTMLElement).getByText("年报与月报的期间").closest("tr");
    expect(annualVsMonthly?.textContent).toContain("1 月至 12 月");
  });

  it("顶部导航与页脚提供报告锚点", () => {
    render(<GuideApp />);

    const nav = screen.getByRole("navigation", { name: "页面导航" });
    expect(within(nav).getByRole("link", { name: "报告" }).getAttribute("href")).toBe("#reports");

    const footer = document.querySelector(".guide-footer") as HTMLElement;
    expect(within(footer).getByRole("link", { name: "月报·年报" }).getAttribute("href")).toBe("#reports");
  });
});

describe("GuideApp · 看板截图轮播", () => {
  it("默认展示第 1 张，左右按钮可无限循环切换", () => {
    render(<GuideApp />);
    const board = screen.getByLabelText("看板截图");

    expect(screen.getByAltText("看板界面截图 1").getAttribute("src")).toBe("/guide/dashboard-1.png");

    fireEvent.click(within(board).getByRole("button", { name: "下一张截图" }));
    expect(screen.getByAltText("看板界面截图 2").getAttribute("src")).toBe("/guide/dashboard-2.png");

    fireEvent.click(within(board).getByRole("button", { name: "上一张截图" }));
    expect(screen.getByAltText("看板界面截图 1").getAttribute("src")).toBe("/guide/dashboard-1.png");

    // 第 1 张继续向前应循环到最后一张
    fireEvent.click(within(board).getByRole("button", { name: "上一张截图" }));
    expect(screen.getByAltText("看板界面截图 4").getAttribute("src")).toBe("/guide/dashboard-4.png");
  });

  it("点击圆点直接切到指定截图", () => {
    render(<GuideApp />);
    const board = screen.getByLabelText("看板截图");

    fireEvent.click(within(board).getByRole("button", { name: "第 3 张截图" }));
    expect(screen.getByAltText("看板界面截图 3").getAttribute("src")).toBe("/guide/dashboard-3.png");
  });

  it("单张截图的模块不显示切换按钮", () => {
    render(<GuideApp />);
    const round = screen.getByLabelText("回合截图");

    expect(within(round).queryByRole("button")).toBeNull();
    expect(within(round).getByAltText("回合分析界面截图").getAttribute("src")).toBe("/guide/round.png");
  });

  it("鼠标悬停 1 秒后才弹出放大预览，移出立即收起", () => {
    vi.useFakeTimers();
    try {
      render(<GuideApp />);
      const viewport = screen.getByLabelText("看板截图").querySelector(".guide-carousel-viewport") as Element;

      fireEvent.mouseEnter(viewport);
      // 延迟未满时不显示，避免快速划过反复闪出
      expect(document.querySelector(".guide-carousel-zoom")).toBeNull();

      act(() => {
        vi.advanceTimersByTime(1000);
      });
      const zoom = document.querySelector(".guide-carousel-zoom");
      expect(zoom).toBeTruthy();
      expect(zoom?.querySelector("img")?.getAttribute("src")).toBe("/guide/dashboard-1.png");

      fireEvent.mouseLeave(viewport);
      expect(document.querySelector(".guide-carousel-zoom")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("GuideApp · demo 一键体验", () => {
  it("未登录时在「免费注册开始」下一行提供「用demo账号体验」，点击立即以 demo 账号登录", async () => {
    mocks.login.mockResolvedValue({ access_token: "demo-access", token_type: "Bearer", expires_in: 900 });
    const assign = vi.fn();
    const originalLocation = window.location;
    Object.defineProperty(window, "location", {
      value: { ...window.location, assign },
      writable: true,
      configurable: true,
    });
    try {
      render(<GuideApp />);
      fireEvent.click(screen.getByRole("button", { name: "用demo账号体验" }));
      // 测试环境等价 dev：一键体验走本地 seed 账号（线上构建才用 xingst01@demo.com）。
      await waitFor(() =>
        expect(mocks.login).toHaveBeenCalledWith({
          email: "1234@dev.com",
          password: "1234",
        }),
      );
      // access 只存内存，不再落 localStorage；refresh 由 HttpOnly cookie 承载。
      expect(window.localStorage.getItem("sa.access_token")).toBeNull();
      expect(assign).toHaveBeenCalledWith("/");
    } finally {
      Object.defineProperty(window, "location", {
        value: originalLocation,
        writable: true,
        configurable: true,
      });
    }
  });

  it("登录失败就地提示且不跳转", async () => {
    mocks.login.mockRejectedValue(new Error("boom"));
    render(<GuideApp />);

    fireEvent.click(screen.getByRole("button", { name: "用demo账号体验" }));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByRole("button", { name: "用demo账号体验" })).toBeTruthy();
  });

  it("登录后不再显示 demo 入口", async () => {
    saveTokens({ access_token: "access-token" });
    render(<GuideApp />);

    await screen.findByRole("link", { name: "返回工作台" });
    expect(screen.queryByRole("button", { name: "用demo账号体验" })).toBeNull();
  });
});
