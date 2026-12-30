import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { Job, JobAccepted, JobPage, Round, RoundPage } from "@sa/api-client";
import { Rounds } from "./Rounds";
import { api } from "../client";

vi.mock("../client", () => ({
  api: {
    rounds: {
      list: vi.fn(),
      get: vi.fn(),
      fills: vi.fn(),
      rebuild: vi.fn(),
    },
    jobs: {
      list: vi.fn(),
      get: vi.fn(),
    },
  },
}));

const listRounds = vi.mocked(api.rounds.list);
const rebuild = vi.mocked(api.rounds.rebuild);
const listJobs = vi.mocked(api.jobs.list);
const getJob = vi.mocked(api.jobs.get);

function makeRound(overrides: Partial<Round> = {}): Round {
  return {
    round_id: "rnd_1",
    security_code: "600519",
    security_name: "贵州茅台",
    status: "closed",
    open_date: "2026-06-02",
    close_date: "2026-06-20",
    quantity: "150",
    cost: "1600.00",
    proceeds: "2250.00",
    dividend: "0.00",
    pnl: "650.00",
    return_rate: "0.40625000",
    holding_days: 14,
    open_trade_id: "trd_buy_1",
    close_trade_id: "trd_sell_1",
    data_error: false,
    oversell_quantity: "0",
    fills_count: 2,
    rebuilt_at: "2026-06-20T08:00:00Z",
    ...overrides,
  };
}

function makePage(items: Round[]): RoundPage {
  return { items, next_cursor: null, has_more: false };
}

function emptyJobs(): JobPage {
  return { items: [], next_cursor: null, backlog: {} };
}

function makeJob(overrides: Partial<Job> = {}): Job {
  return {
    job_id: "job_rebuild",
    type: "rebuild_rounds",
    status: "succeeded",
    progress: 100,
    stage: "done",
    message: null,
    result_ref: null,
    error: null,
    attempt: 1,
    max_attempts: 3,
    available_at: "2026-06-20T08:00:00Z",
    heartbeat_at: null,
    created_at: "2026-06-20T08:00:00Z",
    started_at: "2026-06-20T08:00:01Z",
    finished_at: "2026-06-20T08:00:05Z",
    ...overrides,
  };
}

function renderPage(): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={["/rounds"]}>
      <Rounds />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  // 页面会额外拉一次「超卖回合」：默认无超卖，避免与主列表内容重复。
  listRounds.mockImplementation(async (params) =>
    params?.status === "oversell" ? makePage([]) : makePage([makeRound()]),
  );
  listJobs.mockResolvedValue(emptyJobs());
  rebuild.mockResolvedValue({
    job_id: "job_rebuild",
    type: "rebuild_rounds",
    status: "pending",
    links: { self: "/api/v1/jobs/job_rebuild", events: "/api/v1/jobs/job_rebuild/events" },
  } satisfies JobAccepted);
  getJob.mockResolvedValue(makeJob());
});

afterEach(cleanup);

describe("Rounds 回合列表页", () => {
  it("展示回合：代码/状态/盈亏与详情入口", async () => {
    renderPage();

    expect(await screen.findByText("600519 贵州茅台")).toBeTruthy();
    // 状态既出现在筛选下拉，也出现在行内徽标。
    expect(screen.getAllByText("已平仓").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("650.00")).toBeTruthy();
    expect(screen.getByText("150")).toBeTruthy();
    expect(screen.getByText("1600.00")).toBeTruthy();
    expect(screen.getByText("2")).toBeTruthy();

    const detail = screen.getByRole("link", { name: "详情" });
    expect(detail.getAttribute("href")).toBe("/rounds/rnd_1");
    expect(screen.queryByText(/没有数据？/)).toBeNull();
  });

  it("超卖回合单独成区块展示在回合列表之上，并预留人工修订说明", async () => {
    const oversell = makeRound({
      round_id: "rnd_os",
      security_code: "300496",
      security_name: "中科创达",
      status: "oversell",
      pnl: "0.00",
    });
    listRounds.mockImplementation(async (params) =>
      params?.status === "oversell" ? makePage([oversell]) : makePage([makeRound()]),
    );
    renderPage();

    const section = await screen.findByRole("region", { name: "超卖回合" });
    expect(section.textContent).toContain("300496 中科创达");
    expect(section.textContent).toContain("超卖成本补录");
    // 主列表仍只展示正常回合。
    expect(screen.getByText("600519 贵州茅台")).toBeTruthy();
    expect(listRounds).toHaveBeenCalledWith(expect.objectContaining({ status: "oversell" }));
  });

  it("无回合时提示「导入账单后自动建立」并给出导入入口", async () => {
    listRounds.mockResolvedValue(makePage([]));
    renderPage();

    expect(await screen.findByText(/导入账单后系统会自动按 FIFO 建立回合/)).toBeTruthy();
    expect(screen.getByText(/没有数据？/)).toBeTruthy();
    const importLinks = screen.getAllByRole("link", { name: "导入账单" });
    expect(importLinks.length).toBeGreaterThan(0);
    expect(importLinks[0].getAttribute("href")).toBe("/import");
  });

  it("按证券代码查询时把过滤条件传给 API", async () => {
    renderPage();
    await screen.findByText("600519 贵州茅台");

    fireEvent.change(screen.getByPlaceholderText("如 600519"), { target: { value: "000001" } });
    fireEvent.click(screen.getByRole("button", { name: "查询" }));

    await waitFor(() =>
      expect(listRounds).toHaveBeenCalledWith(expect.objectContaining({ security_code: "000001" })),
    );
  });

  it("「重建回合」提交异步任务并轮询到成功后刷新列表", async () => {
    renderPage();
    await screen.findByText("600519 贵州茅台");

    fireEvent.click(screen.getByRole("button", { name: "重建回合" }));

    await waitFor(() => expect(rebuild).toHaveBeenCalledTimes(1));
    expect(rebuild.mock.calls[0][0]).toEqual({ scope: "full" });
    expect(rebuild.mock.calls[0][1]).toBeTruthy();

    expect(await screen.findByText(/回合已重建完成/)).toBeTruthy();
    await waitFor(() => expect(listRounds.mock.calls.length).toBeGreaterThanOrEqual(2));
  });

  it("点击下一页追加回合行而不覆盖，回到顶部仅滚动不重新请求", async () => {
    const scrollSpy = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
    listRounds.mockImplementation(async (params) => {
      if (params?.status === "oversell") return makePage([]);
      if (params?.cursor === "cursor-2") {
        return makePage([
          makeRound({
            round_id: "rnd_2",
            security_code: "000001",
            security_name: "平安银行",
          }),
        ]);
      }
      return { items: [makeRound()], next_cursor: "cursor-2", has_more: true };
    });
    renderPage();
    await screen.findByText("600519 贵州茅台");

    fireEvent.click(screen.getByRole("button", { name: "下一页" }));

    expect(await screen.findByText("000001 平安银行")).toBeTruthy();
    expect(screen.getByText("600519 贵州茅台")).toBeTruthy();
    expect(listRounds).toHaveBeenCalledWith(expect.objectContaining({ cursor: "cursor-2" }));

    const callsBefore = listRounds.mock.calls.length;
    expect(screen.queryByRole("button", { name: "回到第一页" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "回到顶部" }));

    expect(scrollSpy).toHaveBeenCalledWith({ top: 0, behavior: "smooth" });
    expect(listRounds.mock.calls.length).toBe(callsBefore);
    scrollSpy.mockRestore();
  });
});
