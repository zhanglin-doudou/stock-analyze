import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { StrictMode } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import {
  ApiProblemError,
  type AssetBuildAccepted,
  type AssetBuildState,
  type AssetPage,
  type AssetPoint,
  type Job,
  type JobEvent,
  type JobPage,
  type OversellRevisionOut,
  type Problem,
  type Round,
  type TradePage,
} from "@sa/api-client";
import { Assets } from "./Assets";
import assetsSource from "./Assets.tsx?raw";
import { resetAutoBuildGuard } from "../lib/useStaleAssetBuild";
import { api } from "../client";

vi.mock("../client", () => ({
  api: {
    assets: {
      list: vi.fn(),
      build: vi.fn(),
    },
    jobs: {
      list: vi.fn(),
      get: vi.fn(),
      events: vi.fn(),
    },
    rounds: {
      list: vi.fn(),
    },
    trades: {
      list: vi.fn(),
      oversellRevision: vi.fn(),
      putOversellRevision: vi.fn(),
      deleteOversellRevision: vi.fn(),
    },
  },
}));

const listAssets = vi.mocked(api.assets.list);
const buildAssets = vi.mocked(api.assets.build);
const listJobs = vi.mocked(api.jobs.list);
const getJob = vi.mocked(api.jobs.get);
const jobEvents = vi.mocked(api.jobs.events);
const listRounds = vi.mocked(api.rounds.list);
const getRevision = vi.mocked(api.trades.oversellRevision);
const listTrades = vi.mocked(api.trades.list);

function makeBuild(overrides: Partial<AssetBuildState> = {}): AssetBuildState {
  return {
    state: "current",
    last_status: "ok",
    last_built_at: "2026-09-30T08:00:00Z",
    last_built_through: "2026-09-30",
    last_mode: "incremental",
    last_rebuild_from: "2026-08-17",
    last_rows_written: 45,
    rows_count: 125,
    assumption: "back_solved",
    status_reason: null,
    has_new_market_data: false,
    definition_version: "1.1",
    ...overrides,
  };
}

function makePoint(overrides: Partial<AssetPoint> = {}): AssetPoint {
  return {
    date: "2026-06-30",
    cash: "-70000.00",
    market_value: "170620.00",
    total_assets: "100620.00",
    holding_cost: "170000.00",
    unrealized_pnl: "620.00",
    holding_count: 1,
    cashflow: "0.00",
    prev_total_assets: "100000.00",
    daily_pnl: "620.00",
    daily_return: "0.00620000",
    daily_return_pct: "0.62%",
    status: "ok",
    status_reason: null,
    ...overrides,
  };
}

function makePage(overrides: Partial<AssetPage> = {}): AssetPage {
  return {
    items: [makePoint()],
    next_cursor: null,
    has_more: false,
    build: makeBuild(),
    definition_version: "1.1",
    data_as_of: "2026-09-30",
    ...overrides,
  };
}

/** 未构建（build.state=missing）：除 state/rows_count/last_mode/has_new_market_data/definition_version 外全 null。 */
function missingPage(items: AssetPoint[] = []): AssetPage {
  return {
    items,
    next_cursor: null,
    has_more: false,
    build: {
      state: "missing",
      last_status: null,
      last_built_at: null,
      last_built_through: null,
      last_mode: null,
      last_rebuild_from: null,
      last_rows_written: 0,
      rows_count: 0,
      assumption: null,
      status_reason: null,
      has_new_market_data: false,
      definition_version: "1.1",
    },
    definition_version: "1.1",
    data_as_of: null,
  };
}

function blockedPage(reason = "缺少期初资产锚点（无现金余额行）"): AssetPage {
  return makePage({
    items: [],
    data_as_of: null,
    build: makeBuild({
      state: "blocked",
      last_status: "blocked",
      last_built_through: null,
      last_mode: null,
      last_rebuild_from: null,
      last_rows_written: 0,
      rows_count: 0,
      assumption: null,
      status_reason: reason,
    }),
  });
}

function makeJob(overrides: Partial<Job> = {}): Job {
  return {
    job_id: "job_assets",
    type: "build_assets",
    status: "succeeded",
    progress: 100,
    stage: "done",
    message: null,
    result_ref: null,
    error: null,
    attempt: 1,
    max_attempts: 3,
    available_at: "2026-09-30T08:00:00Z",
    heartbeat_at: null,
    created_at: "2026-09-30T08:00:00Z",
    started_at: "2026-09-30T08:00:01Z",
    finished_at: "2026-09-30T08:00:05Z",
    ...overrides,
  };
}

function emptyJobs(): JobPage {
  return { items: [], next_cursor: null, backlog: {} };
}

function accepted(): AssetBuildAccepted {
  return {
    job_id: "job_assets",
    type: "build_assets",
    status: "pending",
    links: { self: "/api/v1/jobs/job_assets", events: "/api/v1/jobs/job_assets/events" },
  };
}

/** 默认 SSE：不产生事件（JobProgress 的 for-await 直接结束，不再重试）。 */
function noEvents(): AsyncGenerator<JobEvent, void, void> {
  async function* generator(): AsyncGenerator<JobEvent, void, void> {
    /* no-op */
  }
  return generator();
}

/** SSE 正常结束：先停留一小段时间让 JobProgress 可被观测，再发 done 事件。 */
function doneEvents(status: Job["status"] = "succeeded"): AsyncGenerator<JobEvent, void, void> {
  async function* generator(): AsyncGenerator<JobEvent, void, void> {
    await new Promise((resolve) => setTimeout(resolve, 30));
    yield {
      id: "1",
      event: "done",
      data: { job_id: "job_assets", status, result_ref: null },
    };
  }
  return generator();
}

/** SSE 失败：每次迭代都抛错（JobProgress 会重试 SSE；页面轮询负责兜底）。 */
function failingEvents(): AsyncGenerator<JobEvent, void, void> {
  async function* generator(): AsyncGenerator<JobEvent, void, void> {
    throw new Error("sse down");
  }
  return generator();
}

function assetProblem(): Problem {
  return {
    type: "about:blank",
    title: "Invalid Cursor",
    status: 400,
    detail: "cursor 损坏",
    code: "INVALID_CURSOR",
    user_message: "分页游标不合法。",
    what_to_do: "回到第一页后重试。",
    retryable: true,
    request_id: "req_assets_1",
  };
}

function renderPage(): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={["/assets"]}>
      <Assets />
    </MemoryRouter>,
  );
}

/** StrictMode 包裹：验证双挂载不会产生第二次自动 POST。 */
function renderPageStrict(): ReturnType<typeof render> {
  return render(
    <StrictMode>
      <MemoryRouter initialEntries={["/assets"]}>
        <Assets />
      </MemoryRouter>
    </StrictMode>,
  );
}

/** POST /assets/build 失败的后端文案（RFC 7807）。 */
function buildProblem(): Problem {
  return {
    type: "about:blank",
    title: "Quota Exceeded",
    status: 429,
    detail: "too many jobs",
    code: "QUOTA_EXCEEDED",
    user_message: "系统繁忙，自动更新未能启动。",
    what_to_do: "请稍后手动重试。",
    retryable: true,
    request_id: "req_build_1",
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  resetAutoBuildGuard();
  listAssets.mockResolvedValue(makePage());
  listJobs.mockResolvedValue(emptyJobs());
  getJob.mockResolvedValue(makeJob());
  buildAssets.mockResolvedValue(accepted());
  jobEvents.mockImplementation(() => noEvents());
  listRounds.mockResolvedValue({ items: [], next_cursor: null, has_more: false });
  listTrades.mockResolvedValue({
    items: [],
    next_cursor: null,
    has_more: false,
    meta: { data_as_of: "2026-09-30" },
    etag: null,
  });
});

afterEach(cleanup);

describe("Assets 资产表页", () => {
  it("FT-01 首次进入不自动构建：「构建资产表」+ 空态 + 导入链接", async () => {
    listAssets.mockResolvedValue(missingPage());

    renderPage();

    expect(screen.getByRole("button", { name: "构建资产表" })).toBeTruthy();
    expect(await screen.findByText(/还没有资产记录/)).toBeTruthy();
    const importLinks = screen.getAllByRole("link", { name: "导入账单" });
    expect(importLinks[0].getAttribute("href")).toBe("/import");
    expect(buildAssets).not.toHaveBeenCalled();
  });

  it("FT-01a missing + 有流水 → 自动构建一次（不走显式按钮）", async () => {
    listAssets.mockResolvedValue(missingPage());
    listTrades.mockResolvedValue({
      items: [{ trade_id: "t-1" } as unknown as TradePage["items"][number]],
      next_cursor: null,
      has_more: false,
      meta: { data_as_of: "2026-09-30" },
      etag: null,
    });

    renderPage();

    await waitFor(() => expect(buildAssets).toHaveBeenCalledTimes(1));
    expect(buildAssets.mock.calls[0][0]).toEqual({ mode: "auto" });
    expect(listTrades).toHaveBeenCalledWith({ limit: 1 });
  });

  it("FT-01b missing + 无流水 → 不自动构建，保留显式入口", async () => {
    listAssets.mockResolvedValue(missingPage());

    renderPage();

    expect(await screen.findByText(/还没有资产记录/)).toBeTruthy();
    await waitFor(() => expect(listTrades).toHaveBeenCalled());
    expect(buildAssets).not.toHaveBeenCalled();
  });

  it("FT-02 构建流程：调用 build(full, key)、展示 JobProgress、SSE 结束后重拉列表并变「更新资产表」", async () => {
    const after: AssetPage = makePage({
      items: [makePoint({ date: "2026-06-30" }), makePoint({ date: "2026-07-31" })],
      build: makeBuild({ state: "current", last_mode: "full", last_rows_written: 125 }),
    });
    listAssets.mockResolvedValueOnce(missingPage()).mockResolvedValue(after);
    getJob.mockResolvedValue(makeJob({ status: "running" }));
    jobEvents.mockImplementation(() => doneEvents("succeeded"));

    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "构建资产表" }));

    await waitFor(() => expect(buildAssets).toHaveBeenCalledTimes(1));
    expect(buildAssets.mock.calls[0][0]).toEqual({ mode: "full" });
    expect(buildAssets.mock.calls[0][1]).toBeTruthy();
    expect(await screen.findByTestId("assets-job-progress")).toBeTruthy();

    expect(await screen.findByTestId("assets-notice")).toBeTruthy();
    expect(screen.getByTestId("assets-notice").textContent).toContain(
      "已构建 125 天资产记录，数据截至 2026-09-30。",
    );
    expect(screen.getByRole("button", { name: "更新资产表" })).toBeTruthy();
    await waitFor(() => expect(listAssets.mock.calls.length).toBeGreaterThanOrEqual(2));
  });

  it("FT-03 增量提示：last_mode=incremental 展示重算天数与起点", async () => {
    listAssets.mockResolvedValueOnce(missingPage()).mockResolvedValue(
      makePage({
        build: makeBuild({
          state: "current",
          last_mode: "incremental",
          last_rebuild_from: "2026-08-17",
          last_rows_written: 45,
        }),
      }),
    );
    getJob.mockResolvedValue(makeJob({ status: "running" }));
    jobEvents.mockImplementation(() => doneEvents("succeeded"));

    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "构建资产表" }));

    expect(await screen.findByText(/增量更新完成：重算 45 天（自 2026-08-17 起）/)).toBeTruthy();
    expect(screen.getByText(/数据截至 2026-09-30/)).toBeTruthy();
  });

  it("FT-03 no-op 提示：last_mode=noop 展示「已是最新」", async () => {
    listAssets.mockResolvedValueOnce(missingPage()).mockResolvedValue(
      makePage({ build: makeBuild({ state: "current", last_mode: "noop", last_rows_written: 0 }) }),
    );
    getJob.mockResolvedValue(makeJob({ status: "running" }));
    jobEvents.mockImplementation(() => doneEvents("succeeded"));

    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "构建资产表" }));

    expect(await screen.findByText("资产表已是最新，无需更新。")).toBeTruthy();
  });

  it("FT-03 stale 提示 + 显式触发：读到 stale → 恰好 1 次 POST → 完成后重拉并展示提示", async () => {
    const stale = makePage({ build: makeBuild({ state: "stale", has_new_market_data: true }) });
    const fresh = makePage({
      build: makeBuild({
        state: "current",
        last_built_at: "2026-10-01T08:00:00Z",
        last_mode: "full",
        last_rows_written: 125,
      }),
    });
    listAssets.mockResolvedValueOnce(stale).mockResolvedValue(fresh);

    // 用可手动结算的 job 轮询，验证「完成之前不重拉、完成后才重拉」。
    let finish: (job: Job) => void = () => undefined;
    getJob.mockImplementation(
      () =>
        new Promise<Job>((resolve) => {
          finish = resolve;
        }),
    );

    renderPage();

    expect(await screen.findByTestId("assets-stale")).toBeTruthy();
    expect(screen.getByText(/有新流水\/新行情，建议更新/)).toBeTruthy();
    expect(screen.getByText(/检测到新行情数据/)).toBeTruthy();

    // 前端只在读到后端 stale 后发一次 POST（带 Idempotency-Key）。
    await waitFor(() => expect(buildAssets).toHaveBeenCalledTimes(1));
    expect(buildAssets.mock.calls[0][0]).toEqual({ mode: "auto" });
    expect(buildAssets.mock.calls[0][1]).toBeTruthy();
    await waitFor(() => expect(getJob).toHaveBeenCalled());
    expect(listAssets).toHaveBeenCalledTimes(1);

    // job 完成后再拉一次数据（首屏 1 次 + 完成后 1 次），且不重复 POST。
    await act(async () => {
      finish(makeJob({ status: "succeeded" }));
    });
    await waitFor(() => expect(listAssets.mock.calls.length).toBeGreaterThanOrEqual(2));
    expect(buildAssets).toHaveBeenCalledTimes(1);
    expect(await screen.findByTestId("assets-notice")).toBeTruthy();
  });

  it("FT-03b 自动触发防重：StrictMode 双挂载 + 卸载重挂都只 POST 一次", async () => {
    listAssets.mockResolvedValue(makePage({ build: makeBuild({ state: "stale" }) }));
    getJob.mockResolvedValue(makeJob({ status: "running", progress: 10 }));

    const first = renderPageStrict();
    await waitFor(() => expect(buildAssets).toHaveBeenCalledTimes(1));
    first.unmount();

    renderPage();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(buildAssets).toHaveBeenCalledTimes(1);
  });

  it("FT-03g 自动触发收敛：noop 构建只刷新 last_built_at、状态仍 stale 时不重复 POST", async () => {
    // 线上死循环复现：构建端与判定端口径版本不一致 → 每次构建都 noop，
    // 状态永远 stale，只有 last_built_at 在前进（不得据此生成新的 stale 代次）。
    listAssets
      .mockResolvedValueOnce(
        makePage({
          build: makeBuild({ state: "stale", last_built_at: "2026-09-30T08:00:00Z" }),
        }),
      )
      .mockResolvedValue(
        makePage({
          build: makeBuild({ state: "stale", last_built_at: "2026-09-30T08:00:01Z" }),
        }),
      );
    getJob.mockResolvedValue(makeJob({ status: "succeeded" }));

    renderPage();

    await waitFor(() => expect(buildAssets).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(listAssets.mock.calls.length).toBeGreaterThanOrEqual(2));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(buildAssets).toHaveBeenCalledTimes(1);
  });

  it("FT-03h 链式构建后仍 stale 且指纹不变：不重复订阅旧链、不循环刷新", async () => {
    // 线上死循环复现：sync→build 链完成后资产表仍 stale（行情不是最新），
    // 指纹（state/last_built_through/rows_count/definition_version）不变，
    // 不得再接管旧入口 job 反复重放整条链。
    const stalePage = makePage({
      build: makeBuild({
        state: "stale",
        last_built_through: "2026-12-31",
        rows_count: 1350,
        definition_version: "2.9",
        status_reason: "行情不是最新：300863",
      }),
    });
    listAssets.mockResolvedValue(stalePage);
    buildAssets.mockResolvedValue({ ...accepted(), job_id: "job_sync" });
    getJob.mockImplementation(async (jobId: string) =>
      makeJob({
        job_id: jobId,
        status: "succeeded",
        result_ref: jobId === "job_sync" ? "/api/v1/jobs/job_build" : null,
      }),
    );
    jobEvents.mockImplementation((jobId: string) => {
      if (jobId === "job_sync") {
        async function* first(): AsyncGenerator<JobEvent, void, void> {
          await new Promise((resolve) => setTimeout(resolve, 10));
          yield {
            id: "1",
            event: "done",
            data: {
              job_id: "job_sync",
              status: "succeeded",
              result_ref: "/api/v1/jobs/job_build",
            },
          };
        }
        return first();
      }
      return doneEvents();
    });

    renderPage();

    await waitFor(() => expect(buildAssets).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(listAssets.mock.calls.length).toBeGreaterThanOrEqual(2));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 200));
    });
    expect(buildAssets).toHaveBeenCalledTimes(1);
    expect(listAssets.mock.calls.length).toBeLessThanOrEqual(3);
    expect(jobEvents.mock.calls.filter(([jobId]) => jobId === "job_sync").length).toBe(1);
  });

  it("FT-03e 自动触发失败：展示后端文案 + 手动重试按钮，且不自动重复 POST", async () => {
    listAssets.mockResolvedValue(makePage({ build: makeBuild({ state: "stale" }) }));
    buildAssets.mockRejectedValueOnce(new ApiProblemError(buildProblem()));

    renderPage();

    expect(await screen.findByTestId("assets-auto-retry")).toBeTruthy();
    expect(screen.getByText("系统繁忙，自动更新未能启动。")).toBeTruthy();
    expect(screen.getByText(/请稍后手动重试。/)).toBeTruthy();
    expect(buildAssets).toHaveBeenCalledTimes(1);

    // 手动重试：再发一次 POST，完成后重拉并清除失败提示。
    listAssets.mockResolvedValue(makePage({ build: makeBuild({ state: "current" }) }));
    fireEvent.click(screen.getByRole("button", { name: "手动重试" }));

    await waitFor(() => expect(buildAssets).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByTestId("assets-auto-retry")).toBeNull());
  });

  it("FT-03f 自动触发 200-失败（缺行情）：不展示错误、不重复 POST（等条件变化再试）", async () => {
    listAssets.mockResolvedValue(makePage({ build: makeBuild({ state: "stale" }) }));
    // 200 + 失败体：本次构建未执行（缺行情），不是网络错误。
    buildAssets.mockResolvedValue({
      job_id: null,
      type: "build_assets",
      status: "failed",
      message: "缺少行情数据：本地行情缓存没有任何已同步的交易日，本次构建未执行。",
      missing: [
        {
          field: "market_data",
          code: "MARKET_DATA_MISSING",
          reason: "缺少行情数据：本地行情缓存没有任何已同步的交易日，本次构建未执行。",
          what_to_do: "请先同步行情数据（make sync-market），覆盖资产表窗口后再重新触发资产构建。",
        },
      ],
    });

    renderPage();

    await waitFor(() => expect(buildAssets).toHaveBeenCalledTimes(1));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(buildAssets).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("assets-auto-retry")).toBeNull();
    expect(screen.queryByText(/缺少行情数据/)).toBeNull();
  });

  it("FT-03c 未收盘提示：session_notice=market_open → 「当日还未收盘」", async () => {
    listAssets.mockResolvedValue(
      makePage({ build: makeBuild({ session_notice: "market_open" }) }),
    );

    renderPage();

    expect(await screen.findByTestId("assets-session-notice")).toBeTruthy();
    expect(screen.getByText(/当日还未收盘/)).toBeTruthy();
  });

  it("FT-03d 待同步行情提示：session_notice=sync_pending → 提示 make sync-market", async () => {
    listAssets.mockResolvedValue(
      makePage({ build: makeBuild({ session_notice: "sync_pending" }) }),
    );

    renderPage();

    expect(await screen.findByTestId("assets-session-notice")).toBeTruthy();
    expect(screen.getByText(/make sync-market/)).toBeTruthy();
  });

  it("FT-04/FT-04b 列表：金额/百分比原样展示、blocked 行「—」+ badge、0.00% 不着色", async () => {
    listAssets.mockResolvedValue(
      makePage({
        items: [
          makePoint({ date: "2026-06-30", daily_return_pct: "0.00%", daily_pnl: "0.00" }),
          makePoint({
            date: "2026-06-29",
            daily_pnl: "-620.00",
            daily_return_pct: "-0.61%",
            unrealized_pnl: "-120.00",
            status: "degraded",
            status_reason: null,
          }),
          makePoint({
            date: "2026-06-28",
            cash: null,
            market_value: null,
            total_assets: null,
            holding_cost: null,
            unrealized_pnl: null,
            holding_count: 0,
            cashflow: null,
            prev_total_assets: null,
            daily_pnl: null,
            daily_return: null,
            daily_return_pct: null,
            status: "blocked",
            status_reason: "缺少 600519 行情",
          }),
        ],
      }),
    );

    renderPage();
    await screen.findByText("2026-06-30");

    // 表头
    for (const header of [
      "日期",
      "总资产",
      "现金",
      "持仓市值",
      "持仓成本",
      "持仓盈亏",
      "日收益额",
      "日收益率",
      "外部现金流",
      "持仓数",
      "状态",
    ]) {
      expect(screen.getByRole("columnheader", { name: header })).toBeTruthy();
    }

    // 金额/百分比原样展示（同一数值在正常/降级两行都会出现）
    expect(screen.getAllByText("100620.00").length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText("-70000.00").length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText("170620.00").length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText("170000.00").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("-620.00")).toBeTruthy();

    // 零值不着色；正负只按符号着色
    expect(screen.getByText("0.00%").className).toBe("money");
    for (const zero of screen.getAllByText("0.00")) {
      expect(zero.className).toBe("money");
    }
    expect(screen.getByText("-0.61%").className).toBe("money money-neg");
    expect(screen.getByText("-620.00").className).toBe("money money-neg");

    // blocked 行：数值列「—」+ 阻断 badge（status_reason 走主题色 tooltip）
    // 注意状态筛选项里也有「阻断 / 降级 / 正常」文案，按 badge 类名定位表格里的徽标。
    const blockedBadge = screen
      .getAllByText("阻断")
      .find((element) => element.className.includes("badge-blocked"));
    expect(blockedBadge).toBeTruthy();
    const blockedTrigger = blockedBadge!.parentElement!;
    expect(blockedTrigger.getAttribute("aria-label")).toBe("阻断原因");
    fireEvent.focus(blockedTrigger);
    expect((await screen.findByRole("tooltip")).textContent).toBe("缺少 600519 行情");
    expect(screen.getAllByText("—").length).toBeGreaterThanOrEqual(8);

    // degraded badge
    const degraded = screen
      .getAllByText("降级")
      .find((element) => element.className.includes("badge-degraded"));
    expect(degraded).toBeTruthy();
    // 正常 badge
    const okBadge = screen
      .getAllByText("正常")
      .find((element) => element.className.includes("badge-ok"));
    expect(okBadge).toBeTruthy();
  });

  it("FT-05 分页：请求带 cursor，追加不重复", async () => {
    const firstRow = makePoint({ date: "2026-06-30" });
    const secondRow = makePoint({ date: "2026-05-31" });
    listAssets.mockResolvedValueOnce(
      makePage({ items: [firstRow], has_more: true, next_cursor: "cursor_1" }),
    );
    listAssets.mockResolvedValueOnce(makePage({ items: [firstRow, secondRow] }));

    renderPage();
    await screen.findByText("2026-06-30");

    fireEvent.click(screen.getByRole("button", { name: "下一页" }));

    await waitFor(() =>
      expect(listAssets).toHaveBeenLastCalledWith(expect.objectContaining({ limit: 50, cursor: "cursor_1" })),
    );
    expect(await screen.findByText("2026-05-31")).toBeTruthy();
    // 首页那条不重复出现
    expect(screen.getAllByText("2026-06-30").length).toBe(1);
  });

  it("回到顶部仅滚动页面，且有数据时不显示「没有数据？」", async () => {
    const scrollSpy = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
    renderPage();
    await screen.findByText("2026-06-30");

    expect(screen.queryByText(/没有数据？/)).toBeNull();
    expect(screen.queryByRole("button", { name: "回到第一页" })).toBeNull();
    const callsBefore = listAssets.mock.calls.length;

    fireEvent.click(screen.getByRole("button", { name: "回到顶部" }));

    expect(scrollSpy).toHaveBeenCalledWith({ top: 0, behavior: "smooth" });
    expect(listAssets.mock.calls.length).toBe(callsBefore);
    scrollSpy.mockRestore();
  });

  it("空列表才显示「没有数据？」提示", async () => {
    listAssets.mockResolvedValue(makePage({ items: [] }));
    renderPage();

    expect(await screen.findByText(/没有数据？/)).toBeTruthy();
  });

  it("FT-06 列表错误：RFC 7807 展示 user_message/what_to_do/错误码并可重试", async () => {
    listAssets.mockRejectedValueOnce(new ApiProblemError(assetProblem()));

    renderPage();

    expect(await screen.findByText("分页游标不合法。")).toBeTruthy();
    expect(screen.getByText(/回到第一页后重试。/)).toBeTruthy();
    expect(screen.getByText("INVALID_CURSOR")).toBeTruthy();
    expect(screen.getByRole("button", { name: "重试" })).toBeTruthy();

    listAssets.mockResolvedValue(makePage());
    fireEvent.click(screen.getByRole("button", { name: "重试" }));

    expect(await screen.findByText("2026-06-30")).toBeTruthy();
  });

  it("FT-06 job failed：轮询到 failed 后展示 job 错误码", async () => {
    listAssets.mockResolvedValue(missingPage());
    getJob.mockResolvedValue(
      makeJob({
        job_id: "job_assets",
        status: "failed",
        progress: 80,
        error: {
          type: "about:blank",
          title: "Build failed",
          status: 500,
          detail: "boom",
          code: "ASSET_BUILD_FAILED",
          user_message: "资产表构建失败。",
          what_to_do: "请检查行情数据后重试。",
          retryable: true,
          request_id: "req_job_1",
        },
      }),
    );

    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "构建资产表" }));

    expect(await screen.findByText("资产表构建失败。")).toBeTruthy();
    expect(screen.getByText("ASSET_BUILD_FAILED")).toBeTruthy();
    expect(screen.getByText(/可稍后重试/)).toBeTruthy();
  });

  it("FT-08 汇总条：数据截至/记录数/最近构建/模式/重写行数/锚点/口径版本", async () => {
    renderPage();

    const summary = await screen.findByTestId("assets-summary");
    expect(screen.getByText("2026-09-30")).toBeTruthy();
    expect(screen.getByText(/2026-09-30 08:00:00 UTC/)).toBeTruthy();
    expect(summary.textContent).toContain("记录数：125");
    expect(summary.textContent).toContain("最近模式：增量");
    expect(summary.textContent).toContain("重写行数：45");
    expect(summary.textContent).toContain("锚点：期初反推（back_solved）");
    expect(summary.textContent).toContain("口径版本：1.1");
  });

  it("FT-08 blocked 横幅：state=blocked 显示阻断原因与空态", async () => {
    listAssets.mockResolvedValue(blockedPage());

    renderPage();

    expect(await screen.findByTestId("assets-blocked-banner")).toBeTruthy();
    expect(screen.getAllByText(/资产表被阻断/).length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("缺少期初资产锚点（无现金余额行）")).toBeTruthy();
    expect(screen.getByText("资产表被阻断，暂无可用记录。")).toBeTruthy();
    expect(screen.getByRole("button", { name: "更新资产表" })).toBeTruthy();
  });

  it("FT-08 degraded 提示：last_status=degraded 展示部分阻断/降级提示", async () => {
    listAssets.mockResolvedValue(makePage({ build: makeBuild({ last_status: "degraded" }) }));

    renderPage();

    expect(await screen.findByTestId("assets-degraded")).toBeTruthy();
    expect(screen.getByText(/部分日期存在阻断\/降级/)).toBeTruthy();
  });

  it("FT-08 degraded 提示：后端 status_reason 原样展示（缺行情最终文案由后端给）", async () => {
    listAssets.mockResolvedValue(
      makePage({
        build: makeBuild({
          last_status: "degraded",
          status_reason: "缺少行情数据，请联系技术支持解决",
        }),
      }),
    );

    renderPage();

    expect(await screen.findByText("缺少行情数据，请联系技术支持解决")).toBeTruthy();
  });

  it("FT-10 可访问性：提交中按钮 disabled + aria-busy + 「构建中…」", async () => {
    listAssets.mockResolvedValue(missingPage());
    let resolveBuild: (value: AssetBuildAccepted) => void = () => undefined;
    buildAssets.mockImplementation(
      () =>
        new Promise<AssetBuildAccepted>((resolve) => {
          resolveBuild = resolve;
        }),
    );

    renderPage();
    const button = await screen.findByRole("button", { name: "构建资产表" });
    fireEvent.click(button);

    const busy = await screen.findByRole("button", { name: "构建中…" });
    expect((busy as HTMLButtonElement).disabled).toBe(true);
    expect(busy.getAttribute("aria-busy")).toBe("true");

    await act(async () => {
      resolveBuild(accepted());
    });
  });

  it("FT-11 进入页面接管 pending/running 的 build_assets，不重复点击", async () => {
    listJobs.mockResolvedValue({
      items: [makeJob({ job_id: "job_takeover", status: "running", progress: 40 })],
      next_cursor: null,
      backlog: {},
    });
    getJob.mockResolvedValue(makeJob({ job_id: "job_takeover", status: "running", progress: 40 }));

    renderPage();

    expect(await screen.findByTestId("assets-job-progress")).toBeTruthy();
    expect(screen.getByText(/job_takeover/)).toBeTruthy();
    const button = screen.getByRole("button", { name: "更新中…" });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(buildAssets).not.toHaveBeenCalled();
  });

  it("FT-12 SSE 连续失败时页面轮询兜底到 succeeded 并刷新列表", async () => {
    listAssets.mockResolvedValueOnce(missingPage()).mockResolvedValue(
      makePage({ build: makeBuild({ state: "current", last_mode: "full", last_rows_written: 125 }) }),
    );
    jobEvents.mockImplementation(() => failingEvents());
    getJob.mockResolvedValue(makeJob({ status: "succeeded" }));

    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "构建资产表" }));

    expect(await screen.findByTestId("assets-notice")).toBeTruthy();
    expect(screen.getByTestId("assets-notice").textContent).toContain(
      "已构建 125 天资产记录，数据截至 2026-09-30。",
    );
    await waitFor(() => expect(listAssets.mock.calls.length).toBeGreaterThanOrEqual(2));
    // 兜底收敛后不再占用按钮
    expect(screen.getByRole("button", { name: "更新资产表" })).toBeTruthy();
  });

  it("FT-11b 进入页面接管 pending/running 的 sync_asset_quotes 入口 job", async () => {
    listJobs.mockResolvedValue({
      items: [
        makeJob({
          job_id: "job_sync",
          type: "sync_asset_quotes",
          status: "running",
          progress: 40,
        }),
      ],
      next_cursor: null,
      backlog: {},
    });
    getJob.mockResolvedValue(
      makeJob({ job_id: "job_sync", type: "sync_asset_quotes", status: "running", progress: 40 }),
    );

    renderPage();

    expect(await screen.findByTestId("assets-job-progress")).toBeTruthy();
    expect(screen.getByText(/job_sync/)).toBeTruthy();
    expect(buildAssets).not.toHaveBeenCalled();
  });

  it("FT-12b 入口 sync_asset_quotes 完成后按 result_ref 续订 build_assets 并刷新", async () => {
    listAssets.mockResolvedValueOnce(missingPage()).mockResolvedValue(
      makePage({ build: makeBuild({ state: "current", last_mode: "full", last_rows_written: 5 }) }),
    );
    buildAssets.mockResolvedValue({ ...accepted(), job_id: "job_sync" });
    jobEvents.mockImplementation((jobId: string) => {
      if (jobId === "job_sync") {
        async function* first(): AsyncGenerator<JobEvent, void, void> {
          await new Promise((resolve) => setTimeout(resolve, 20));
          yield {
            id: "1",
            event: "done",
            data: { job_id: "job_sync", status: "succeeded", result_ref: "/api/v1/jobs/job_build" },
          };
        }
        return first();
      }
      return doneEvents();
    });

    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "构建资产表" }));

    await waitFor(() =>
      expect(jobEvents.mock.calls.some(([jobId]) => jobId === "job_build")).toBe(true),
    );
    expect(await screen.findByTestId("assets-notice")).toBeTruthy();
    expect(screen.getByTestId("assets-notice").textContent).toContain("已构建 5 天资产记录");
  });

  it("FT-07 零口径：源码不含 Number(/parseFloat/parseInt/toFixed", () => {
    expect(assetsSource).not.toMatch(/\bNumber\s*\(/);
    expect(assetsSource).not.toMatch(/\bparseFloat\b/);
    expect(assetsSource).not.toMatch(/\bparseInt\b/);
    expect(assetsSource).not.toMatch(/\.toFixed\s*\(/);
    // 百分比来自后端，不自行换算
    expect(assetsSource).not.toMatch(/daily_return\b(?!_pct)/);
  });
});

// ── 筛选 / 自动回填 / 超卖修订入口（2026-11-16）──────────────
function makeOversellRound(overrides: Partial<Round> = {}): Round {
  return {
    round_id: "rnd_over",
    security_code: "600519",
    security_name: "贵州茅台",
    status: "oversell",
    open_date: "2026-06-19",
    close_date: "2026-06-19",
    quantity: "150",
    cost: "0.00",
    proceeds: "2250.00",
    dividend: "0.00",
    pnl: "0.00",
    return_rate: "0.00000000",
    holding_days: 0,
    open_trade_id: "trd_sell_1",
    close_trade_id: "trd_sell_1",
    data_error: false,
    oversell_quantity: "150",
    fills_count: 0,
    rebuilt_at: "2026-06-19T08:00:00Z",
    ...overrides,
  };
}

function makeRevision(overrides: Partial<OversellRevisionOut> = {}): OversellRevisionOut {
  return {
    sell: {
      trade_id: "trd_sell_1",
      trade_date: "2026-06-19",
      security_code: "600519",
      security_name: "贵州茅台",
      quantity: "150",
      amount: "2250.00",
      oversell_quantity: "150",
      note: null,
    },
    status: "none",
    cost: null,
    is_new_stock: false,
    cash_trade: null,
    buy_trade: null,
    round_id: null,
    ...overrides,
  };
}

describe("Assets 筛选与超卖修订入口", () => {
  it("筛选：状态 / 排序 / 时间范围随请求下发", async () => {
    renderPage();
    await screen.findByText("2026-06-30");

    fireEvent.change(screen.getByLabelText("状态"), { target: { value: "degraded" } });
    fireEvent.change(screen.getByLabelText("排序"), { target: { value: "-trade_date" } });
    // PeriodInput 默认月度；切到年度并选 2026 → token "2026" → from/to 为整年。
    fireEvent.change(screen.getByLabelText("期间类型"), { target: { value: "year" } });
    fireEvent.change(screen.getByLabelText("年份"), { target: { value: "2026" } });
    fireEvent.click(screen.getByRole("button", { name: "应用筛选" }));

    await waitFor(() =>
      expect(listAssets).toHaveBeenLastCalledWith(
        expect.objectContaining({
          status: "degraded",
          sort: "-trade_date",
          from: "2026-01-01",
          to: "2026-12-31",
        }),
      ),
    );
  });

  it("首屏整体状态非正常时自动回填状态筛选并触发一次过滤", async () => {
    listAssets
      .mockResolvedValueOnce(
        makePage({
          build: makeBuild({
            last_status: "degraded",
            status_reason: "超卖（卖出数量超过可用持仓），需人工补录成本",
          }),
        }),
      )
      .mockResolvedValueOnce(
        makePage({
          items: [
            makePoint({
              status: "degraded",
              status_reason: "超卖（卖出数量超过可用持仓），需人工补录成本",
            }),
          ],
        }),
      );

    renderPage();

    expect(await screen.findByTestId("assets-auto-filter")).toBeTruthy();
    await waitFor(() => expect(listAssets).toHaveBeenCalledTimes(2));
    expect(listAssets.mock.calls[1][0]).toMatchObject({ status: "degraded" });
    expect(screen.getByLabelText("状态")).toBeTruthy();
    expect((screen.getByLabelText("状态") as HTMLSelectElement).value).toBe("degraded");
  });

  it("超卖日显示「补录成本」入口，点击打开共享的修订弹窗", async () => {
    listAssets.mockResolvedValue(
      makePage({
        items: [
          makePoint({
            date: "2026-06-19",
            status: "degraded",
            status_reason: "超卖（卖出数量超过可用持仓），需人工补录成本",
          }),
        ],
      }),
    );
    listRounds.mockResolvedValue({
      items: [makeOversellRound()],
      next_cursor: null,
      has_more: false,
    });
    getRevision.mockResolvedValue(makeRevision());

    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: "补录成本" }));

    await waitFor(() => expect(getRevision).toHaveBeenCalledWith("trd_sell_1"));
    expect(await screen.findByText("超卖成本补录")).toBeTruthy();
    expect(await screen.findByText("待补录成本")).toBeTruthy();
  });
});
