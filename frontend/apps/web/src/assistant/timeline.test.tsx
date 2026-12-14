import { afterEach, describe, expect, it } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ChatTimelineEventOut, ChatTraceOut } from "@sa/api-client";
import { TimelineList, TraceDetailTimeline } from "./timeline";

afterEach(() => cleanup());

function event(
  seq: number,
  kind: string,
  payload: Record<string, unknown> = {},
  callId?: string,
): ChatTimelineEventOut {
  return {
    seq,
    kind,
    phase: "execute",
    call_id: callId,
    at: "2026-11-21T10:00:00Z",
    payload,
  };
}

describe("TimelineList", () => {
  it("按事件渲染内部/外部工具与下一步模型思考", () => {
    render(
      <TimelineList
        events={[
          event(1, "tool.call.started", { title: "流水查询", source: "builtin" }, "call_1"),
          event(2, "tool.call.succeeded", { title: "流水查询", row_count: 2 }, "call_1"),
          event(3, "model.thinking.started", { purpose: "plan" }),
          event(4, "model.thinking.completed", { purpose: "plan", status: "ok" }),
          event(5, "tool.call.started", { title: "实时行情", source: "mcp" }, "call_2"),
        ]}
      />,
    );
    expect(screen.getByText("正在调用内部工具：流水查询")).toBeTruthy();
    expect(screen.getByText("流水查询调用成功（2 行）")).toBeTruthy();
    expect(screen.getByText("下一步 · 模型正在思考")).toBeTruthy();
    expect(screen.getByText("下一步 · 正在调用外部工具：实时行情")).toBeTruthy();
  });

  it("失败事件带错误文案", () => {
    render(
      <TimelineList
        events={[
          event(1, "tool.call.failed", {
            title: "实时行情",
            source: "mcp",
            error_message: "认证失败",
          }),
        ]}
      />,
    );
    expect(screen.getByText("实时行情调用失败：认证失败")).toBeTruthy();
  });
});

const TRACE: ChatTraceOut = {
  turn: {},
  events: [
    event(1, "plan.started", {}, undefined),
    {
      ...event(2, "tool.call.succeeded", { title: "资产表", row_count: 1 }),
      at: "2026-11-21T10:00:03Z",
    },
    {
      ...event(3, "turn.completed", { total_ms: 6000 }),
      at: "2026-11-21T10:00:06Z",
    },
  ],
  tool_calls: [
    {
      id: "call_1",
      seq: 1,
      tool: "assets_query",
      args: { period: "2026-05" },
      result: { rows: [{ symbol: "600519" }] },
      status: "ok",
      row_count: 1,
      result_bytes: 512,
      result_tokens: 128,
      latency_ms: 35,
      retry_count: 2,
      created_at: "2026-11-21T10:00:01Z",
    },
  ],
  llm_calls: [
    {
      id: "llm_1",
      seq: 1,
      purpose: "compose",
      provider: "zhipu",
      model: "glm-4-flash",
      prompt_version: "report.compose.v1",
      request: { messages: [{ role: "user", content: "写月报" }] },
      response: { choices: [{ message: { content: "月报正文" } }] },
      prompt_tokens_estimated: 200,
      prompt_tokens: 190,
      completion_tokens_estimated: 50,
      completion_tokens: 48,
      total_tokens: 238,
      latency_ms: 900,
      retry_count: 1,
      status: "ok",
      created_at: "2026-11-21T10:00:04Z",
    },
  ],
};

describe("TraceDetailTimeline", () => {
  it("按时间合并 events、工具与模型调用，并展示 token 估算/实际 usage", () => {
    render(<TraceDetailTimeline trace={TRACE} />);

    const items = screen.getAllByRole("listitem");
    expect(items).toHaveLength(5);
    expect(items[1].textContent).toContain("工具 · assets_query");
    expect(items[3].textContent).toContain("模型 · compose · zhipu/glm-4-flash");

    fireEvent.click(within(items[1]).getByText(/工具 · assets_query/));
    expect(within(items[1]).getByText(/"period": "2026-05"/)).toBeTruthy();
    expect(within(items[1]).getByText(/"symbol": "600519"/)).toBeTruthy();
    expect(within(items[1]).getByText("约 128 tokens")).toBeTruthy();
    expect(within(items[1]).getAllByText(/35ms/).length).toBeGreaterThan(0);
    expect(within(items[1]).getAllByText(/2 次/).length).toBeGreaterThan(0);

    fireEvent.click(within(items[3]).getByText(/模型 · compose/));
    expect(within(items[3]).getByText(/"content": "写月报"/)).toBeTruthy();
    expect(within(items[3]).getByText(/"content": "月报正文"/)).toBeTruthy();
    expect(within(items[3]).getByText("≈200（实际 190）")).toBeTruthy();
    expect(within(items[3]).getByText("≈50（实际 48）")).toBeTruthy();
    expect(within(items[3]).getByText("238")).toBeTruthy();
  });

  it("失败调用展示错误信息与错误码", () => {
    render(
      <TraceDetailTimeline
        trace={{
          turn: {},
          events: [],
          tool_calls: [
            {
              id: "call_err",
              seq: 1,
              tool: "rounds_query",
              status: "error",
              error_code: "TOOL_TIMEOUT",
              error_message: "工具超时",
              retry_count: 3,
              latency_ms: 1200,
            },
          ],
          llm_calls: [],
        }}
      />,
    );

    expect(screen.getAllByText("工具超时").length).toBeGreaterThan(0);
    fireEvent.click(screen.getByText(/工具 · rounds_query/));
    expect(screen.getByText("TOOL_TIMEOUT")).toBeTruthy();
    expect(screen.getAllByText(/3 次/).length).toBeGreaterThan(0);
  });

  it("旧数据的新字段为 null/0 时降级展示，不把缺失误报为 0", () => {
    render(
      <TraceDetailTimeline
        trace={{
          turn: {},
          events: [],
          tool_calls: [
            {
              id: "call_old",
              seq: 1,
              tool: "assets_query",
              status: "ok",
              retry_count: 0,
              latency_ms: 0,
              result_bytes: 0,
              result_tokens: 0,
              args: null,
              result: null,
            },
          ],
          llm_calls: [
            {
              id: "llm_old",
              seq: 1,
              purpose: "compose",
              status: "ok",
              prompt_tokens_estimated: 0,
              prompt_tokens: 0,
              completion_tokens_estimated: null,
              completion_tokens: 0,
              total_tokens: 0,
              retry_count: 0,
              latency_ms: 0,
            },
          ],
        }}
      />,
    );

    fireEvent.click(screen.getByText(/工具 · assets_query/));
    fireEvent.click(screen.getByText(/模型 · compose/));
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
    expect(screen.queryByText("0ms")).toBeNull();
    expect(screen.queryByText("0 次")).toBeNull();
    expect(screen.queryByText("≈0")).toBeNull();
  });

  it("没有 events 与调用时显示无过程记录", () => {
    render(<TraceDetailTimeline trace={{ turn: {} }} />);
    expect(screen.getByText("无过程记录。")).toBeTruthy();
  });
});
