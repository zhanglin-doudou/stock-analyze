import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type {
  ChatTraceOut,
  ReportAutoStatusOut,
  ReportDetailOut,
  ReportListItemOut,
  ReportTemplateOut,
} from "@sa/api-client";
import { Reports } from "./Reports";
import { api } from "../client";
import { Toaster } from "../ui/Toast";

vi.mock("../client", () => ({
  api: {
    reports: {
      list: vi.fn(),
      get: vi.fn(),
      create: vi.fn(),
      autoStatus: vi.fn(),
    },
    reportTemplates: {
      get: vi.fn(),
      put: vi.fn(),
      revert: vi.fn(),
    },
    chat: {
      getTrace: vi.fn(),
    },
  },
}));

const listReports = vi.mocked(api.reports.list);
const getReport = vi.mocked(api.reports.get);
const createReport = vi.mocked(api.reports.create);
const autoStatus = vi.mocked(api.reports.autoStatus);
const getTemplate = vi.mocked(api.reportTemplates.get);
const putTemplate = vi.mocked(api.reportTemplates.put);
const revertTemplate = vi.mocked(api.reportTemplates.revert);
const getTrace = vi.mocked(api.chat.getTrace);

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

const TEMPLATE: ReportTemplateOut = {
  type: "monthly",
  content: "# 月报\n请调用 load_report 对比上期。",
  skill_hash: "sha256:" + "b".repeat(64),
  is_default: true,
};

const TRACE = {
  turn: { id: "trn_1", status: "succeeded" },
  events: [{ kind: "report.started", seq: 1, stage: "start", payload: {} }],
  tool_calls: [],
  llm_calls: [],
} as unknown as ChatTraceOut;

const STATUS_OFF: ReportAutoStatusOut = {
  enabled: { monthly_enabled: false, annual_enabled: false },
  next_triggers: [],
  last_tick_at: null,
  last_missed: null,
};

beforeEach(() => {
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
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

describe("Reports", () => {
  it("列表渲染并在点击后展示 Markdown 正文与生成过程", async () => {
    render(<Reports />);
    const card = await screen.findByRole("button", { name: /2026-05/ });
    expect(screen.getByText("已完成")).toBeTruthy();

    fireEvent.click(card);
    expect(await screen.findByRole("heading", { name: "2026-05 月报" })).toBeTruthy();
    expect(screen.getByText("收益平稳")).toBeTruthy();
    expect(screen.getByText("数据截至 2026-05-29")).toBeTruthy();
    expect(await screen.findByText(/生成过程/)).toBeTruthy();
    expect(getTrace).toHaveBeenCalledWith("trn_1");
  });

  it("空态生成调用 API-039（type/period + 幂等键）", async () => {
    listReports.mockResolvedValue({ items: [], next_cursor: null });
    render(
      <>
        <Reports />
        <Toaster />
      </>,
    );
    fireEvent.click(await screen.findByRole("button", { name: /生成本期月报/ }));

    await waitFor(() => expect(createReport).toHaveBeenCalledTimes(1));
    expect(createReport).toHaveBeenCalledWith(
      { type: "monthly", period: expect.stringMatching(/^\d{4}-\d{2}$/) },
      expect.any(String),
    );
    expect(await screen.findByText(/已开始生成/)).toBeTruthy();
  });

  it("模板编辑器加载默认模板并带 If-Match 保存；冲突时提示刷新", async () => {
    putTemplate.mockRejectedValueOnce({
      type: "about:blank",
      title: "Conflict",
      status: 412,
      detail: "stale",
      code: "REPORT_TEMPLATE_CONFLICT",
      user_message: "模板已被修改",
      what_to_do: "刷新后重试",
      retryable: false,
      request_id: "req_1",
    });
    render(<Reports />);
    await screen.findByRole("button", { name: /2026-05/ });

    fireEvent.click(screen.getByRole("button", { name: "编辑月报模板" }));
    const editor = (await screen.findByLabelText("模板正文")) as HTMLTextAreaElement;
    expect(editor.value).toContain("load_report");

    fireEvent.change(editor, { target: { value: "# 新模板\n对比上期。" } });
    fireEvent.click(screen.getByRole("button", { name: "保存模板" }));

    await waitFor(() => expect(putTemplate).toHaveBeenCalled());
    expect(putTemplate).toHaveBeenCalledWith(
      "monthly",
      { content: "# 新模板\n对比上期。" },
      TEMPLATE.skill_hash,
    );
    expect(await screen.findByText(/模板已被其他标签页修改/)).toBeTruthy();
  });

  it("轮询发现生成完成后提示并自动切换到最新报告详情", async () => {
    const running: ReportListItemOut = {
      ...ITEM,
      report_id: "rpt_2",
      period: "2026-06",
      status: "running",
      preview: "",
    };
    const done: ReportListItemOut = { ...running, status: "succeeded" };
    const detail: ReportDetailOut = { ...DETAIL, report_id: "rpt_2", period: "2026-06" };
    listReports
      .mockResolvedValueOnce({ items: [running], next_cursor: null })
      .mockResolvedValue({ items: [done], next_cursor: null });
    getReport.mockResolvedValue(detail);
    const intervalSpy = vi.spyOn(window, "setInterval");

    render(
      <>
        <Reports />
        <Toaster />
      </>,
    );
    await screen.findAllByText("生成中");

    const poll = intervalSpy.mock.calls.find((call) => call[1] === 5000)?.[0] as
      | (() => void)
      | undefined;
    expect(poll).toBeTruthy();
    await act(async () => {
      poll?.();
    });

    expect(await screen.findByText("月报 2026-06 生成完成。")).toBeTruthy();
    expect(await screen.findByRole("heading", { name: "2026-06 月报" })).toBeTruthy();
    expect(getReport).toHaveBeenCalledWith("rpt_2");
  });

  it("自动报告开启时展示提示；年报标签切换拉取 annual 列表", async () => {
    autoStatus.mockResolvedValue({
      ...STATUS_OFF,
      enabled: { monthly_enabled: true, annual_enabled: false },
    });
    render(<Reports />);
    expect(await screen.findByText("自动生成：月报已开启")).toBeTruthy();

    fireEvent.click(screen.getByRole("tab", { name: "年报" }));
    await waitFor(() => expect(listReports).toHaveBeenLastCalledWith({ type: "annual" }));
  });
});
