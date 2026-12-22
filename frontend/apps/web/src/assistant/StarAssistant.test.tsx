import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  ensureSession: vi.fn(),
  getConversation: vi.fn(),
  capabilities: vi.fn(),
  resumeTurn: vi.fn(),
  streamMessage: vi.fn(),
  clarifyTurn: vi.fn(),
}));

vi.mock("../client", () => ({
  api: {
    chat: {
      ensureSession: mocks.ensureSession,
      getConversation: mocks.getConversation,
      capabilities: mocks.capabilities,
      resumeTurn: mocks.resumeTurn,
      streamMessage: mocks.streamMessage,
      clarifyTurn: mocks.clarifyTurn,
    },
  },
}));

import { StarAssistant } from "./StarAssistant";

afterEach(() => cleanup());

function historyMessage(index: number, role: "user" | "assistant") {
  return {
    message_id: `msg_${index}`,
    conversation_id: "cnv_test",
    turn_id: `trn_${index}`,
    role,
    content: `历史消息 ${index}`,
    status: "ok",
    created_at: `2026-11-20T10:00:${String(index).padStart(2, "0")}Z`,
  };
}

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

function controlledSseResponse() {
  const encoder = new TextEncoder();
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const response = new Response(
    new ReadableStream<Uint8Array>({
      start(current) {
        controller = current;
      },
    }),
    { headers: { "Content-Type": "text/event-stream" } },
  );
  return {
    response,
    push(part: string) {
      controller.enqueue(encoder.encode(part));
    },
    close() {
      controller.close();
    },
  };
}

function pausedConversation() {
  const pendingTurn = {
    turn_id: "trn_paused",
    status: "paused",
    question: "今年有多少次抄底",
    pending_prompt: null,
  };
  return {
    conversation_id: "cnv_test",
    messages: [
      {
        ...historyMessage(1, "user"),
        turn_id: "trn_paused",
        content: "今年有多少次抄底",
      },
      {
        ...historyMessage(2, "assistant"),
        turn_id: "trn_paused",
        content: "暂停前已生成的输出",
        status: "paused",
      },
    ],
    pending_turn: pendingTurn,
  };
}

function resumedMessage(answer: string) {
  return {
    conversation_id: "cnv_test",
    turn_id: "trn_paused",
    message_id: "msg_resumed",
    answer,
    answer_format: "markdown",
    citations: [],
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
}

function awaitingMessage(question: string) {
  return {
    conversation_id: "cnv_test",
    turn_id: "trn_clarify",
    message_id: "msg_clarify",
    answer: "",
    answer_format: "markdown",
    citations: [],
    claims: [],
    status: "awaiting_input",
    degrade_reason: null,
    degrade_message: null,
    what_to_do: null,
    retryable: false,
    llm_used: true,
    fallback: false,
    understanding: {},
    context_usage: null,
    timings: {},
    pending_prompt: { question },
  };
}

function renderWithShell() {
  return render(
    <MemoryRouter>
      <div className="app-shell">
        <div className="shell-main">
          <button type="button">主区操作</button>
        </div>
        <StarAssistant />
      </div>
    </MemoryRouter>,
  );
}

describe("StarAssistant", () => {
  beforeEach(() => {
    window.localStorage.clear();
    mocks.ensureSession.mockClear();
    mocks.getConversation.mockClear();
    mocks.capabilities.mockClear();
    mocks.resumeTurn.mockReset();
    mocks.streamMessage.mockReset();
    mocks.clarifyTurn.mockReset();
    mocks.ensureSession.mockResolvedValue({ conversation_id: "cnv_test" });
    mocks.capabilities.mockResolvedValue({
      domains: [
        {
          code: "portfolio",
          label: "资产与收益",
          description: "看总资产、收益、持仓和板块分布",
          intents: [
            {
              code: "portfolio",
              label: "资产概览",
              definition: "资产/收益/仓位概览",
              examples: ["本月赚了多少"],
              available: true,
            },
          ],
        },
      ],
      tools: [
        {
          tool_id: "builtin.portfolio_snapshot",
          title: "资产概览",
          answers: "当前总资产/现金/仓位/累计盈亏",
          user_examples: ["本月赚了多少", "现在有多少资产"],
          source: "builtin",
          trust: "local",
          available: true,
        },
      ],
      limits: {
        can_advice: false,
        advice_note: "我不能给买卖建议，但能帮你看到数据、风险和历史表现。",
        external_tools_enabled: false,
      },
      suggestions: ["本月赚了多少", "现在有多少资产"],
    });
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
  });

  it("打开悬浮窗并恢复历史消息，展示空状态建议", async () => {
    const user = userEvent.setup();
    render(
      <MemoryRouter>
        <StarAssistant />
      </MemoryRouter>,
    );
    await user.click(screen.getByRole("button", { name: "打开星星助手" }));
    expect(await screen.findByText("本月收益为正。")).toBeTruthy();
    expect(screen.queryByText("数据来源")).toBeNull();
  });

  it("无历史时展示后端配置的建议提问", async () => {
    mocks.getConversation.mockResolvedValue({ conversation_id: "cnv_test", messages: [] });
    const user = userEvent.setup();
    render(
      <MemoryRouter>
        <StarAssistant />
      </MemoryRouter>,
    );
    await user.click(screen.getByRole("button", { name: "打开星星助手" }));
    expect(await screen.findByText("本月赚了多少")).toBeTruthy();
    expect(screen.getByText("现在有多少资产")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "星星助手" })).toBeTruthy();
  });

  it("能力介绍弹窗展示工具表格，点击示例问法覆盖输入框", async () => {
    mocks.getConversation.mockResolvedValue({ conversation_id: "cnv_test", messages: [] });
    const user = userEvent.setup();
    render(
      <MemoryRouter>
        <StarAssistant />
      </MemoryRouter>,
    );
    await user.click(screen.getByRole("button", { name: "打开星星助手" }));
    await user.click(await screen.findByRole("button", { name: "能力介绍" }));

    const dialog = await screen.findByRole("dialog", { name: "能力介绍" });
    expect(within(dialog).getByText("当前总资产/现金/仓位/累计盈亏")).toBeTruthy();
    expect(within(dialog).getByText("我不能给买卖建议，但能帮你看到数据、风险和历史表现。")).toBeTruthy();

    await user.click(within(dialog).getAllByRole("button", { name: "现在有多少资产" })[0]);
    const input = screen.getByLabelText("向星星助手提问") as HTMLTextAreaElement;
    expect(input.value).toBe("现在有多少资产");
    expect(screen.queryByRole("dialog", { name: "能力介绍" })).toBeNull();
  });

  it("默认只加载 8 条，顶部可加载更早消息并显示 Spinner 状态", async () => {
    mocks.getConversation.mockReset();
    mocks.getConversation
      .mockResolvedValueOnce({
        conversation_id: "cnv_test",
        next_cursor: "msg_0",
        messages: Array.from({ length: 8 }, (_, index) =>
          historyMessage(index + 1, index % 2 === 0 ? "user" : "assistant"),
        ),
      })
      .mockResolvedValueOnce({
        conversation_id: "cnv_test",
        next_cursor: null,
        messages: [
          { ...historyMessage(0, "user"), message_id: "msg_old_u", content: "更早的问题" },
          {
            ...historyMessage(0, "assistant"),
            message_id: "msg_old_a",
            content: "更早的回答",
          },
        ],
      });
    const user = userEvent.setup();
    render(
      <MemoryRouter>
        <StarAssistant />
      </MemoryRouter>,
    );
    await user.click(screen.getByRole("button", { name: "打开星星助手" }));
    expect(await screen.findByText("历史消息 1")).toBeTruthy();
    expect(screen.getByText("历史消息 8")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "加载更多" }));
    expect(await screen.findByText("更早的问题")).toBeTruthy();
    expect(mocks.getConversation).toHaveBeenLastCalledWith({
      limit: 8,
      before_id: "msg_0",
    });
  });

  it("悬浮窗打开时外部仍可操作且不会关闭，close 后仅显示悬浮按钮", async () => {
    const user = userEvent.setup();
    renderWithShell();
    await user.click(screen.getByRole("button", { name: "打开星星助手" }));
    expect(await screen.findByText("本月收益为正。")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "打开星星助手" })).toBeNull();

    await user.click(screen.getByRole("button", { name: "主区操作" }));
    expect(screen.getByRole("dialog", { name: "星星助手" })).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "关闭" }));
    expect(screen.queryByRole("dialog", { name: "星星助手" })).toBeNull();
    expect(screen.getByRole("button", { name: "打开星星助手" })).toBeTruthy();
  });

  it("悬浮入口含「页面对话」次级按钮，指向 /chat", () => {
    renderWithShell();
    const link = screen.getByRole("link", { name: "页面对话" });
    expect(link.getAttribute("href")).toBe("/chat");
    // 主按钮仍是打开弹窗，不是跳转。
    expect(screen.getByRole("button", { name: "打开星星助手" })).toBeTruthy();
  });

  it("头部「问答助手」图标与关闭按钮可访问，关闭带提示语", async () => {
    const user = userEvent.setup();
    renderWithShell();
    await user.click(screen.getByRole("button", { name: "打开星星助手" }));
    expect(await screen.findByRole("dialog", { name: "星星助手" })).toBeTruthy();
    // 弹窗外壳仍保留自己的紧凑 header（页面 /chat 已改为独立顶部栏）；Portal 在 body 下。
    expect(document.querySelector(".sa-assistant-header")).toBeTruthy();
    expect(screen.getByLabelText("问答助手")).toBeTruthy();
    expect(screen.getByRole("button", { name: "关闭" })).toBeTruthy();
  });

  it("Esc 关闭悬浮窗", async () => {
    const user = userEvent.setup();
    renderWithShell();
    await user.click(screen.getByRole("button", { name: "打开星星助手" }));
    expect(await screen.findByRole("dialog", { name: "星星助手" })).toBeTruthy();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "星星助手" })).toBeNull();
    expect(screen.getByRole("button", { name: "打开星星助手" })).toBeTruthy();
  });

  it("右侧固定与悬浮窗往返时保持会话，且与 shell-main 平级", async () => {
    const user = userEvent.setup();
    const { container } = renderWithShell();
    await user.click(screen.getByRole("button", { name: "打开星星助手" }));
    expect(await screen.findByText("本月收益为正。")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "固定到右侧" }));
    expect(window.localStorage.getItem("sa.assistant.mode")).toBe("docked");
    const aside = await screen.findByRole("complementary", { name: "星星助手" });
    const shellMain = container.querySelector(".shell-main");
    expect(aside.parentElement).toBe(shellMain?.parentElement ?? null);
    expect(screen.queryByRole("dialog", { name: "星星助手" })).toBeNull();
    expect(screen.getByText("本月收益为正。")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "切换为悬浮窗" }));
    expect(await screen.findByRole("dialog", { name: "星星助手" })).toBeTruthy();
    expect(screen.queryByRole("complementary", { name: "星星助手" })).toBeNull();
    expect(window.localStorage.getItem("sa.assistant.mode")).toBe("dialog");
    expect(mocks.ensureSession).toHaveBeenCalledTimes(1);
  });

  it("关闭后再次打开沿用上次的固定模式", async () => {
    const user = userEvent.setup();
    renderWithShell();
    await user.click(screen.getByRole("button", { name: "打开星星助手" }));
    expect(await screen.findByText("本月收益为正。")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "固定到右侧" }));
    expect(screen.queryByRole("dialog", { name: "星星助手" })).toBeNull();

    await user.click(screen.getByRole("button", { name: "关闭" }));
    expect(screen.getByRole("button", { name: "打开星星助手" })).toBeTruthy();
    expect(screen.queryByRole("complementary", { name: "星星助手" })).toBeNull();

    await user.click(screen.getByRole("button", { name: "打开星星助手" }));
    expect(await screen.findByRole("complementary", { name: "星星助手" })).toBeTruthy();
    expect(screen.queryByRole("dialog", { name: "星星助手" })).toBeNull();
  });

  it("拖拽将宽度限制在 25% 到 50%，并支持键盘调整", async () => {
    const user = userEvent.setup();
    const { container } = renderWithShell();
    await user.click(screen.getByRole("button", { name: "打开星星助手" }));
    expect(await screen.findByText("本月收益为正。")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "固定到右侧" }));

    const appShell = container.querySelector(".app-shell") as HTMLElement;
    appShell.getBoundingClientRect = () =>
      ({
        x: 0,
        y: 0,
        top: 0,
        left: 0,
        right: 1000,
        bottom: 800,
        width: 1000,
        height: 800,
        toJSON: () => ({}),
      }) as DOMRect;
    const separator = screen.getByRole("separator", { name: "调整星星助手宽度" });
    const aside = screen.getByRole("complementary", { name: "星星助手" });

    fireEvent.pointerDown(separator, { pointerId: 1, button: 0, clientX: 200 });
    expect(separator.getAttribute("aria-valuenow")).toBe("50");
    expect(aside.style.width).toBe("50%");
    fireEvent.pointerMove(separator, { pointerId: 1, clientX: 900 });
    expect(separator.getAttribute("aria-valuenow")).toBe("25");
    expect(aside.style.width).toBe("25%");
    fireEvent.pointerUp(separator, { pointerId: 1, clientX: 900 });

    fireEvent.pointerMove(separator, { pointerId: 1, clientX: 200 });
    expect(separator.getAttribute("aria-valuenow")).toBe("25");
    fireEvent.keyDown(separator, { key: "ArrowLeft" });
    expect(separator.getAttribute("aria-valuenow")).toBe("26");
    fireEvent.keyDown(separator, { key: "ArrowLeft", shiftKey: true });
    expect(separator.getAttribute("aria-valuenow")).toBe("31");
    fireEvent.keyDown(separator, { key: "ArrowRight" });
    expect(separator.getAttribute("aria-valuenow")).toBe("30");
  });

  it("继续时在 assistant 气泡中增量显示 step、delta 和 done，不刷新会话", async () => {
    mocks.getConversation.mockReset();
    mocks.getConversation.mockResolvedValue(pausedConversation());
    const stream = controlledSseResponse();
    mocks.resumeTurn.mockReturnValue(Promise.resolve(stream.response));

    const user = userEvent.setup();
    render(
      <MemoryRouter>
        <StarAssistant />
      </MemoryRouter>,
    );
    await user.click(screen.getByRole("button", { name: "打开星星助手" }));
    expect(await screen.findByText("暂停前已生成的输出")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "继续" }));

    await act(async () => {
      stream.push('event: meta\ndata: {"turn_id":"trn_paused","status":"resuming"}\n\n');
      stream.push(
        'event: step\nid: 1\ndata: {"seq":1,"kind":"tool.call.started","phase":"execute","call_id":"call_1","at":"2026-12-07T10:00:00Z","payload":{"title":"trades_query","source":"internal"}}\n\n',
      );
      await Promise.resolve();
    });
    expect(await screen.findByText("正在调用内部工具：流水查询")).toBeTruthy();

    await act(async () => {
      stream.push('event: delta\ndata: {"text":"恢复后的"}\n\n');
      await Promise.resolve();
    });
    expect(await screen.findByText("恢复后的")).toBeTruthy();
    expect(screen.queryByText("恢复后的完整回答")).toBeNull();
    expect(screen.getByRole("button", { name: "继续中…" })).toBeTruthy();

    await act(async () => {
      stream.push('event: delta\ndata: {"text":"完整回答"}\n\n');
      stream.push(
        `event: done\ndata: ${JSON.stringify({ message: resumedMessage("恢复后的完整回答") })}\n\n`,
      );
      stream.close();
      await Promise.resolve();
    });

    expect(await screen.findByText("恢复后的完整回答")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "继续" })).toBeNull();
    expect(screen.queryByRole("button", { name: "继续中…" })).toBeNull();
    expect(screen.getAllByText("今年有多少次抄底")).toHaveLength(1);
    expect(mocks.getConversation).toHaveBeenCalledTimes(1);
    expect(mocks.resumeTurn).toHaveBeenCalledWith(
      "trn_paused",
      expect.objectContaining({ signal: expect.anything() }),
    );
  });

  it("继续失败时保留当前输出、显示错误且不刷新清空会话", async () => {
    const pendingTurn = {
      turn_id: "trn_paused",
      status: "paused",
      question: "今年有多少次抄底",
      pending_prompt: null,
    };
    mocks.getConversation.mockReset();
    mocks.getConversation
      .mockResolvedValueOnce({
        conversation_id: "cnv_test",
        messages: [
          {
            ...historyMessage(1, "user"),
            turn_id: "trn_paused",
            content: "今年有多少次抄底",
          },
          {
            ...historyMessage(2, "assistant"),
            turn_id: "trn_paused",
            content: "暂停前已生成的输出",
            status: "paused",
          },
        ],
        pending_turn: pendingTurn,
      })
      .mockResolvedValueOnce({
        conversation_id: "cnv_test",
        messages: [],
        pending_turn: pendingTurn,
      });
    mocks.resumeTurn.mockResolvedValue(
      sseResponse([
        'event: meta\ndata: {"turn_id":"trn_paused","status":"resuming"}\n\n',
        'event: error\ndata: {"code":"CHAT_TURN_NOT_RESUMABLE","user_message":"未启用暂停/恢复能力","what_to_do":"请重新提问。"}\n\n',
      ]),
    );

    const user = userEvent.setup();
    render(
      <MemoryRouter>
        <StarAssistant />
      </MemoryRouter>,
    );
    await user.click(screen.getByRole("button", { name: "打开星星助手" }));
    expect(await screen.findByText("暂停前已生成的输出")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "继续" }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("未启用暂停/恢复能力");
    expect(alert.textContent).toContain("请重新提问");
    expect(screen.getByText("暂停前已生成的输出")).toBeTruthy();
    expect(screen.getByRole("button", { name: "继续" })).toBeTruthy();
    expect(mocks.getConversation).toHaveBeenCalledTimes(1);
  });

  it("现场澄清挂起后弹出补充提示，下一条输入走 clarify 而不是新开对话", async () => {
    mocks.getConversation.mockResolvedValue({
      conversation_id: "cnv_test",
      messages: [],
      pending_turn: null,
    });
    mocks.streamMessage.mockResolvedValue(
      sseResponse([
        'event: meta\ndata: {"turn_id":"trn_clarify"}\n\n',
        `event: done\ndata: ${JSON.stringify({ message: awaitingMessage("请问是哪一年？") })}\n\n`,
      ]),
    );
    mocks.clarifyTurn.mockResolvedValue(
      sseResponse([
        `event: done\ndata: ${JSON.stringify({ message: resumedMessage("2026 年收益为 12%。") })}\n\n`,
      ]),
    );

    const user = userEvent.setup();
    render(
      <MemoryRouter>
        <StarAssistant />
      </MemoryRouter>,
    );
    await user.click(screen.getByRole("button", { name: "打开星星助手" }));
    const input = await screen.findByLabelText("向星星助手提问");
    await user.type(input, "今年收益怎么样");
    await user.click(screen.getByRole("button", { name: "发送" }));

    await waitFor(() =>
      expect(input.getAttribute("placeholder")).toBe("需要补充：请问是哪一年？"),
    );
    expect(mocks.clarifyTurn).not.toHaveBeenCalled();

    await user.clear(input);
    await user.type(input, "2026 年");
    await user.click(screen.getByRole("button", { name: "发送" }));

    await waitFor(() =>
      expect(mocks.clarifyTurn).toHaveBeenCalledWith(
        "trn_clarify",
        { answer_text: "2026 年" },
        expect.objectContaining({ signal: expect.anything() }),
      ),
    );
    expect(mocks.streamMessage).toHaveBeenCalledTimes(1);
    expect(await screen.findByText("2026 年收益为 12%。")).toBeTruthy();
    await waitFor(() =>
      expect(input.getAttribute("placeholder")).toBe("问点什么，比如：这个月为什么亏？"),
    );
  });
});
