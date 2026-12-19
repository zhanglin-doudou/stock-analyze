import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  ensureSession: vi.fn(),
  getConversation: vi.fn(),
  capabilities: vi.fn(),
}));

vi.mock("../client", () => ({
  api: {
    chat: {
      ensureSession: mocks.ensureSession,
      getConversation: mocks.getConversation,
      capabilities: mocks.capabilities,
    },
  },
}));

import { ChatPage } from "../pages/ChatPage";

afterEach(() => cleanup());

describe("ChatPage 全页对话", () => {
  beforeEach(() => {
    mocks.ensureSession.mockReset();
    mocks.getConversation.mockReset();
    mocks.capabilities.mockReset();
    mocks.ensureSession.mockResolvedValue({ conversation_id: "cnv_page" });
    mocks.capabilities.mockResolvedValue({
      domains: [],
      tools: [],
      limits: { can_advice: false, advice_note: "", external_tools_enabled: false },
      suggestions: [],
    });
    mocks.getConversation.mockResolvedValue({
      conversation_id: "cnv_page",
      messages: [
        {
          message_id: "msg_page_user",
          conversation_id: "cnv_page",
          turn_id: "trn_page",
          role: "user",
          content: "全页问题",
          status: "ok",
          created_at: "2026-11-20T10:00:00Z",
        },
        {
          message_id: "msg_page_answer",
          conversation_id: "cnv_page",
          turn_id: "trn_page",
          role: "assistant",
          content: "全页回答正文",
          status: "ok",
          created_at: "2026-11-20T10:00:01Z",
        },
      ],
      next_cursor: null,
    });
  });

  it("复用同一会话与消息渲染，且不渲染悬浮入口", async () => {
    render(
      <MemoryRouter>
        <ChatPage />
      </MemoryRouter>,
    );

    expect(await screen.findByText("全页回答正文")).toBeTruthy();
    expect(screen.getByRole("heading", { level: 1, name: "星星助手" })).toBeTruthy();
    expect(mocks.ensureSession).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: "打开星星助手" })).toBeNull();
    // 历史入口仍指 /chat/history。
    expect(screen.getByRole("link", { name: "问答历史" }).getAttribute("href")).toBe(
      "/chat/history",
    );
  });

  it("使用页面级顶部栏，不复用弹窗 header，输入框常驻可见", async () => {
    const { container } = render(
      <MemoryRouter>
        <ChatPage />
      </MemoryRouter>,
    );

    expect(await screen.findByText("全页回答正文")).toBeTruthy();
    // 弹窗的紧凑 header（星星图标/关闭按钮）不出现在全页。
    expect(container.querySelector(".sa-assistant-header")).toBeNull();
    const head = container.querySelector(".sa-chat-head");
    expect(head).toBeTruthy();
    expect(head?.querySelector("h1")?.textContent).toBe("星星助手");
    expect(head?.querySelector(".sa-chat-sub")?.textContent).toContain("数据来源");
    // 能力介绍与问答历史在页面顶部栏；输入框（composer）始终渲染。
    expect(screen.getByRole("button", { name: "能力介绍" })).toBeTruthy();
    expect(screen.getByLabelText("向星星助手提问")).toBeTruthy();
    expect(container.querySelector(".sa-assistant-viewport")).toBeTruthy();
  });
});
