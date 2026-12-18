import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  ensureSession: vi.fn(),
  getConversation: vi.fn(),
  getTrace: vi.fn(),
  replay: vi.fn(),
  deleteConversation: vi.fn(),
}));

vi.mock("../client", () => ({
  api: {
    chat: {
      ensureSession: mocks.ensureSession,
      getConversation: mocks.getConversation,
      getTrace: mocks.getTrace,
      replay: mocks.replay,
      deleteConversation: mocks.deleteConversation,
    },
  },
}));

import { ChatHistory } from "./ChatHistory";

afterEach(() => cleanup());

describe("ChatHistory", () => {
  beforeEach(() => {
    mocks.ensureSession.mockResolvedValue({ conversation_id: "cnv_test" });
    mocks.getConversation.mockResolvedValue({
      conversation_id: "cnv_test",
      messages: [
        {
          message_id: "msg_u",
          conversation_id: "cnv_test",
          turn_id: "trn_test",
          role: "user",
          content: "本月赚了多少？",
          status: "ok",
          created_at: "2026-11-20T10:00:00Z",
        },
        {
          message_id: "msg_a",
          conversation_id: "cnv_test",
          turn_id: "trn_test",
          role: "assistant",
          content: "本月收益为正。",
          status: "ok",
          created_at: "2026-11-20T10:00:01Z",
        },
      ],
    });
    mocks.getTrace.mockResolvedValue({
      turn: {
        id: "trn_test",
        question: "本月赚了多少？",
        resolved_query: "本月赚了多少",
        status: "ok",
        understanding: { intents: ["portfolio"] },
      },
      events: [
        {
          kind: "plan.started",
          seq: 1,
          phase: "plan",
          at: "2026-11-20T10:00:00Z",
          payload: {},
        },
      ],
      tool_calls: [
        {
          id: "call_1",
          seq: 1,
          tool: "assets_query",
          args: { period: "2026-11" },
          result: { total: "1000.00" },
          status: "ok",
          latency_ms: 12,
          retry_count: 2,
          result_tokens: 34,
          created_at: "2026-11-20T10:00:01Z",
        },
      ],
      llm_calls: [
        {
          id: "llm_1",
          seq: 1,
          purpose: "compose",
          provider: "zhipu",
          model: "glm-4-flash",
          request: { messages: [{ role: "user", content: "本月赚了多少？" }] },
          response: { content: "本月收益为正。" },
          prompt_tokens_estimated: 100,
          prompt_tokens: 90,
          completion_tokens_estimated: 20,
          completion_tokens: 18,
          total_tokens: 108,
          latency_ms: 80,
          retry_count: 1,
          status: "ok",
          created_at: "2026-11-20T10:00:02Z",
        },
      ],
    });
    mocks.replay.mockResolvedValue({ match: true, diffs: [] });
    mocks.deleteConversation.mockResolvedValue(undefined);
  });

  it("列出问答轮次并展示轨迹与确定性回放", async () => {
    const user = userEvent.setup();
    render(
      <MemoryRouter>
        <ChatHistory />
      </MemoryRouter>,
    );
    expect((await screen.findAllByText("本月赚了多少？")).length).toBeGreaterThan(0);
    expect(screen.getAllByText("本月收益为正。").length).toBeGreaterThan(0);
    expect(await screen.findByText("理解与指代")).toBeTruthy();
    expect(await screen.findByText("工具 · assets_query · 成功")).toBeTruthy();
    expect(screen.getByText("模型 · compose · zhipu/glm-4-flash · 成功")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "回放（确定性）" }));
    expect(await screen.findByText("回放结果与原始回答一致。")).toBeTruthy();
    expect(mocks.replay).toHaveBeenCalledWith("trn_test", "deterministic");
  });

  it("清空问答历史需要二次确认", async () => {
    const user = userEvent.setup();
    render(
      <MemoryRouter>
        <ChatHistory />
      </MemoryRouter>,
    );
    await screen.findAllByText("本月赚了多少？");
    await user.click(screen.getByRole("button", { name: "清空问答历史" }));
    expect(await screen.findByText("确认清空问答历史？")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "确认清空" }));
    expect(await screen.findByText("问答历史已清空。")).toBeTruthy();
    expect(mocks.deleteConversation).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/还没有问答记录/)).toBeTruthy();
  });

  it("回答原位显示引用位置（上标），引用项默认折叠在「数据来源」里", async () => {
    const user = userEvent.setup();
    mocks.getConversation.mockResolvedValue({
      conversation_id: "cnv_test",
      messages: [
        {
          message_id: "msg_u2",
          conversation_id: "cnv_test",
          turn_id: "trn_cit",
          role: "user",
          content: "本月胜率多少？",
          status: "ok",
          created_at: "2026-11-20T11:00:00Z",
        },
        {
          message_id: "msg_a2",
          conversation_id: "cnv_test",
          turn_id: "trn_cit",
          role: "assistant",
          content: "本月胜率 55.00% [[1]]，最大回撤 8.00% [[2]]。",
          content_json: {
            citations: [
              {
                number: 1,
                citation_id: "c1_1",
                label: "胜率",
                value: "55.00%",
                source_endpoint: "GET /api/v1/metrics",
                source_params: {},
                definition_version: null,
                data_as_of: "2026-11-18",
              },
              {
                number: 2,
                citation_id: "c1_2",
                label: "最大回撤",
                value: "8.00%",
                source_endpoint: null,
                source_params: {},
                definition_version: null,
                data_as_of: null,
              },
            ],
          },
          status: "ok",
          created_at: "2026-11-20T11:00:01Z",
        },
      ],
    });
    render(
      <MemoryRouter>
        <ChatHistory />
      </MemoryRouter>,
    );
    await screen.findAllByText("本月胜率多少？");

    // (a) 预览过滤引用标记；详情**原位**显示引用位置（chat 对话过滤、历史可见）。
    const preview = document.querySelector(".chat-turn-preview") as HTMLElement;
    expect(preview.textContent).toContain("本月胜率 55.00%");
    expect(preview.textContent).not.toContain("[[");
    expect(preview.textContent).not.toContain("[1]");
    const answer = document.querySelector(".chat-detail-answer") as HTMLElement;
    expect(answer.textContent).toContain("本月胜率 55.00%");
    expect(answer.textContent).toContain("最大回撤 8.00%");
    expect(answer.textContent).not.toContain("[[");
    expect(answer.textContent).toContain("[1]");
    expect(answer.textContent).toContain("[2]");
    expect(answer.querySelectorAll("sup.chat-cite-marker")).toHaveLength(2);

    // (b) 引用项默认折叠（<details> 非 open），摘要显示条目数。
    const summary = screen.getByText("数据来源（2）");
    const details = summary.closest("details") as HTMLDetailsElement;
    expect(details).toBeTruthy();
    expect(details.open).toBe(false);

    // (c) 展开后可见 label/value（source_endpoint/data_as_of 可空时省略括号内容）。
    await user.click(summary);
    expect(details.open).toBe(true);
    expect(
      within(details).getByText("[1] 胜率：55.00%（GET /api/v1/metrics，截至 2026-11-18）"),
    ).toBeTruthy();
    expect(within(details).getByText("[2] 最大回撤：8.00%")).toBeTruthy();
  });

  it("回答没有引用条目时不渲染「数据来源」块", async () => {
    render(
      <MemoryRouter>
        <ChatHistory />
      </MemoryRouter>,
    );
    await screen.findAllByText("本月赚了多少？");
    expect(screen.queryByText(/数据来源（/)).toBeNull();
  });
});
