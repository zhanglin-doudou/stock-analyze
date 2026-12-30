import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import type { Trade } from "@sa/api-client";

const tradeApi = vi.hoisted(() => ({ list: vi.fn() }));

vi.mock("../client", () => ({
  api: {
    trades: {
      list: tradeApi.list,
      patch: vi.fn(),
      remove: vi.fn(),
      restore: vi.fn(),
    },
  },
}));

import { Trades } from "./Trades";

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="location-search">{location.search}</div>;
}

function renderTrades(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Trades />
      <LocationProbe />
    </MemoryRouter>,
  );
}

function searchText(): string {
  return screen.getByTestId("location-search").textContent ?? "";
}

beforeEach(() => {
  tradeApi.list.mockResolvedValue({
    items: [],
    next_cursor: null,
    has_more: false,
    meta: { data_as_of: "2026-11-06" },
    etag: null,
  });
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("Trades · 期间筛选（period 写入 URL）", () => {
  it("URL 带 period 时，页面初次渲染即按该期间（日期范围）请求", async () => {
    renderTrades("/trades?period=2026");

    await waitFor(() => expect(tradeApi.list).toHaveBeenCalledTimes(1));
    expect(tradeApi.list).toHaveBeenCalledWith({
      limit: 50,
      cursor: undefined,
      from: "2026-01-01",
      to: "2026-12-31",
      include_deleted: undefined,
    });
  });

  it("在页面上改期间：URL 更新为 ?period=YYYY，并按新期间重新请求", async () => {
    renderTrades("/trades?period=2026");
    await waitFor(() => expect(tradeApi.list).toHaveBeenCalledTimes(1));

    fireEvent.change(screen.getByLabelText("年份"), { target: { value: "2025" } });

    await waitFor(() => expect(searchText()).toBe("?period=2025"));
    await waitFor(() =>
      expect(tradeApi.list).toHaveBeenLastCalledWith(
        expect.objectContaining({ from: "2025-01-01", to: "2025-12-31" }),
      ),
    );
  });

  it("无 period 时 URL 保持干净，且请求不带日期范围", async () => {
    renderTrades("/trades");
    await waitFor(() => expect(tradeApi.list).toHaveBeenCalled());

    expect(searchText()).toBe("");
    const query = tradeApi.list.mock.calls[0][0] as { from?: string; to?: string };
    expect(query.from).toBeUndefined();
    expect(query.to).toBeUndefined();
  });

  it("非法 period 安全降级为无筛选：不崩、不改写 URL、不发脏参数", async () => {
    renderTrades("/trades?period=abc");

    expect(await screen.findByRole("heading", { name: "交易流水" })).toBeTruthy();
    await waitFor(() => expect(tradeApi.list).toHaveBeenCalled());

    const query = tradeApi.list.mock.calls[0][0] as { from?: string; to?: string };
    expect(query.from).toBeUndefined();
    expect(query.to).toBeUndefined();
    expect(searchText()).toBe("?period=abc");
  });

  it("改期间不丢失其他筛选，且游标回到第一页", async () => {
    tradeApi.list.mockResolvedValue({
      items: [],
      next_cursor: "cursor-2",
      has_more: true,
      meta: { data_as_of: "2026-11-06" },
      etag: null,
    });
    renderTrades("/trades?period=2026");
    await waitFor(() => expect(tradeApi.list).toHaveBeenCalledTimes(1));

    fireEvent.click(screen.getByLabelText("包含已删除"));
    await waitFor(() =>
      expect(tradeApi.list).toHaveBeenLastCalledWith(expect.objectContaining({ include_deleted: true })),
    );

    fireEvent.click(screen.getByRole("button", { name: "下一页" }));
    await waitFor(() =>
      expect(tradeApi.list).toHaveBeenLastCalledWith(expect.objectContaining({ cursor: "cursor-2" })),
    );

    fireEvent.change(screen.getByLabelText("年份"), { target: { value: "2024" } });

    await waitFor(() => expect(searchText()).toBe("?period=2024"));
    await waitFor(() =>
      expect(tradeApi.list).toHaveBeenLastCalledWith(
        expect.objectContaining({
          from: "2024-01-01",
          to: "2024-12-31",
          include_deleted: true,
          cursor: undefined,
        }),
      ),
    );
  });
});

describe("Trades · 分类多选筛选", () => {
  const allExceptSell = "buy,bonus,dividend,rights,interest,fee,transfer,broker_action,other";

  it("默认全选：不带 category 参数，触发按钮显示「全部分类」", async () => {
    renderTrades("/trades");
    await waitFor(() => expect(tradeApi.list).toHaveBeenCalledTimes(1));

    const query = tradeApi.list.mock.calls[0][0] as { category?: string };
    expect(query.category).toBeUndefined();
    expect(screen.getByRole("button", { name: "分类筛选" }).textContent).toContain("全部分类");
  });

  it("取消某个分类后写入 URL 并按剩余分类请求；全选后恢复无筛选", async () => {
    renderTrades("/trades");
    await waitFor(() => expect(tradeApi.list).toHaveBeenCalledTimes(1));

    fireEvent.click(screen.getByRole("button", { name: "分类筛选" }));
    fireEvent.click(await screen.findByRole("checkbox", { name: "卖出" }));

    await waitFor(() => expect(searchText()).toContain("category="));
    expect(new URLSearchParams(searchText()).get("category")).toBe(allExceptSell);
    // URL 即时更新，但请求要等 1s debounce。
    await new Promise((resolve) => setTimeout(resolve, 300));
    expect(tradeApi.list).toHaveBeenCalledTimes(1);
    await waitFor(
      () =>
        expect(tradeApi.list).toHaveBeenLastCalledWith(
          expect.objectContaining({ category: allExceptSell }),
        ),
      { timeout: 2500 },
    );

    fireEvent.click(screen.getByRole("button", { name: "全选" }));
    await waitFor(() => expect(searchText()).not.toContain("category="));
    await waitFor(
      () =>
        expect(tradeApi.list).toHaveBeenLastCalledWith(
          expect.not.objectContaining({ category: expect.anything() }),
        ),
      { timeout: 2500 },
    );
  });

  it("URL 带合法 category 时初次渲染即按多选过滤", async () => {
    renderTrades(`/trades?category=${encodeURIComponent("buy,sell")}`);
    await waitFor(() => expect(tradeApi.list).toHaveBeenCalledTimes(1));
    expect(tradeApi.list).toHaveBeenCalledWith(
      expect.objectContaining({ category: "buy,sell" }),
    );
  });
});

function makeTrade(id: string, tradeDate: string): Trade {
  return {
    trade_id: id,
    trade_date: tradeDate,
    security_code: "600519",
    security_name: "贵州茅台",
    side: "buy",
    category: "buy",
    category_label: "买入",
    quantity: "100.0000",
    price: "1.000000",
    amount: "-6048.00",
    commission: "0.00",
    stamp_tax: "0.00",
    other_fee: "0.00",
    cash_balance: null,
    cash_balance_available: false,
    account_masked: null,
    summary: null,
    summary_code: null,
    dedupe_key: `ddk_${id}`,
    version: 1,
    source: "import",
    batch_id: null,
    note: null,
    deleted_at: null,
    created_at: "2021-07-15T00:00:00Z",
    updated_at: "2021-07-15T00:00:00Z",
    provenance: null,
    reason: null,
  };
}

describe("Trades · 明细类型列", () => {
  it("列表用「明细类型」替代「方向」，直接渲染后端 category_label", async () => {
    tradeApi.list.mockResolvedValue({
      items: [makeTrade("trd_1", "2021-07-15")],
      next_cursor: null,
      has_more: false,
      meta: { data_as_of: "2026-11-06" },
      etag: null,
    });

    renderTrades("/trades");

    expect(await screen.findByText("买入")).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: "明细类型" })).toBeTruthy();
    expect(screen.queryByRole("columnheader", { name: "方向" })).toBeNull();
  });
});

describe("Trades · 追加分页与操作", () => {
  it("点击下一页追加行而不覆盖，操作列无编辑按钮", async () => {
    tradeApi.list
      .mockResolvedValueOnce({
        items: [makeTrade("trd_1", "2026-11-06")],
        next_cursor: "cursor-2",
        has_more: true,
        meta: { data_as_of: "2026-11-06" },
        etag: null,
      })
      .mockResolvedValueOnce({
        items: [makeTrade("trd_2", "2026-11-05")],
        next_cursor: null,
        has_more: false,
        meta: { data_as_of: "2026-11-06" },
        etag: null,
      });

    renderTrades("/trades");
    expect(await screen.findByText("2026-11-06")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "编辑" })).toBeNull();
    expect(screen.getByRole("button", { name: "软删" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "下一页" }));

    expect(await screen.findByText("2026-11-05")).toBeTruthy();
    expect(screen.getByText("2026-11-06")).toBeTruthy();
    expect(tradeApi.list).toHaveBeenLastCalledWith(
      expect.objectContaining({ cursor: "cursor-2" }),
    );
  });

  it("回到顶部仅滚动页面，不重新请求", async () => {
    const scrollSpy = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
    renderTrades("/trades");
    await waitFor(() => expect(tradeApi.list).toHaveBeenCalledTimes(1));

    expect(screen.queryByRole("button", { name: "回到第一页" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "回到顶部" }));

    expect(scrollSpy).toHaveBeenCalledWith({ top: 0, behavior: "smooth" });
    expect(tradeApi.list).toHaveBeenCalledTimes(1);
    scrollSpy.mockRestore();
  });
});
