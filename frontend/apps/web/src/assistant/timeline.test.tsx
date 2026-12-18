import { afterEach, describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ChatTimelineEventOut, ChatTraceOut } from "@sa/api-client";
import { TimelineList, TraceDetailTimeline, ExecutionProcess } from "./timeline";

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
  it("按事件渲染内部/外部工具与下一步模型思考（按 purpose 区分文案）", () => {
    render(
      <TimelineList
        events={[
          event(1, "tool.call.started", { title: "流水查询", source: "builtin" }, "call_1"),
          event(2, "tool.call.succeeded", { title: "流水查询", row_count: 2 }, "call_1"),
          event(3, "model.thinking.started", { purpose: "understand_plan" }),
          event(4, "model.thinking.completed", { purpose: "understand_plan", status: "ok" }),
          event(5, "tool.call.started", { title: "实时行情", source: "mcp" }, "call_2"),
        ]}
      />,
    );
    expect(screen.getByText("正在调用内部工具：流水查询")).toBeTruthy();
    expect(screen.getByText("流水查询调用成功（2 行）")).toBeTruthy();
    expect(screen.getByText("下一步 · 正在理解意图并规划查询")).toBeTruthy();
    expect(screen.getByText("意图理解与查询规划完成")).toBeTruthy();
    expect(screen.getByText("下一步 · 正在调用外部工具：实时行情")).toBeTruthy();
  });

  it("模型思考文案按 purpose 区分，支持重试与失败，未知 purpose 走兜底", () => {
    render(
      <TimelineList
        events={[
          event(1, "model.thinking.started", { purpose: "answer" }),
          event(2, "model.thinking.completed", { purpose: "answer", status: "ok" }),
          event(3, "model.thinking.started", { purpose: "compression" }),
          event(4, "model.thinking.completed", { purpose: "compression", status: "ok" }),
          event(5, "model.thinking.started", { purpose: "report.plan" }),
          event(6, "model.thinking.completed", { purpose: "report.plan", status: "ok" }),
          event(7, "model.thinking.started", { purpose: "report.compose" }),
          event(8, "model.thinking.completed", { purpose: "report.compose", status: "ok" }),
          event(9, "model.thinking.started", { purpose: "compose" }),
          event(10, "model.thinking.completed", { purpose: "compose", status: "ok" }),
          event(11, "model.thinking.started", { purpose: "answer", retry: true }),
          event(12, "model.thinking.completed", { purpose: "answer", status: "error" }),
        ]}
      />,
    );
    expect(screen.getByText("正在组织回答")).toBeTruthy();
    expect(screen.getByText("回答组织完成")).toBeTruthy();
    expect(screen.getByText("正在压缩较早的对话")).toBeTruthy();
    expect(screen.getByText("压缩完成")).toBeTruthy();
    expect(screen.getByText("正在规划报告")).toBeTruthy();
    expect(screen.getByText("报告规划完成")).toBeTruthy();
    expect(screen.getByText("正在撰写报告")).toBeTruthy();
    expect(screen.getByText("报告撰写完成")).toBeTruthy();
    // 未知 purpose（如历史值 compose）保持兜底文案。
    expect(screen.getByText("模型正在思考")).toBeTruthy();
    expect(screen.getByText("模型思考完成")).toBeTruthy();
    // 重试加前缀；completed + status=error 用对应动作的失败文案。
    expect(screen.getByText("正在重试 · 正在组织回答")).toBeTruthy();
    expect(screen.getByText("组织回答失败")).toBeTruthy();
  });

  it("plan.repair / plan.fallback 显示可读文案而不是英文 kind", () => {
    render(
      <TimelineList
        events={[
          event(1, "plan.repair", { attempt: 2, error: "未知工具" }),
          event(2, "plan.fallback", { from: "llm", to: "rules", reason: "坏输出" }),
        ]}
      />,
    );
    expect(screen.getByText("计划校验未通过，正在修正（第 2 次）")).toBeTruthy();
    expect(screen.getByText("模型规划失败，已切换为规则查询")).toBeTruthy();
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

describe("ExecutionProcess（星星助手执行过程）", () => {
  const EVENTS = [
    event(1, "understanding.started"),
    event(2, "plan.created", { calls: [{}] }),
    event(3, "tool.call.started", { title: "流水查询", source: "builtin" }, "call_1"),
    event(4, "tool.call.succeeded", { title: "流水查询", row_count: 12 }, "call_1"),
  ];

  it("默认折叠：摘要行常驻显示最新消息，时间线不可访问且 aria-expanded=false", () => {
    render(<ExecutionProcess events={EVENTS} running />);

    const toggle = screen.getByRole("button", { name: /正在执行/ });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    const panelId = toggle.getAttribute("aria-controls");
    expect(panelId).toBeTruthy();
    expect(document.getElementById(panelId as string)?.hasAttribute("hidden")).toBe(true);
    // 折叠时历史时间线不在无障碍树里。
    expect(screen.queryByRole("list", { name: "执行过程" })).toBeNull();

    // 摘要行始终可见，只显示最新一条。
    expect(screen.getByText("流水查询调用成功（12 行）")).toBeTruthy();
    // 折叠的历史步骤只留在 DOM 里，不在无障碍树中。
    expect(screen.queryAllByRole("listitem")).toHaveLength(0);
  });

  it("展开后显示完整历史时间线，最新一条不在时间线里重复", () => {
    render(<ExecutionProcess events={EVENTS} />);

    const toggle = screen.getByRole("button", { name: /执行过程/ });
    fireEvent.click(toggle);

    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    const panel = document.getElementById(toggle.getAttribute("aria-controls") as string);
    expect(panel?.hasAttribute("hidden")).toBe(false);

    const texts = screen.getAllByRole("listitem").map((item) => item.textContent ?? "");
    expect(texts).toHaveLength(3);
    expect(texts[0]).toContain("正在理解用户意图");
    expect(texts[1]).toContain("计划调用 1 个工具");
    expect(texts[2]).toContain("正在调用内部工具：流水查询");
    // 最新一条只在摘要行出现一次。
    expect(screen.getAllByText("流水查询调用成功（12 行）")).toHaveLength(1);
    // 历史列表末项不是当前步骤，不能标成运行中。
    expect(screen.getByRole("list", { name: "执行过程" }).querySelectorAll('[data-status="run"]')).toHaveLength(0);
  });

  it("再次点击折叠，aria-expanded 回到 false", () => {
    render(<ExecutionProcess events={EVENTS} />);
    const toggle = screen.getByRole("button", { name: /执行过程/ });
    fireEvent.click(toggle);
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("list", { name: "执行过程" })).toBeNull();
  });

  it("长消息单行省略，title 与 DOM 文本保留全量文案", () => {
    const longError = `查询失败${"、超时".repeat(60)}`;
    const { container } = render(
      <ExecutionProcess
        events={[event(1, "tool.call.failed", { title: "流水查询", error_message: longError })]}
      />,
    );
    const label = `流水查询调用失败：${longError}`;
    const node = screen.getByText(label);
    expect(node.getAttribute("title")).toBe(label);
    expect(node.className).toContain("sa-timeline-latest-text");
    expect(container.querySelector(".sa-timeline-focus")?.textContent).toBe(">");
    // 只有一条事件时，展开后给出明确的空态而不是空白列表。
    fireEvent.click(screen.getByRole("button", { name: /执行过程/ }));
    expect(screen.getByText("暂无更早步骤。")).toBeTruthy();
  });

  it("摘要行样式集中在 assistant.css：底部 border + 单行省略", () => {
    const css = readFileSync(resolve(process.cwd(), "src/assistant/assistant.css"), "utf8");
    expect(css).toMatch(/\.sa-timeline-latest\s*\{[^}]*border-bottom:\s*1px solid var\(--line\)/);
    expect(css).toMatch(/\.sa-timeline-latest-text\s*\{[^}]*white-space:\s*nowrap/);
    expect(css).toMatch(/\.sa-timeline-latest-text\s*\{[^}]*text-overflow:\s*ellipsis/);
  });

  it("showLatestSummary=false + 展开时回到纯时间线（报告页共用的默认观感）", () => {
    const { container } = render(
      <ExecutionProcess events={EVENTS} defaultCollapsed={false} showLatestSummary={false} />,
    );
    expect(container.querySelector(".sa-timeline-latest")).toBeNull();
    const texts = screen.getAllByRole("listitem").map((item) => item.textContent ?? "");
    expect(texts).toHaveLength(4);
    expect(texts[3]).toContain("流水查询调用成功（12 行）");
  });

  it("摘要不显示步数（与事件语义对不上、有歧义），只报工具数与耗时", () => {
    const workEvents = [
      event(1, "model.thinking.started", { purpose: "understand_plan" }),
      event(2, "model.thinking.completed", { purpose: "understand_plan", status: "ok" }),
      event(3, "tool.call.started", { title: "资产表", source: "builtin" }, "call_1"),
      event(4, "tool.call.succeeded", { title: "资产表", row_count: 1 }, "call_1"),
      event(5, "tool.call.started", { title: "净值摘要", source: "builtin" }, "call_2"),
      event(6, "tool.call.succeeded", { title: "净值摘要", row_count: 1 }, "call_2"),
      event(7, "model.thinking.started", { purpose: "answer" }),
      event(8, "model.thinking.completed", { purpose: "answer", status: "ok" }),
      event(9, "turn.completed", { total_ms: 4200 }),
    ];
    render(<ExecutionProcess events={workEvents} />);
    const summary = screen.getByRole("button", { name: /2 个工具/ });
    expect(summary.textContent).toContain("2 个工具");
    expect(summary.textContent).toContain("4.2s");
    expect(summary.textContent).not.toMatch(/\d+\s*步/);
  });

  it("没有任何工作项时也不显示步数", () => {
    render(<ExecutionProcess events={[event(1, "turn.completed", { total_ms: 300 })]} />);
    const empty = screen.getByRole("button", { name: /0 个工具/ });
    expect(empty.textContent).not.toMatch(/\d+\s*步/);
  });
});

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
    expect(within(items[3]).getByText("190")).toBeTruthy();
    expect(within(items[3]).getByText("48")).toBeTruthy();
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
              result_bytes: 0,
              result_tokens: 0,
              row_count: 0,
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
              row_count: 0,
            },
          ],
          llm_calls: [
            {
              id: "llm_old",
              seq: 1,
              purpose: "compose",
              provider: "zhipu",
              model: "glm-4-flash",
              status: "ok",
              prompt_tokens_estimated: 0,
              prompt_tokens: 0,
              completion_tokens_estimated: 0,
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

  it("有实际 usage 只显示实际值，token 数字带千位分隔", () => {
    const trace: ChatTraceOut = {
      turn: {},
      events: [],
      tool_calls: [
        {
          id: "tcl_big",
          seq: 1,
          tool: "trades_query",
          status: "ok",
          result_tokens: 1500,
          result_bytes: 0,
          row_count: 0,
          latency_ms: 0,
          retry_count: 0,
        },
      ],
      llm_calls: [
        {
          id: "llm_actual",
          seq: 1,
          purpose: "compose",
          provider: "zhipu",
          model: "glm-4.7-flash",
          status: "ok",
          prompt_tokens_estimated: 9000,
          prompt_tokens: 8560,
          completion_tokens_estimated: 1500,
          completion_tokens: 1234,
          total_tokens: 9794,
          latency_ms: 0,
          retry_count: 0,
        },
        {
          id: "llm_estimated",
          seq: 2,
          purpose: "answer",
          provider: "zhipu",
          model: "glm-4.7-flash",
          status: "ok",
          prompt_tokens_estimated: 3000,
          prompt_tokens: null,
          completion_tokens_estimated: 120,
          completion_tokens: null,
          total_tokens: null,
          latency_ms: 0,
          retry_count: 0,
        },
      ],
    };
    render(<TraceDetailTimeline trace={trace} />);

    fireEvent.click(screen.getByText(/工具 · trades_query/));
    expect(screen.getByText("约 1,500 tokens")).toBeTruthy();

    fireEvent.click(screen.getByText(/模型 · compose/));
    // 有实际 usage：不再出现 ≈ 估算值。
    expect(screen.getByText("8,560")).toBeTruthy();
    expect(screen.getByText("1,234")).toBeTruthy();
    expect(screen.getByText("9,794")).toBeTruthy();
    expect(screen.queryByText(/≈9,000/)).toBeNull();
    expect(screen.queryByText(/≈1,500/)).toBeNull();

    fireEvent.click(screen.getByText(/模型 · answer/));
    // 无实际 usage：退化为估算，同样千位分隔。
    expect(screen.getByText("≈3,000")).toBeTruthy();
    expect(screen.getByText("≈120")).toBeTruthy();
  });

  it("工具/模型调用条目带 12px 左内边距（.sa-trace-item）", () => {
    const css = readFileSync(resolve(process.cwd(), "src/assistant/assistant.css"), "utf8");
    expect(css).toMatch(/\.sa-trace-item\s*\{[^}]*padding-left:\s*12px/);
  });
});

const LINKED_TRACE: ChatTraceOut = {
  turn: {},
  events: [
    { seq: 1, kind: "plan.started", phase: "plan", at: "2026-12-14T10:00:00Z", payload: {} },
    {
      seq: 2,
      kind: "tool.call.succeeded",
      phase: "execute",
      call_id: "call_1",
      at: "2026-12-14T10:00:05Z",
      payload: { title: "资产表", row_count: 1 },
      ref_type: "tool_call",
      ref_id: "tcl_1",
    },
    {
      seq: 3,
      kind: "model.thinking.completed",
      phase: "think",
      at: "2026-12-14T10:00:09Z",
      payload: { purpose: "compose", status: "ok" },
      ref_type: "llm_call",
      ref_id: "llm_1",
    },
    {
      seq: 4,
      kind: "turn.completed",
      phase: "done",
      at: "2026-12-14T10:00:10Z",
      payload: { total_ms: 10000 },
    },
  ],
  tool_calls: [
    {
      id: "tcl_1",
      seq: 1,
      tool: "assets_query",
      args: { period: "2026-12" },
      result: { rows: [] },
      status: "ok",
      call_id: "call_1",
      event_seq: 2,
      event_kind: "tool.call.succeeded",
      latency_ms: 35,
      retry_count: 0,
      result_bytes: 12,
      result_tokens: 4,
      row_count: 1,
      // 早于事件 2：排序若按 created_at 就会跑到前面。
      created_at: "2026-12-14T10:00:01Z",
    },
  ],
  llm_calls: [
    {
      id: "llm_1",
      seq: 1,
      purpose: "compose",
      provider: "zhipu",
      model: "glm-4-flash",
      status: "ok",
      event_seq: 3,
      event_kind: "model.thinking.completed",
      latency_ms: 900,
      retry_count: 0,
      prompt_tokens_estimated: 10,
      completion_tokens_estimated: 5,
      // 同样早于事件 3。
      created_at: "2026-12-14T10:00:02Z",
    },
  ],
};

function itemTexts(): string[] {
  return screen.getAllByRole("listitem").map((item) => item.textContent ?? "");
}

describe("TraceDetailTimeline 调用排序", () => {
  it("按 event_seq 把工具/模型调用紧跟对应事件之后，不按 created_at", () => {
    render(<TraceDetailTimeline trace={LINKED_TRACE} />);

    const texts = itemTexts();
    expect(texts).toHaveLength(6);
    expect(texts[0]).toContain("正在规划查询");
    expect(texts[1]).toContain("资产表调用成功（1 行）");
    expect(texts[2]).toContain("工具 · assets_query");
    expect(texts[3]).toContain("模型思考完成");
    expect(texts[4]).toContain("模型 · compose · zhipu/glm-4-flash");
    expect(texts[5]).toContain("回答完成");
  });

  it("工具与模型混合时按各自事件的 seq 交错渲染，不按调用数组顺序", () => {
    const trace: ChatTraceOut = {
      turn: {},
      events: [
        { seq: 1, kind: "plan.started", phase: "plan", at: "2026-12-14T10:00:00Z", payload: {} },
        {
          seq: 2,
          kind: "tool.call.succeeded",
          phase: "execute",
          at: "2026-12-14T10:00:02Z",
          payload: { title: "流水查询" },
        },
        {
          seq: 3,
          kind: "model.thinking.completed",
          phase: "think",
          at: "2026-12-14T10:00:04Z",
          payload: { purpose: "answer", status: "ok" },
        },
        {
          seq: 4,
          kind: "tool.call.succeeded",
          phase: "execute",
          at: "2026-12-14T10:00:06Z",
          payload: { title: "归因" },
        },
      ],
      tool_calls: [
        {
          id: "tcl_late",
          seq: 1,
          tool: "attribution_summary",
          status: "ok",
          event_seq: 4,
          latency_ms: 10,
          retry_count: 0,
          result_bytes: 0,
          result_tokens: 0,
          row_count: 1,
          created_at: "2026-12-14T10:00:05Z",
        },
        {
          id: "tcl_early",
          seq: 2,
          tool: "trades_query",
          status: "ok",
          event_seq: 2,
          latency_ms: 10,
          retry_count: 0,
          result_bytes: 0,
          result_tokens: 0,
          row_count: 2,
          created_at: "2026-12-14T10:00:01Z",
        },
      ],
      llm_calls: [
        {
          id: "llm_answer",
          seq: 1,
          purpose: "answer",
          provider: "zhipu",
          model: "glm-4-flash",
          status: "ok",
          event_seq: 3,
          latency_ms: 500,
          retry_count: 0,
          prompt_tokens_estimated: 8,
          completion_tokens_estimated: 4,
          created_at: "2026-12-14T10:00:03Z",
        },
      ],
    };
    render(<TraceDetailTimeline trace={trace} />);

    const texts = itemTexts();
    expect(texts).toHaveLength(7);
    expect(texts[2]).toContain("工具 · trades_query");
    expect(texts[4]).toContain("模型 · answer");
    expect(texts[6]).toContain("工具 · attribution_summary");
  });

  it("缺 event_seq 的调用（旧数据/压缩调用）按兜底顺序追加到末尾，不丢失", () => {
    const trace: ChatTraceOut = {
      turn: {},
      events: [
        { seq: 1, kind: "plan.started", phase: "plan", at: "2026-12-14T10:00:00Z", payload: {} },
        {
          seq: 2,
          kind: "tool.call.succeeded",
          phase: "execute",
          at: "2026-12-14T10:00:05Z",
          payload: { title: "资产表" },
        },
        {
          seq: 3,
          kind: "turn.completed",
          phase: "done",
          at: "2026-12-14T10:00:09Z",
          payload: {},
        },
      ],
      tool_calls: [
        {
          id: "tcl_1",
          seq: 1,
          tool: "assets_query",
          status: "ok",
          event_seq: 2,
          latency_ms: 20,
          retry_count: 0,
          result_bytes: 0,
          result_tokens: 0,
          row_count: 1,
          created_at: "2026-12-14T10:00:02Z",
        },
      ],
      llm_calls: [
        {
          id: "llm_orphan",
          seq: 1,
          purpose: "compression",
          provider: "zhipu",
          model: "glm-4-flash",
          status: "ok",
          event_seq: null,
          latency_ms: 300,
          retry_count: 0,
          prompt_tokens_estimated: 5,
          completion_tokens_estimated: 2,
          created_at: "2026-12-14T10:00:01Z",
        },
      ],
    };
    render(<TraceDetailTimeline trace={trace} />);

    const texts = itemTexts();
    expect(texts).toHaveLength(5);
    expect(texts[2]).toContain("工具 · assets_query");
    expect(texts[3]).toContain("回答完成");
    expect(texts[4]).toContain("模型 · compression");
  });

  it("报告 turn 与问答 turn 共用同一排序（同一 trace 的两种 turn 元数据）", () => {
    const { unmount } = render(<TraceDetailTimeline trace={LINKED_TRACE} />);
    const chatOrder = itemTexts();
    unmount();

    render(
      <TraceDetailTimeline
        trace={{
          ...LINKED_TRACE,
          turn: { id: "trn_report", conversation_id: "conv_report", kind: "report" },
        }}
      />,
    );
    expect(itemTexts()).toEqual(chatOrder);
    expect(chatOrder[2]).toContain("工具 · assets_query");
    expect(chatOrder[4]).toContain("模型 · compose");
  });
});
