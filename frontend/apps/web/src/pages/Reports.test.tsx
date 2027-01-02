import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useNavigationType, useSearchParams } from "react-router-dom";
import type {
  ChatTraceOut,
  ReportAutoStatusOut,
  ReportDetailOut,
  ReportEvent,
  ReportListItemOut,
  ReportShareOut,
  PromptTemplateOut,
} from "@sa/api-client";
import { Reports } from "./Reports";
import { api } from "../client";
import { Toaster } from "../ui/Toast";
import { currentPeriodOf, periodLabel, periodYear, previousPeriodOf } from "./reportPeriod";

vi.mock("../client", () => ({
  api: {
    reports: {
      list: vi.fn(),
      get: vi.fn(),
      create: vi.fn(),
      autoStatus: vi.fn(),
      events: vi.fn(),
    },
    shares: {
      getForReport: vi.fn(),
      create: vi.fn(),
      revoke: vi.fn(),
      getAnonymous: vi.fn(),
      screenshot: vi.fn(),
    },
    promptTemplates: {
      get: vi.fn(),
      put: vi.fn(),
      revert: vi.fn(),
    },
    chat: {
      getTrace: vi.fn(),
    },
    trades: {
      list: vi.fn(),
    },
  },
}));

const listReports = vi.mocked(api.reports.list);
const getReport = vi.mocked(api.reports.get);
const createReport = vi.mocked(api.reports.create);
const autoStatus = vi.mocked(api.reports.autoStatus);
const reportEvents = vi.mocked(api.reports.events);
const getReportShare = vi.mocked(api.shares.getForReport);
const createReportShare = vi.mocked(api.shares.create);
const revokeReportShare = vi.mocked(api.shares.revoke);
const screenshotShare = vi.mocked(api.shares.screenshot);
const getTemplate = vi.mocked(api.promptTemplates.get);
const putTemplate = vi.mocked(api.promptTemplates.put);
const revertTemplate = vi.mocked(api.promptTemplates.revert);
const getTrace = vi.mocked(api.chat.getTrace);
const listTrades = vi.mocked(api.trades.list);

// 冻结日期，避免 1 月跨年时默认期间落到上一年；模块级期间常量与运行时保持同一基准日。
const FROZEN_NOW = new Date(2026, 11, 15, 12, 0, 0);
const CURRENT = currentPeriodOf("monthly", FROZEN_NOW);
const PREVIOUS = previousPeriodOf("monthly", FROZEN_NOW);

const ITEM: ReportListItemOut = {
  report_id: "rpt_1",
  type: "monthly",
  period: "2026-05",
  trigger: "manual",
  status: "succeeded",
  generated_at: "2026-06-01T08:00:00Z",
  data_as_of: "2026-05-29",
  preview: "## 本月概览\n本期账户运行平稳。",
};

const DETAIL: ReportDetailOut = {
  report_id: "rpt_1",
  type: "monthly",
  period: "2026-05",
  trigger: "manual",
  status: "succeeded",
  skill_hash: "sha256:" + "a".repeat(64),
  data_as_of: "2026-05-29",
  generated_at: "2026-06-01T08:00:00Z",
  content: "## 本月概览\n\n本期**收益平稳**，详见表格。\n\n| 项目 | 数值 |\n| --- | --- |\n| 收益 | 1.2% |",
  turn_id: "trn_1",
  error: null,
};

const TEMPLATE: PromptTemplateOut = {
  purpose: "report",
  template_key: "monthly",
  content: "# 月报\n请调用 load_report 对比上期。",
  default_content: "# 月报\n请调用 load_report 对比上期。",
  content_hash: "sha256:" + "b".repeat(64),
  is_default: true,
  variables: [],
  system_prompt: null,
  max_length: 8000,
  updated_at: null,
};

const TRACE = {
  turn: { id: "trn_1", status: "succeeded" },
  events: [{ kind: "report.started", seq: 1, stage: "start", payload: {} }],
  tool_calls: [],
  llm_calls: [],
} as unknown as ChatTraceOut;

const TRACE_WITH_CALLS: ChatTraceOut = {
  turn: { id: "trn_1", status: "succeeded" },
  events: [
    {
      kind: "report.started",
      seq: 1,
      phase: "plan",
      at: "2026-06-01T08:00:00Z",
      payload: {},
    },
  ],
  tool_calls: [
    {
      id: "call_1",
      seq: 1,
      tool: "load_report",
      args: { period: "2026-05" },
      result: { ok: true },
      status: "ok",
      latency_ms: 42,
      retry_count: 0,
      result_tokens: 64,
      result_bytes: 0,
      row_count: 1,
      created_at: "2026-06-01T08:00:01Z",
    },
  ],
  llm_calls: [
    {
      id: "llm_1",
      seq: 1,
      purpose: "compose",
      provider: "zhipu",
      model: "glm-4-flash",
      request: { messages: [{ role: "user", content: "写月报" }] },
      response: { choices: [{ message: { content: "月报正文" } }] },
      prompt_tokens_estimated: 300,
      prompt_tokens: 280,
      completion_tokens_estimated: 80,
      completion_tokens: 76,
      total_tokens: 356,
      latency_ms: 1200,
      retry_count: 1,
      status: "ok",
      created_at: "2026-06-01T08:00:02Z",
    },
  ],
};

const STATUS_OFF: ReportAutoStatusOut = {
  enabled: { monthly_enabled: false, annual_enabled: false },
  next_triggers: [],
  last_tick_at: null,
  last_missed: null,
};

const SHARE: ReportShareOut = {
  share_id: "shr_1",
  url: "https://example.test/s/shr_token_123",
  token_prefix: "shr_token",
  created_at: "2026-06-01T08:10:00Z",
  expires_at: null,
};

/** 默认 SSE：保持连接但不推送事件（避免测试里产生重连定时器）。 */
function idleStream(_reportId: string, opts: { signal?: AbortSignal } = {}): AsyncGenerator<
  ReportEvent,
  void,
  void
> {
  return (async function* () {
    await new Promise<void>((resolve) => {
      if (opts.signal?.aborted) {
        resolve();
        return;
      }
      opts.signal?.addEventListener("abort", () => resolve(), { once: true });
    });
  })();
}

beforeEach(() => {
  // 期间选择器、年份列表基于「当前日期」，冻结日期避免 1 月跨年时默认期间落到上一年。
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(FROZEN_NOW);
  listReports.mockResolvedValue({ items: [ITEM], next_cursor: null });
  getReport.mockResolvedValue(DETAIL);
  createReport.mockResolvedValue({
    report_id: "rpt_2",
    job_id: "job_1",
    type: "report_generate",
    status: "pending",
    links: { self: "/api/v1/jobs/job_1", events: "/api/v1/jobs/job_1/events" },
  });
  autoStatus.mockResolvedValue(STATUS_OFF);
  getTemplate.mockResolvedValue(TEMPLATE);
  putTemplate.mockResolvedValue(TEMPLATE);
  revertTemplate.mockResolvedValue(TEMPLATE);
  getTrace.mockResolvedValue(TRACE);
  listTrades.mockResolvedValue({ items: [], next_cursor: null, has_more: false } as never);
  reportEvents.mockImplementation(idleStream);
  getReportShare.mockResolvedValue({ share: null });
  createReportShare.mockResolvedValue({ share: SHARE });
  revokeReportShare.mockResolvedValue(undefined);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.clearAllMocks();
  vi.useRealTimers();
});

/** 把 URL 的 type/reportId 与最近一次导航类型暴露为可断言属性。 */
function UrlProbe() {
  const [params] = useSearchParams();
  const navigationType = useNavigationType();
  return (
    <div
      data-testid="url-state"
      data-type={params.get("type") ?? ""}
      data-report={params.get("reportId") ?? ""}
      data-nav={navigationType}
    />
  );
}

/** 报告页依赖 Router（URL 同步）；默认入口 `/reports`。 */
function renderReports(
  initialEntry = "/reports",
  { toaster = false }: { toaster?: boolean } = {},
) {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Reports />
      {toaster ? <Toaster /> : null}
      <UrlProbe />
    </MemoryRouter>,
  );
}

function urlState() {
  const node = screen.getByTestId("url-state");
  return {
    type: node.getAttribute("data-type") ?? "",
    reportId: node.getAttribute("data-report") ?? "",
    navigationType: node.getAttribute("data-nav") ?? "",
  };
}

describe("Reports", () => {
  it("加载当前期间并自动展示最新报告的 Markdown 正文与生成过程", async () => {
    renderReports();

    expect(await screen.findByRole("heading", { name: "2026-05 月报" })).toBeTruthy();
    expect(screen.getByText("收益平稳")).toBeTruthy();
    const detailRegion = screen.getByRole("region", { name: "报告详情" });
    expect(within(detailRegion).getByText(/数据截至 2026-05-29/)).toBeTruthy();
    expect(await screen.findByText(/生成过程/)).toBeTruthy();
    expect(getTrace).toHaveBeenCalledWith("trn_1");
    expect(listReports).toHaveBeenCalledWith({ type: "monthly", period: CURRENT });
  });

  it("空态生成调用 API-039（type/period + 幂等键）", async () => {
    listReports.mockResolvedValue({ items: [], next_cursor: null });
    renderReports("/reports", { toaster: true });
    const buttons = await screen.findAllByRole("button", { name: /生成本期月报/ });
    fireEvent.click(buttons[0]);

    await waitFor(() => expect(createReport).toHaveBeenCalledTimes(1));
    expect(createReport).toHaveBeenCalledWith(
      { type: "monthly", period: CURRENT },
      expect.any(String),
    );
    expect(await screen.findByText(/已开始生成/)).toBeTruthy();
  });

  it("空态按钮生成当前选中的月份而不是本期", async () => {
    listReports.mockResolvedValue({ items: [], next_cursor: null });
    renderReports("/reports", { toaster: true });
    await screen.findByText(/还没有 .*月报/);

    fireEvent.click(screen.getByRole("button", { name: /切换报告期间/ }));
    fireEvent.click(
      await screen.findByRole("gridcell", { name: periodLabel("monthly", PREVIOUS) }),
    );
    await waitFor(() =>
      expect(listReports).toHaveBeenCalledWith({ type: "monthly", period: PREVIOUS }),
    );

    const detailRegion = screen.getByRole("region", { name: "报告详情" });
    const generateButton = await within(detailRegion).findByRole("button", {
      name: `生成 ${periodLabel("monthly", PREVIOUS)} 报告`,
    });
    fireEvent.click(generateButton);
    await waitFor(() =>
      expect(createReport).toHaveBeenCalledWith(
        { type: "monthly", period: PREVIOUS },
        expect.any(String),
      ),
    );
    expect(createReport).not.toHaveBeenCalledWith(
      { type: "monthly", period: CURRENT },
      expect.any(String),
    );
  });

  it("月份弹层：有报告的月份带主题色，点击报告后弹层保持打开并标记查看中", async () => {
    const previousItem: ReportListItemOut = {
      ...ITEM,
      report_id: "rpt_prev",
      period: PREVIOUS,
    };
    listReports.mockImplementation(async (query) => {
      if (query.period === PREVIOUS) return { items: [previousItem], next_cursor: null };
      return { items: [], next_cursor: null };
    });
    getReport.mockResolvedValue({ ...DETAIL, report_id: "rpt_prev", period: PREVIOUS });
    renderReports();

    fireEvent.click(await screen.findByRole("button", { name: /切换报告期间/ }));
    const cell = await screen.findByRole("gridcell", {
      name: periodLabel("monthly", PREVIOUS),
    });
    await waitFor(() => expect(cell.className).toContain("has-report"));
    expect(cell.className).not.toContain("is-viewing");

    fireEvent.click(cell);
    await waitFor(() =>
      expect(listReports).toHaveBeenCalledWith({ type: "monthly", period: PREVIOUS }),
    );
    const reportButton = await screen.findByRole("button", {
      name: /打开 .*已完成 报告/,
    });
    fireEvent.click(reportButton);
    await waitFor(() => expect(getReport).toHaveBeenCalledWith("rpt_prev"));

    // 选择报告查看详情不卸载/关闭 period 选择器。
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(
      screen.getByRole("grid", { name: `${periodYear(PREVIOUS)}年月份` }),
    ).toBeTruthy();
    expect(reportButton.className).toContain("is-viewing");
    expect(
      screen.getByRole("gridcell", { name: periodLabel("monthly", PREVIOUS) }).className,
    ).toContain("is-viewing");
  });

  it("默认不加载非当前月份，打开期间弹层才按年加载并显示 loading", async () => {
    const pending: Array<() => void> = [];
    listReports.mockImplementation((query) => {
      if (query.period && query.period !== CURRENT) {
        return new Promise((resolve) => {
          pending.push(() => resolve({ items: [], next_cursor: null }));
        });
      }
      return Promise.resolve({ items: [ITEM], next_cursor: null });
    });
    const otherCalls = () =>
      listReports.mock.calls.filter(
        ([query]) => Boolean(query.period) && query.period !== CURRENT,
      );
    renderReports();
    await screen.findByRole("heading", { name: "2026-05 月报" });
    expect(otherCalls()).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: /切换报告期间/ }));
    await waitFor(() => expect(otherCalls().length).toBeGreaterThan(0));
    expect(await screen.findByTestId("reports-period-loading")).toBeTruthy();

    await act(async () => {
      pending.splice(0).forEach((resolve) => resolve());
    });
    await waitFor(() => expect(screen.queryByTestId("reports-period-loading")).toBeNull());
  });

  it("切换年度时加载该年度月份并显示 loading", async () => {
    const prevYear = String(periodYear(CURRENT) - 1);
    listTrades.mockResolvedValue({
      items: [{ trade_date: `${prevYear}-01-05` }],
      next_cursor: null,
      has_more: false,
    } as never);
    const pending: Array<() => void> = [];
    listReports.mockImplementation((query) => {
      if (query.period && query.period.startsWith(prevYear)) {
        return new Promise((resolve) => {
          pending.push(() => resolve({ items: [], next_cursor: null }));
        });
      }
      return Promise.resolve({ items: [], next_cursor: null });
    });
    renderReports();
    await screen.findByText(/还没有 .*月报/);

    fireEvent.click(screen.getByRole("button", { name: /切换报告期间/ }));
    await screen.findByRole("grid", { name: `${periodYear(CURRENT)}年月份` });
    await waitFor(() => expect(screen.queryByTestId("reports-period-loading")).toBeNull());

    fireEvent.click(screen.getByRole("button", { name: "上一年" }));
    expect(await screen.findByTestId("reports-period-loading")).toBeTruthy();
    await waitFor(() =>
      expect(
        listReports.mock.calls.some(([query]) => query.period?.startsWith(prevYear + "-")),
      ).toBe(true),
    );
    await act(async () => {
      pending.splice(0).forEach((resolve) => resolve());
    });
    await waitFor(() => expect(screen.queryByTestId("reports-period-loading")).toBeNull());
  });

  it("年份弹层：首条账单前的年份不可选，起始年回到月份网格", async () => {
    listTrades.mockResolvedValue({
      items: [{ trade_date: "2021-10-29" }],
      next_cursor: null,
      has_more: false,
    } as never);
    renderReports();
    fireEvent.click(await screen.findByRole("button", { name: /切换报告期间/ }));
    fireEvent.click(await screen.findByRole("button", { name: /选择年份/ }));

    const firstYear = await screen.findByRole("gridcell", { name: "2021年" });
    expect((firstYear as HTMLButtonElement).disabled).toBe(false);

    fireEvent.click(firstYear);
    const grid = await screen.findByRole("grid", { name: "2021年月份" });
    expect(within(grid).getByRole("gridcell", { name: "2021年1月" })).toHaveProperty(
      "disabled",
      true,
    );
    expect(within(grid).getByRole("gridcell", { name: "2021年10月" })).toHaveProperty(
      "disabled",
      false,
    );
  });

  it("SSE done 后只做一次按需刷新，并提示、自动打开最新报告", async () => {
    const running: ReportListItemOut = {
      ...ITEM,
      report_id: "rpt_2",
      period: CURRENT,
      status: "running",
      preview: "",
    };
    const done: ReportListItemOut = { ...running, status: "succeeded" };
    const detail: ReportDetailOut = { ...DETAIL, report_id: "rpt_2", period: CURRENT };
    let nextItems: ReportListItemOut[] = [running];
    listReports.mockImplementation(async () => ({ items: nextItems, next_cursor: null }));
    getReport.mockResolvedValue(detail);
    let emitDone: (() => void) | null = null;
    reportEvents.mockImplementation(
      (_reportId: string, opts: { signal?: AbortSignal } = {}) =>
        (async function* () {
          await new Promise<void>((resolve) => {
            emitDone = resolve;
            opts.signal?.addEventListener("abort", () => resolve(), { once: true });
          });
          yield {
            id: "1",
            event: "done",
            data: {
              report_id: "rpt_2",
              period: CURRENT,
              status: "succeeded",
              turn_id: "trn_1",
              message: "报告生成完成",
              latest_message: "报告生成完成",
            },
          } satisfies ReportEvent;
        })(),
    );

    renderReports("/reports", { toaster: true });
    await waitFor(() => expect(reportEvents).toHaveBeenCalledWith("rpt_2", expect.anything()));
    await waitFor(() =>
      expect(listReports).toHaveBeenCalledWith({ type: "monthly", period: CURRENT }),
    );

    nextItems = [done];
    await act(async () => {
      emitDone?.();
    });

    expect(await screen.findByText(`月报 ${CURRENT} 生成完成。`)).toBeTruthy();
    expect(await screen.findByRole("heading", { name: `${CURRENT} 月报` })).toBeTruthy();
    expect(getReport).toHaveBeenCalledWith("rpt_2");
    // 生成完成自动打开最新报告：URL 同步写入 reportId。
    await waitFor(() => expect(urlState().reportId).toBe("rpt_2"));

    // 终态后不再有周期轮询：报告活动探测只应发生在首次加载/切换 tab（月报、年报各探一次）。
    const activityCalls = listReports.mock.calls.filter(
      ([query]) => query.limit === 1 && !query.period,
    );
    expect(activityCalls.map(([query]) => query.type).sort()).toEqual(["annual", "monthly"]);
  });

  it("报告页不创建 5s/30s 轮询定时器", async () => {
    const intervalSpy = vi.spyOn(window, "setInterval");
    renderReports();
    await screen.findByRole("heading", { name: "2026-05 月报" });

    const pollingTimers = intervalSpy.mock.calls.filter(
      ([, delay]) => delay === 5000 || delay === 30000,
    );
    expect(pollingTimers).toHaveLength(0);
  });

  it("存在生成中的报告时禁用生成按钮并显示正在生成的期间", async () => {
    const running: ReportListItemOut = {
      ...ITEM,
      report_id: "rpt_run",
      period: CURRENT,
      status: "running",
      preview: "",
    };
    listReports.mockResolvedValue({ items: [running], next_cursor: null });
    renderReports();

    const button = await screen.findByRole("button", { name: `生成中 ${CURRENT} 月报` });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(button.getAttribute("aria-busy")).toBe("true");
    expect(listReports).toHaveBeenCalledWith({ type: "monthly", limit: 1 });
    // 未收到 SSE queued 时展示「生成中」，不展示「排队中」。
    expect(screen.queryByText("排队中")).toBeNull();
  });

  it("正在生成月报时切换到年报，生成按钮仍显示生成中并禁用", async () => {
    const running: ReportListItemOut = {
      ...ITEM,
      report_id: "rpt_run",
      period: CURRENT,
      status: "running",
      preview: "",
    };
    listReports.mockImplementation(async (query) => ({
      items: query.type === "monthly" ? [running] : [],
      next_cursor: null,
    }));
    renderReports();
    await screen.findByRole("button", { name: `生成中 ${CURRENT} 月报` });

    fireEvent.click(screen.getByRole("tab", { name: "年报" }));

    const buttons = await screen.findAllByRole("button", { name: `生成中 ${CURRENT} 月报` });
    expect(buttons.every((button) => (button as HTMLButtonElement).disabled)).toBe(true);
    expect(createReport).not.toHaveBeenCalled();
  });

  it("正在生成年报时切换到月报，生成按钮仍显示生成中并禁用", async () => {
    const annualRunning: ReportListItemOut = {
      ...ITEM,
      report_id: "rpt_annual_run",
      type: "annual",
      period: currentPeriodOf("annual"),
      status: "running",
      preview: "",
    };
    listReports.mockImplementation(async (query) => ({
      items: query.type === "annual" && !query.period ? [annualRunning] : [],
      next_cursor: null,
    }));
    renderReports("/reports?type=annual");
    await screen.findAllByRole("button", {
      name: `生成中 ${currentPeriodOf("annual")} 年报`,
    });

    fireEvent.click(screen.getByRole("tab", { name: "月报" }));

    const buttons = await screen.findAllByRole("button", {
      name: `生成中 ${currentPeriodOf("annual")} 年报`,
    });
    expect(buttons.every((button) => (button as HTMLButtonElement).disabled)).toBe(true);
    expect(createReport).not.toHaveBeenCalled();
  });

  it("生成状态消息单行省略，hover 用 tooltip 显示完整内容", async () => {
    const running: ReportListItemOut = {
      ...ITEM,
      report_id: "rpt_msg",
      period: CURRENT,
      status: "running",
      preview: "",
    };
    listReports.mockResolvedValue({ items: [running], next_cursor: null });
    const longMessage = "正在汇总本期全部交易回合并按旗标归因，请稍候，这一步可能需要一些时间";
    reportEvents.mockImplementation(
      (_reportId: string, opts: { signal?: AbortSignal } = {}) =>
        (async function* () {
          yield {
            id: "1",
            event: "progress",
            data: {
              report_id: "rpt_msg",
              period: CURRENT,
              status: "running",
              progress: 40,
              latest_message: longMessage,
            },
          } satisfies ReportEvent;
          await new Promise<void>((resolve) => {
            opts.signal?.addEventListener("abort", () => resolve(), { once: true });
          });
        })(),
    );

    const user = userEvent.setup();
    renderReports();
    const message = await screen.findByText(longMessage);
    expect(message.className).toContain("reports-generation-message");

    await user.hover(message);
    const tooltip = await screen.findByRole("tooltip");
    expect(within(tooltip).getByText(longMessage)).toBeTruthy();
  });

  it("年报期间选择默认平铺年份，不出现月份", async () => {
    listTrades.mockResolvedValue({
      items: [{ trade_date: "2023-05-06" }],
      next_cursor: null,
      has_more: false,
    } as never);
    listReports.mockResolvedValue({ items: [], next_cursor: null });
    renderReports();

    fireEvent.click(await screen.findByRole("tab", { name: "年报" }));
    fireEvent.click(await screen.findByRole("button", { name: /切换报告期间/ }));

    // 年报没有月份维度：不出现月网格与月格子。
    expect(screen.queryByRole("grid", { name: /月份/ })).toBeNull();
    expect(screen.queryByRole("gridcell", { name: /月$/ })).toBeNull();

    // 默认即「年份平铺」：一次展示全部可选年份。
    const flat = await screen.findByRole("grid", { name: "全部可选年份" });
    expect(within(flat).getAllByRole("gridcell").map((cell) => cell.textContent)).toEqual([
      "2026",
      "2025",
      "2024",
      "2023",
    ]);

    fireEvent.click(within(flat).getByRole("gridcell", { name: "2023年" }));
    await waitFor(() =>
      expect(listReports).toHaveBeenCalledWith({ type: "annual", period: "2023" }),
    );
  });

  it("模板编辑器加载默认模板并带 If-Match 保存；冲突时提示刷新", async () => {
    putTemplate.mockRejectedValueOnce({
      type: "about:blank",
      title: "Conflict",
      status: 412,
      detail: "stale",
      code: "PROMPT_TEMPLATE_CONFLICT",
      user_message: "模板已被修改",
      what_to_do: "刷新后重试",
      retryable: false,
      request_id: "req_1",
    });
    renderReports();
    await screen.findByRole("heading", { name: "2026-05 月报" });

    fireEvent.click(screen.getByRole("button", { name: "编辑月报模板" }));
    const editor = (await screen.findByLabelText("模板正文")) as HTMLTextAreaElement;
    expect(editor.value).toContain("load_report");

    fireEvent.change(editor, { target: { value: "# 新模板\n对比上期。" } });
    fireEvent.click(screen.getByRole("button", { name: "保存模板" }));

    await waitFor(() => expect(putTemplate).toHaveBeenCalled());
    expect(putTemplate).toHaveBeenCalledWith(
      "report",
      "monthly",
      { content: "# 新模板\n对比上期。" },
      TEMPLATE.content_hash,
    );
    expect(await screen.findByText(/模板已被其他标签页修改/)).toBeTruthy();
  });

  it("自动报告开启时展示提示；年报标签切换拉取 annual 列表", async () => {
    autoStatus.mockResolvedValue({
      ...STATUS_OFF,
      enabled: { monthly_enabled: true, annual_enabled: false },
    });
    renderReports();
    expect(await screen.findByText("自动生成：月报已开启")).toBeTruthy();

    fireEvent.click(screen.getByRole("tab", { name: "年报" }));
    await waitFor(() =>
      expect(listReports).toHaveBeenCalledWith({
        type: "annual",
        period: currentPeriodOf("annual"),
      }),
    );
  });

  it("生成过程明细可展开工具/模型调用，展示入参、结果与 token 估算", async () => {
    getTrace.mockResolvedValue(TRACE_WITH_CALLS);
    renderReports();

    await screen.findByRole("heading", { name: "2026-05 月报" });
    fireEvent.click(screen.getByText("生成过程（工具与模型调用）"));

    fireEvent.click(screen.getByText(/工具 · load_report/));
    expect(screen.getByText(/"period": "2026-05"/)).toBeTruthy();
    expect(screen.getByText("约 64 tokens")).toBeTruthy();
    expect(screen.getAllByText(/42ms/).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByText(/模型 · compose/));
    expect(screen.getByText(/"content": "写月报"/)).toBeTruthy();
    expect(screen.getByText(/"content": "月报正文"/)).toBeTruthy();
    expect(screen.getByText("280")).toBeTruthy();
    expect(screen.getByText("76")).toBeTruthy();
    expect(screen.getByText("356")).toBeTruthy();
  });

  it("选中报告把 reportId 写入 URL，且用 replace 不新增历史", async () => {
    const previousItem: ReportListItemOut = { ...ITEM, report_id: "rpt_prev", period: PREVIOUS };
    listReports.mockImplementation(async (query) => {
      if (query.period === PREVIOUS) return { items: [previousItem], next_cursor: null };
      return { items: [], next_cursor: null };
    });
    getReport.mockResolvedValue({ ...DETAIL, report_id: "rpt_prev", period: PREVIOUS });
    renderReports();

    fireEvent.click(await screen.findByRole("button", { name: /切换报告期间/ }));
    fireEvent.click(
      await screen.findByRole("gridcell", { name: periodLabel("monthly", PREVIOUS) }),
    );
    fireEvent.click(await screen.findByRole("button", { name: /打开 .*已完成 报告/ }));

    await waitFor(() => expect(urlState().reportId).toBe("rpt_prev"));
    expect(urlState().navigationType).toBe("REPLACE");
    // 选报告只改 reportId，不写无关参数。
    expect(urlState().type).toBe("");
  });

  it("切换月报/年报写入 type 并清空 reportId", async () => {
    listReports.mockImplementation(async (query) => {
      if (query.type === "annual") return { items: [], next_cursor: null };
      return { items: [ITEM], next_cursor: null };
    });
    renderReports("/reports?type=monthly&reportId=rpt_1");
    await screen.findByRole("heading", { name: "2026-05 月报" });
    await waitFor(() => expect(urlState().reportId).toBe("rpt_1"));

    fireEvent.click(screen.getByRole("tab", { name: "年报" }));

    await waitFor(() => expect(urlState().type).toBe("annual"));
    expect(urlState().reportId).toBe("");
    expect(urlState().navigationType).toBe("REPLACE");
    expect(listReports).toHaveBeenCalledWith({
      type: "annual",
      period: currentPeriodOf("annual"),
    });
  });

  it("打开与切换 tab 时先展示 loading，接口返回后才显示空态", async () => {
    const pending: Array<() => void> = [];
    listReports.mockImplementation(
      () =>
        new Promise((resolve) => {
          pending.push(() => resolve({ items: [], next_cursor: null }));
        }),
    );
    const flush = () => pending.splice(0).forEach((resolve) => resolve());

    renderReports("/reports?type=monthly");
    expect(screen.getAllByText("加载报告列表…").length).toBeGreaterThan(0);
    expect(screen.queryByText(/还没有 .*月报/)).toBeNull();

    await act(async () => flush());
    await waitFor(() => expect(screen.getByText(/还没有 .*月报/)).toBeTruthy());
    expect(screen.queryAllByText("加载报告列表…")).toHaveLength(0);

    fireEvent.click(screen.getByRole("tab", { name: "年报" }));
    expect(screen.getAllByText("加载报告列表…").length).toBeGreaterThan(0);
    expect(screen.queryByText(/还没有 .*年报/)).toBeNull();

    await act(async () => flush());
    await waitFor(() => expect(screen.getByText(/还没有 .*年报/)).toBeTruthy());
  });

  it("数据加载自动选中最新报告时同样写 URL", async () => {
    renderReports();
    await screen.findByRole("heading", { name: "2026-05 月报" });

    await waitFor(() => expect(urlState().reportId).toBe("rpt_1"));
    expect(urlState().navigationType).toBe("REPLACE");
  });

  it("初始 URL 带 type/reportId 时恢复对应 tab 与报告", async () => {
    const annualDetail: ReportDetailOut = {
      ...DETAIL,
      report_id: "rpt_annual",
      type: "annual",
      period: "2025",
    };
    getReport.mockResolvedValue(annualDetail);
    listReports.mockImplementation(async (query) => {
      if (query.type === "annual" && query.period === "2025") {
        return { items: [{ ...ITEM, report_id: "rpt_annual", type: "annual", period: "2025" }], next_cursor: null };
      }
      return { items: [], next_cursor: null };
    });

    renderReports("/reports?type=annual&reportId=rpt_annual");

    expect(await screen.findByRole("heading", { name: "2025 年报" })).toBeTruthy();
    expect(getReport).toHaveBeenCalledWith("rpt_annual");
    expect(listReports).toHaveBeenCalledWith({ type: "annual", period: "2025" });
    expect(screen.getByRole("tab", { name: "年报" }).getAttribute("aria-selected")).toBe("true");
    expect(urlState().type).toBe("annual");
    expect(urlState().reportId).toBe("rpt_annual");
  });

  it("非法 reportId 回退默认期间且不展示错误", async () => {
    getReport.mockRejectedValueOnce({
      type: "about:blank",
      title: "Not Found",
      status: 404,
      detail: "report 不存在",
      code: "NOT_FOUND",
      user_message: "报告不存在。",
      what_to_do: "请刷新后重试。",
      retryable: false,
      request_id: "req_404",
    });

    renderReports("/reports?reportId=rpt_missing");

    expect(await screen.findByRole("heading", { name: "2026-05 月报" })).toBeTruthy();
    await waitFor(() => expect(urlState().reportId).toBe("rpt_1"));
    expect(listReports).toHaveBeenCalledWith({ type: "monthly", period: CURRENT });
    expect(screen.queryByText("报告不存在。")).toBeNull();
  });
});

/** 分享卡：创建 / 回显 / 撤销确认 / 撤销后重生成 / 失败重试。 */
describe("Reports 分享卡", () => {
  function stubClipboard() {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    return writeText;
  }

  afterEach(() => {
    Reflect.deleteProperty(navigator, "clipboard");
  });

  async function openShareCard() {
    const region = await screen.findByRole("region", { name: "报告分享" });
    fireEvent.click(
      within(region).getByRole("button", { name: /生成分享链接|查看分享链接/ }),
    );
    return region;
  }

  async function clickCreateInPopover() {
    const buttons = await screen.findAllByRole("button", { name: "生成分享链接" });
    fireEvent.click(buttons[buttons.length - 1]);
  }

  it("无活跃链接：生成后展示完整 URL 并自动复制", async () => {
    const writeText = stubClipboard();
    renderReports("/reports", { toaster: true });
    await screen.findByRole("heading", { name: "2026-05 月报" });
    await openShareCard();

    await clickCreateInPopover();

    await waitFor(() => expect(createReportShare).toHaveBeenCalledTimes(1));
    expect(createReportShare).toHaveBeenCalledWith("rpt_1", expect.any(String));
    expect(await screen.findByDisplayValue(SHARE.url)).toBeTruthy();
    expect(writeText).toHaveBeenCalledWith(SHARE.url);
    expect(screen.getByText(/分享内容安全/)).toBeTruthy();
    expect(await screen.findByText("分享链接已生成，已复制。")).toBeTruthy();
  });

  it("图片分享：调用截图接口并下载 PNG", async () => {
    getReportShare.mockResolvedValue({ share: SHARE });
    screenshotShare.mockResolvedValue(new Blob(["png"], { type: "image/png" }));
    const createObjectURL = vi.fn(() => "blob:mock-share-image");
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      writable: true,
      value: createObjectURL,
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      writable: true,
      value: revokeObjectURL,
    });
    const downloads: Array<{ download: string; href: string }> = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      downloads.push({ download: this.download, href: this.href });
    });
    vi.spyOn(Date, "now").mockReturnValue(1_798_466_468_000);
    const previousTitle = document.title;
    document.title = "报告 · 交易复盘";
    try {
      renderReports();
      await screen.findByRole("heading", { name: "2026-05 月报" });
      await openShareCard();

      const imageButton = await screen.findByRole("button", { name: "图片分享" });
      expect(imageButton.querySelector("svg")).toBeTruthy();
      fireEvent.click(imageButton);

      await waitFor(() =>
        expect(screenshotShare).toHaveBeenCalledWith({ url: SHARE.url, device: "desktop" }),
      );
      await waitFor(() => expect(downloads).toHaveLength(1));
      expect(downloads[0]).toEqual({
        download: "报告 · 交易复盘_1798466468000.png",
        href: "blob:mock-share-image",
      });
      expect(createObjectURL).toHaveBeenCalledTimes(1);
      expect(revokeObjectURL).toHaveBeenCalledWith("blob:mock-share-image");
    } finally {
      document.title = previousTitle;
    }
  });

  it("图片分享：移动端以 440 设备宽度参数请求截图", async () => {
    getReportShare.mockResolvedValue({ share: SHARE });
    screenshotShare.mockResolvedValue(new Blob(["png"], { type: "image/png" }));
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      writable: true,
      value: vi.fn(() => "blob:mock-share-image"),
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      writable: true,
      value: vi.fn(),
    });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const originalMatchMedia = window.matchMedia;
    window.matchMedia = ((query: string) => ({
      matches: query === "(pointer: coarse)",
    })) as unknown as typeof window.matchMedia;
    try {
      renderReports();
      await screen.findByRole("heading", { name: "2026-05 月报" });
      await openShareCard();
      fireEvent.click(await screen.findByRole("button", { name: "图片分享" }));

      await waitFor(() =>
        expect(screenshotShare).toHaveBeenCalledWith({ url: SHARE.url, device: "mobile" }),
      );
    } finally {
      window.matchMedia = originalMatchMedia;
    }
  });

  it("已有活跃链接：打开时回显创建时间、URL 与撤销按钮", async () => {
    getReportShare.mockResolvedValue({ share: SHARE });
    renderReports();
    await screen.findByRole("heading", { name: "2026-05 月报" });
    await openShareCard();

    expect(await screen.findByDisplayValue(SHARE.url)).toBeTruthy();
    expect(screen.getByText(/分享内容安全/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "撤销分享" })).toBeTruthy();
    expect(
      within(screen.getByRole("region", { name: "报告分享" })).getByRole("button", {
        name: "查看分享链接",
      }),
    ).toBeTruthy();
    expect(getReportShare).toHaveBeenCalledWith("rpt_1");
  });

  it("撤销需二次确认；取消后链接保留", async () => {
    getReportShare.mockResolvedValue({ share: SHARE });
    renderReports();
    await screen.findByRole("heading", { name: "2026-05 月报" });
    await openShareCard();

    fireEvent.click(await screen.findByRole("button", { name: "撤销分享" }));
    expect(await screen.findByRole("alertdialog")).toBeTruthy();
    expect(screen.getByText("撤销这个分享链接？")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "取消" }));

    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(screen.getByDisplayValue(SHARE.url)).toBeTruthy();
    expect(revokeReportShare).not.toHaveBeenCalled();
  });

  it("确认撤销后提示失效并可再次生成", async () => {
    getReportShare.mockResolvedValue({ share: SHARE });
    renderReports("/reports", { toaster: true });
    await screen.findByRole("heading", { name: "2026-05 月报" });
    await openShareCard();

    fireEvent.click(await screen.findByRole("button", { name: "撤销分享" }));
    fireEvent.click(await screen.findByRole("button", { name: "确认撤销" }));

    await waitFor(() => expect(revokeReportShare).toHaveBeenCalledWith("shr_1"));
    expect(await screen.findByText("上一版链接已失效，可重新生成。")).toBeTruthy();
    expect(screen.getByText("分享链接已撤销，可随时重新生成。")).toBeTruthy();
    expect(screen.queryByDisplayValue(SHARE.url)).toBeNull();
    expect(
      within(screen.getByRole("region", { name: "报告分享" })).getAllByRole("button", {
        name: "生成分享链接",
      }).length,
    ).toBeGreaterThan(0);

    await clickCreateInPopover();
    await waitFor(() => expect(createReportShare).toHaveBeenCalledTimes(1));
    expect(await screen.findByDisplayValue(SHARE.url)).toBeTruthy();
  });

  it("撤销失败留在确认弹层内报错，重试成功后生效", async () => {
    getReportShare.mockResolvedValue({ share: SHARE });
    revokeReportShare.mockRejectedValueOnce({
      type: "about:blank",
      title: "Network error",
      status: 0,
      detail: "网络失败",
      code: "NETWORK_ERROR",
      user_message: "网络连接失败。",
      what_to_do: "请重试。",
      retryable: true,
      request_id: "",
    });
    renderReports();
    await screen.findByRole("heading", { name: "2026-05 月报" });
    await openShareCard();

    fireEvent.click(await screen.findByRole("button", { name: "撤销分享" }));
    fireEvent.click(await screen.findByRole("button", { name: "确认撤销" }));

    expect(await screen.findByText("网络连接失败。")).toBeTruthy();
    expect(screen.getByRole("alertdialog")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "确认撤销" }));
    await waitFor(() => expect(revokeReportShare).toHaveBeenCalledTimes(2));
    expect(await screen.findByText("上一版链接已失效，可重新生成。")).toBeTruthy();
  });

  it("没有已生成报告时禁用生成链接按钮并说明原因", async () => {
    listReports.mockResolvedValue({ items: [], next_cursor: null });
    renderReports();
    const region = await screen.findByRole("region", { name: "报告分享" });
    const trigger = within(region).getByRole("button", { name: "生成分享链接" });
    expect((trigger as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("打开一份已生成的报告后可生成链接。")).toBeTruthy();
    expect(getReportShare).not.toHaveBeenCalled();
  });
});
