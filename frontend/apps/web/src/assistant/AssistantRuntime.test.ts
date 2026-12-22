import { describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  streamMessage: vi.fn(),
}));

vi.mock("../client", () => ({
  api: { chat: { streamMessage: mocks.streamMessage } },
}));

import { createChatAdapter } from "./AssistantRuntime";

function sseResponse(parts: string[]): Response {
  const encoder = new TextEncoder();
  return new Response(
    new ReadableStream<Uint8Array>({
      start(controller) {
        for (const part of parts) controller.enqueue(encoder.encode(part));
        controller.close();
      },
    }),
    { headers: { "Content-Type": "text/event-stream" } },
  );
}

const message = {
  conversation_id: "cnv_1",
  turn_id: "trn_1",
  message_id: "msg_1",
  answer: "最终回答[[1]]",
  answer_format: "markdown",
  citations: [
    {
      number: 1,
      citation_id: "c1_1",
      label: "本月收益",
      value: "-1234.56",
      source_endpoint: "GET /api/v1/dashboard",
      data_as_of: "2026-11-19",
    },
  ],
  claims: [],
  status: "ok",
  degrade_reason: null,
  degrade_message: null,
  what_to_do: null,
  retryable: false,
  llm_used: true,
  fallback: false,
  understanding: {},
  context_usage: null,
  timings: {},
};

describe("createChatAdapter SSE", () => {
  it("逐块 yield，done 后补充引用并替换为最终回答", async () => {
    mocks.streamMessage.mockResolvedValue(
      sseResponse([
        'event: meta\ndata: {"turn_id":"trn_1"}\n\n',
        'event: delta\ndata: {"text":"最终"}\n\n',
        'event: delta\ndata: {"text":"回答"}\n\n',
        `event: done\ndata: ${JSON.stringify({ message })}\n\n`,
      ]),
    );
    const adapter = createChatAdapter("cnv_1");
    const chunks: string[] = [];
    const generator = adapter.run({
      messages: [{ role: "user", content: [{ type: "text", text: "本月赚多少？" }] }],
    } as never) as AsyncIterable<{
      content: Array<{ type: string; text: string }>;
      metadata?: { custom?: { timeline?: unknown[] } };
    }>;
    for await (const result of generator) {
      const part = result.content[0];
      if (part && part.type === "text") chunks.push(part.text);
    }
    expect(chunks[0]).toBe("最终");
    expect(chunks[1]).toBe("最终回答");
    expect(chunks.at(-1)).toContain("最终回答[1]");
    expect(chunks.at(-1)).toContain("数据来源");
    expect(mocks.streamMessage).toHaveBeenCalledWith("cnv_1", { message: "本月赚多少？" }, { signal: undefined });
  });

  it("step 事件写入 metadata.custom.timeline", async () => {
    mocks.streamMessage.mockResolvedValue(
      sseResponse([
        'event: meta\ndata: {"turn_id":"trn_1"}\n\n',
        'event: step\nid: 1\ndata: {"seq":1,"kind":"understanding.started","phase":"understand","at":"2026-11-21T10:00:00Z","payload":{}}\n\n',
        'event: step\nid: 2\ndata: {"seq":2,"kind":"tool.call.succeeded","phase":"execute","call_id":"call_1","at":"2026-11-21T10:00:01Z","payload":{"title":"流水查询","row_count":2}}\n\n',
        `event: done\ndata: ${JSON.stringify({ message })}\n\n`,
      ]),
    );
    const adapter = createChatAdapter("cnv_1");
    const timelines: unknown[][] = [];
    const generator = adapter.run({
      messages: [{ role: "user", content: [{ type: "text", text: "本月赚多少？" }] }],
    } as never) as AsyncIterable<{
      content: Array<{ type: string; text: string }>;
      metadata?: { custom?: { timeline?: unknown[] } };
    }>;
    for await (const result of generator) {
      const timeline = result.metadata?.custom?.timeline;
      if (timeline) timelines.push(timeline);
    }
    expect(timelines.at(-1)).toHaveLength(2);
  });

  it("半程失败（答案成功但模型调用失败）也显示切换到 glm-4-flash 的提示", async () => {
    const degraded = {
      ...message,
      degrade_reason: "LLM_BAD_RESPONSE",
      degrade_message: "模型输出格式异常，已回退结构化摘要。",
      what_to_do: "当前模型 mimo-v2.6-pro 调用失败，可在「设置 → 助手模型」切换到 glm-4-flash 后重试。",
    };
    mocks.streamMessage.mockResolvedValue(
      sseResponse([
        'event: meta\ndata: {"turn_id":"trn_1"}\n\n',
        'event: delta\ndata: {"text":"最终回答"}\n\n',
        `event: done\ndata: ${JSON.stringify({ message: degraded })}\n\n`,
      ]),
    );
    const adapter = createChatAdapter("cnv_1");
    const chunks: string[] = [];
    const generator = adapter.run({
      messages: [{ role: "user", content: [{ type: "text", text: "本月赚多少？" }] }],
    } as never) as AsyncIterable<{ content: Array<{ type: string; text: string }> }>;
    for await (const result of generator) {
      const part = result.content[0];
      if (part && part.type === "text") chunks.push(part.text);
    }
    const last = chunks.at(-1) ?? "";
    expect(last).toContain("模型输出格式异常");
    expect(last).toContain("切换到 glm-4-flash");
    expect(last).toContain("mimo-v2.6-pro");
  });

  it("meta 事件把 turn_id 写入传入的 ref", async () => {
    mocks.streamMessage.mockResolvedValue(
      sseResponse([
        'event: meta\ndata: {"turn_id":"trn_meta"}\n\n',
        `event: done\ndata: ${JSON.stringify({ message })}\n\n`,
      ]),
    );
    const turnIdRef = { current: null as string | null };
    const adapter = createChatAdapter("cnv_1", turnIdRef);
    const generator = adapter.run({
      messages: [{ role: "user", content: [{ type: "text", text: "hi" }] }],
    } as never) as AsyncIterable<unknown>;
    for await (const _ of generator) {
      // 消费完流
    }
    expect(turnIdRef.current).toBe("trn_meta");
  });

  it("引用条目缺失时移除标记，不泄漏 citation_id", async () => {
    mocks.streamMessage.mockResolvedValue(
      sseResponse([
        `event: done\ndata: ${JSON.stringify({
          message: { ...message, answer: "最终回答[[c_missing]]。" },
        })}\n\n`,
      ]),
    );
    const adapter = createChatAdapter("cnv_1");
    const chunks: string[] = [];
    const generator = adapter.run({
      messages: [{ role: "user", content: [{ type: "text", text: "hi" }] }],
    } as never) as AsyncIterable<{ content: Array<{ type: string; text: string }> }>;
    for await (const result of generator) {
      const part = result.content[0];
      if (part && part.type === "text") chunks.push(part.text);
    }
    const last = chunks.at(-1) ?? "";
    expect(last).not.toContain("c_missing");
    expect(last.startsWith("最终回答。")).toBe(true);
  });

  it("abort 时保留已收分片、输出停止说明并标记 incomplete/cancelled", async () => {
    const encoder = new TextEncoder();
    mocks.streamMessage.mockResolvedValue(
      new Response(
        new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(encoder.encode('event: meta\ndata: {"turn_id":"trn_abort"}\n\n'));
            controller.enqueue(encoder.encode('event: delta\ndata: {"text":"已收到"}\n\n'));
            const err = new Error("aborted");
            err.name = "AbortError";
            // 延迟到下一个 tick，让 reader 先消费已入队的 meta/delta 再抛错。
            setTimeout(() => controller.error(err), 0);
          },
        }),
        { headers: { "Content-Type": "text/event-stream" } },
      ),
    );
    const turnIdRef = { current: null as string | null };
    const adapter = createChatAdapter("cnv_1", turnIdRef);
    type Result = {
      content: Array<{ type: string; text: string }>;
      status?: { type: string; reason?: string };
    };
    const results: Result[] = [];
    const generator = adapter.run({
      messages: [{ role: "user", content: [{ type: "text", text: "hi" }] }],
    } as never) as AsyncIterable<Result>;
    for await (const result of generator) results.push(result);
    const last = results.at(-1);
    expect(turnIdRef.current).toBe("trn_abort");
    expect(last?.content[0]?.text).toContain("已收到");
    expect(last?.content[0]?.text).toContain("用户已停止对话");
    expect(last?.status).toEqual({ type: "incomplete", reason: "cancelled" });
  });

  it("done 事件 status=abort 时输出停止说明并标记 incomplete/cancelled", async () => {
    mocks.streamMessage.mockResolvedValue(
      sseResponse([
        `event: done\ndata: ${JSON.stringify({
          message: { ...message, status: "abort", answer: "用户已停止对话" },
        })}\n\n`,
      ]),
    );
    const adapter = createChatAdapter("cnv_1");
    type Result = {
      content: Array<{ type: string; text: string }>;
      status?: { type: string; reason?: string };
    };
    const results: Result[] = [];
    const generator = adapter.run({
      messages: [{ role: "user", content: [{ type: "text", text: "hi" }] }],
    } as never) as AsyncIterable<Result>;
    for await (const result of generator) results.push(result);
    const last = results.at(-1);
    expect(last?.content[0]?.text).toBe("用户已停止对话");
    expect(last?.status).toEqual({ type: "incomplete", reason: "cancelled" });
  });

  it("done 落定为 awaiting_input 时回调 onTurnDone，供下一条输入走 clarify", async () => {
    const awaiting = {
      ...message,
      turn_id: "trn_clarify",
      answer: "",
      status: "awaiting_input",
      pending_prompt: { question: "请问是哪一年？" },
    };
    mocks.streamMessage.mockResolvedValue(
      sseResponse([`event: done\ndata: ${JSON.stringify({ message: awaiting })}\n\n`]),
    );
    const onTurnDone = vi.fn();
    const adapter = createChatAdapter("cnv_1", undefined, undefined, undefined, onTurnDone);
    const generator = adapter.run({
      messages: [{ role: "user", content: [{ type: "text", text: "今年收益怎么样" }] }],
    } as never) as AsyncIterable<unknown>;
    for await (const _ of generator) {
      // 消费完流
    }
    expect(onTurnDone).toHaveBeenCalledTimes(1);
    expect(onTurnDone).toHaveBeenCalledWith(
      expect.objectContaining({ turn_id: "trn_clarify", status: "awaiting_input" }),
    );
  });
});
