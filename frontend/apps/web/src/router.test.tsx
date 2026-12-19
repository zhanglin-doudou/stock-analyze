import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useRoutes } from "react-router-dom";
import { Layout, RequireAuth, appRoutes } from "./router";
import { pageMeta } from "./layout/navigation";
import { clearSession, saveTokens } from "./store/session";

/** 用同一份路由表在 MemoryRouter 下渲染（见下方 jsdom/AbortSignal 说明）。 */
function AppRoutes() {
  return useRoutes(appRoutes);
}

function LoginProbe() {
  const location = useLocation();
  return (
    <>
      <div>登录页占位</div>
      <div data-testid="login-search">{location.search}</div>
    </>
  );
}

afterEach(() => {
  cleanup();
  clearSession();
});

describe("router / Layout（FT-09 导航与登录保护）", () => {
  it("外壳渲染子路由，侧栏一级分组可展开到「看板」", () => {
    render(
      <MemoryRouter initialEntries={["/assets"]}>
        <Routes>
          <Route element={<Layout />}>
            <Route path="/assets" element={<div>资产页占位</div>} />
          </Route>
        </Routes>
      </MemoryRouter>,
    );

    const link = screen.getByRole("link", { name: "资产" });
    expect(link.getAttribute("href")).toBe("/assets");
    expect(link.getAttribute("aria-current")).toBe("page");
    expect(screen.getByText("资产页占位")).toBeTruthy();
    expect(within(screen.getByRole("navigation", { name: "主导航" })).getByRole("group", { name: "数据" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "核心" }));
    expect(screen.getByRole("link", { name: "看板" }).getAttribute("href")).toBe("/dashboard");
  });

  it("/rounds-insights 命中一级路由", async () => {
    saveTokens({ access_token: "access-token" });
    // 页面挂载后会把默认期间写回 `?period=`（replace 导航）。数据路由在 jsdom 下会
    // 用 jsdom 的 AbortSignal 构造 node 的 Request 而抛未处理拒绝，这里用 MemoryRouter
    // 渲染同一份 appRoutes，路由表与导航高亮的断言等价。
    render(
      <MemoryRouter initialEntries={["/rounds-insights"]}>
        <AppRoutes />
      </MemoryRouter>,
    );

    // 页面是 lazy chunk：首次动态 import 在 jsdom + 冷缓存下可能超过 findBy 默认 1s。
    expect(await screen.findByRole("heading", { name: "回合洞察" }, { timeout: 5000 })).toBeTruthy();
    // 面包屑/标题不能被“回合详情”前缀规则误伤。
    expect(pageMeta("/rounds-insights").title).toBe("回合洞察");
    // 菜单激活：回合洞察命中自身，不把「回合」也高亮。
    expect(screen.getByRole("link", { name: "回合洞察" }).getAttribute("aria-current")).toBe("page");
    fireEvent.click(screen.getByRole("button", { name: "分析" }));
    expect(screen.getByRole("link", { name: "回合" }).getAttribute("aria-current")).toBeNull();
  });

  it("/chat 命中星星助手预留页，/chat/history 仍保留", async () => {
    saveTokens({ access_token: "access-token" });
    render(
      <MemoryRouter initialEntries={["/chat"]}>
        <AppRoutes />
      </MemoryRouter>,
    );

    expect(await screen.findByTestId("chat-reserved", {}, { timeout: 5000 })).toBeTruthy();
    expect(screen.getByRole("link", { name: "查看问答历史" }).getAttribute("href")).toBe(
      "/chat/history",
    );
    // 面包屑：/chat 是一级页，只有根 + 当前页，且不显示返回按钮。
    expect(pageMeta("/chat").breadcrumb.map((crumb) => crumb.label)).toEqual([
      "交易复盘",
      "星星助手",
    ]);
    expect(screen.queryByRole("link", { name: /返回/ })).toBeNull();
  });

  it("未登录访问根路径时整页跳转独立引导页", () => {
    clearSession();
    const originalLocation = window.location;
    const replace = vi.fn();
    Object.defineProperty(window, "location", { configurable: true, value: { replace } });

    try {
      render(
        <MemoryRouter initialEntries={["/"]}>
          <Routes>
            <Route
              path="/"
              element={
                <RequireAuth>
                  <div>受保护的工作台</div>
                </RequireAuth>
              }
            />
            <Route path="/login" element={<LoginProbe />} />
          </Routes>
        </MemoryRouter>,
      );

      expect(replace).toHaveBeenCalledWith("/guide");
      expect(screen.queryByText("受保护的工作台")).toBeNull();
      expect(screen.queryByText("登录页占位")).toBeNull();
    } finally {
      Object.defineProperty(window, "location", { configurable: true, value: originalLocation });
    }
  });

  it("未登录访问 /assets 跳转登录页并保留 next", () => {
    clearSession();
    render(
      <MemoryRouter initialEntries={["/assets?period=2026-01"]}>
        <Routes>
          <Route
            path="/assets"
            element={
              <RequireAuth>
                <div>受保护的资产页</div>
              </RequireAuth>
            }
          />
          <Route path="/login" element={<LoginProbe />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(screen.getByText("登录页占位")).toBeTruthy();
    expect(screen.getByTestId("login-search").textContent).toBe("?next=%2Fassets%3Fperiod%3D2026-01");
    expect(screen.queryByText("受保护的资产页")).toBeNull();
  });

  it("已登录时 RequireAuth 放行", () => {
    saveTokens({ access_token: "access-token" });
    render(
      <MemoryRouter initialEntries={["/assets"]}>
        <Routes>
          <Route
            path="/assets"
            element={
              <RequireAuth>
                <div>受保护的资产页</div>
              </RequireAuth>
            }
          />
          <Route path="/login" element={<div>登录页占位</div>} />
        </Routes>
      </MemoryRouter>,
    );

    expect(screen.getByText("受保护的资产页")).toBeTruthy();
  });
});
