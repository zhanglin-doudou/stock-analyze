import { cleanup, render, screen } from "@testing-library/react";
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
    // 列表项时间用绝对 YYYY-MM-DD HH:mm:ss，不用相对时间/ISO 串。
    const listedTime = document.querySelector(".chat-turn-meta span:last-child")?.textContent ?? "";
    expect(listedTime).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/);
    expect(await screen.findByText("理解与指代")).toBeTruthy();
    expect(await screen.findByText("工具 · assets_query · 成功")).toBeTruthy();
    expect(screen.getByText("模型 · compose · zhipu/glm-4-flash · 成功")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "回放（确定性）" }));
    expect(await screen.findByText("回放结果与原始回答一致。")).toBeTruthy();
    expect(mocks.replay).toHaveBeenCalledWith("trn_test", "deterministic");
  });

  it("详情恢复引用上标与来源块，列表预览不出现原始 [[n]]", async () => {
    const user = userEvent.setup();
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
          content: "本月收益[[c1_1]]为正。",
          status: "ok",
          created_at: "2026-11-20T10:00:01Z",
          content_json: {
            citations: [
              {
                number: 1,
                citation_id: "c1_1",
                label: "本月收益",
                value: "1.00",
                source_endpoint: "GET /api/v1/dashboard",
                data_as_of: "2026-11-20",
              },
            ],
          },
        },
      ],
    });

    render(
      <MemoryRouter>
        <ChatHistory />
      </MemoryRouter>,
    );

    const questions = await screen.findAllByText("本月赚了多少？");
    // 列表预览：标记换成 [1]，不留 [[c1_1]]。
    expect(screen.getByText("本月收益[1]为正。")).toBeTruthy();
    expect(screen.queryByText(/\[\[/)).toBeNull();

    await user.click(questions[0]);
    expect(document.querySelector(".chat-cite-marker")?.textContent).toBe("[1]");
    expect(screen.queryByText(/\[\[/)).toBeNull();
    expect(await screen.findByText("数据来源（1）")).toBeTruthy();
    expect(screen.getByText(/本月收益：1.00/)).toBeTruthy();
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
});
