import { StrictMode, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ReportEvent } from "@sa/api-client";
import { api } from "../client";
import {
  ReportGenerationProvider,
  ReportGenerationStatus,
  useReportGeneration,
} from "./reportGeneration";

vi.mock("../client", () => ({
  api: {
    reports: {
      events: vi.fn(),
    },
  },
}));

const reportEvents = vi.mocked(api.reports.events);

/** 可手动推送事件的 SSE 源：同一测试内所有连接共享一个队列。 */
function createSseSource() {
  const queue: ReportEvent[] = [];
  let wake: (() => void) | null = null;
  let closed = false;
  return {
    push(event: ReportEvent): void {
      queue.push(event);
      wake?.();
      wake = null;
    },
    stream(_reportId: string, opts: { signal?: AbortSignal } = {}): AsyncGenerator<
      ReportEvent,
      void,
      void
    > {
      return (async function* () {
        const onAbort = (): void => {
          closed = true;
          wake?.();
          wake = null;
        };
        opts.signal?.addEventListener("abort", onAbort, { once: true });
        try {
          while (!closed) {
            if (queue.length === 0) {
              await new Promise<void>((resolve) => {
                wake = resolve;
              });
              continue;
            }
            const next = queue.shift();
            if (next) yield next;
          }
        } finally {
          opts.signal?.removeEventListener("abort", onAbort);
        }
      })();
    },
  };
}

function Probe() {
  const { summary, track } = useReportGeneration();
  const [visible, setVisible] = useState(true);
  return (
    <div>
      <button
        type="button"
        onClick={() => track({ reportId: "rpt_1", type: "monthly", period: "2026-11" })}
      >
        track
      </button>
      <button type="button" onClick={() => setVisible((prev) => !prev)}>
        toggle
      </button>
      {visible ? (
        <>
          <span data-testid="summary-label">{summary?.label ?? "-"}</span>
          <span data-testid="summary-message">{summary?.message ?? "-"}</span>
          <ReportGenerationStatus />
        </>
      ) : null}
    </div>
  );
}

const queued: ReportEvent = {
  id: "1",
  event: "progress",
  data: {
    report_id: "rpt_1",
    period: "2026-11",
    seq: 1,
    progress: 0,
    stage: "queued",
    message: null,
    latest_message: null,
    status: "pending",
  },
};

const started: ReportEvent = {
  id: "2",
  event: "step",
  data: {
    report_id: "rpt_1",
    period: "2026-11",
    seq: 2,
    kind: "tool.call.succeeded",
    phase: "execute",
    payload: {},
    message: "取数完成：复盘报告",
    latest_message: "取数完成：复盘报告",
    status: "running",
    at: "2026-12-15T08:30:00Z",
  },
};

const done: ReportEvent = {
  id: "3",
  event: "done",
  data: {
    report_id: "rpt_1",
    period: "2026-11",
    status: "succeeded",
    turn_id: "trn_1",
    message: "报告生成完成",
    latest_message: "报告生成完成",
  },
};

beforeEach(() => {
  reportEvents.mockReset();
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("ReportGenerationProvider", () => {
  it("queued 才显示排队中；步骤事件后显示生成中并只保留最新一条文案", async () => {
    const source = createSseSource();
    reportEvents.mockImplementation(source.stream);
    render(
      <ReportGenerationProvider>
        <Probe />
      </ReportGenerationProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "track" }));
    await vi.waitFor(() => expect(reportEvents).toHaveBeenCalledTimes(1));

    await act(async () => source.push(queued));
    expect((await screen.findByTestId("summary-label")).textContent).toBe("排队中");

    await act(async () => source.push(started));
    expect((await screen.findByTestId("summary-label")).textContent).toBe("生成中");
    expect(screen.getByTestId("summary-message").textContent).toBe("取数完成：复盘报告");
    // 摘要只渲染最新一条，不累加历史事件。
    expect(within(screen.getByRole("status")).getAllByText(/正在取数|取数完成/)).toHaveLength(1);
  });

  it("摘要状态在 popover/消费者卸载重建后仍保留最新值", async () => {
    const source = createSseSource();
    reportEvents.mockImplementation(source.stream);
    render(
      <ReportGenerationProvider>
        <Probe />
      </ReportGenerationProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "track" }));
    await vi.waitFor(() => expect(reportEvents).toHaveBeenCalledTimes(1));
    await act(async () => source.push(queued));
    expect((await screen.findByTestId("summary-label")).textContent).toBe("排队中");

    fireEvent.click(screen.getByRole("button", { name: "toggle" }));
    expect(screen.queryByText("排队中")).toBeNull();
    await act(async () => source.push(started));

    fireEvent.click(screen.getByRole("button", { name: "toggle" }));
    expect((await screen.findByTestId("summary-label")).textContent).toBe("生成中");
    expect(screen.getByTestId("summary-message").textContent).toBe("取数完成：复盘报告");
  });

  it("done 后摘要显示已完成与终态文案", async () => {
    const source = createSseSource();
    reportEvents.mockImplementation(source.stream);
    render(
      <ReportGenerationProvider>
        <Probe />
      </ReportGenerationProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "track" }));
    await vi.waitFor(() => expect(reportEvents).toHaveBeenCalledTimes(1));
    await act(async () => source.push(started));
    await act(async () => source.push(done));

    expect((await screen.findByTestId("summary-label")).textContent).toBe("已完成");
    expect(screen.getByTestId("summary-message").textContent).toBe("报告生成完成");
  });

  it("error 后摘要显示失败与后端 user_message", async () => {
    const source = createSseSource();
    reportEvents.mockImplementation(source.stream);
    render(
      <ReportGenerationProvider>
        <Probe />
      </ReportGenerationProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "track" }));
    await vi.waitFor(() => expect(reportEvents).toHaveBeenCalledTimes(1));
    await act(async () =>
      source.push({
        id: "4",
        event: "error",
        data: {
          report_id: "rpt_1",
          period: "2026-11",
          status: "failed",
          code: "LLM_ERROR",
          user_message: "报告生成失败，请稍后重试",
          what_to_do: "重新发起生成",
          retryable: true,
          message: "报告生成失败",
        },
      }),
    );

    expect((await screen.findByTestId("summary-label")).textContent).toBe("失败");
    expect(screen.getByTestId("summary-message").textContent).toBe("报告生成失败，请稍后重试");
  });

  it("StrictMode 双挂载只建立一次 events 连接（不留下被取消的重复请求）", async () => {
    const source = createSseSource();
    reportEvents.mockImplementation(source.stream);
    render(
      <StrictMode>
        <ReportGenerationProvider>
          <Probe />
        </ReportGenerationProvider>
      </StrictMode>,
    );

    fireEvent.click(screen.getByRole("button", { name: "track" }));
    await vi.waitFor(() => expect(reportEvents).toHaveBeenCalledTimes(1));
    // 给「第一次挂载 → 清理 → 再挂载」留出时间，确认没有再发第二条 events。
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(reportEvents).toHaveBeenCalledTimes(1);
  });
});
