import type { ReactElement } from "react";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { AssistantConversation, useAssistantBoot } from "../assistant/AssistantChat";

/**
 * 星星助手全页对话（/chat）：与悬浮窗共用 `AssistantConversation` 与同一后端会话，
 * 顶部栏与底部输入区各自独立——页面只让消息 viewport 滚动，整页不滚动。
 * 问答历史仍在 `/chat/history`。
 */
export function ChatPage(): ReactElement {
  const bootData = useAssistantBoot();
  return (
    <section className="sa-assistant-page" aria-label="星星助手" data-testid="chat-page">
      <AssistantConversation
        data={bootData}
        header={({ openCapabilities }) => (
          <header className="sa-chat-head">
            <div className="sa-chat-head-text">
              <h1 className="sa-chat-title">星星助手</h1>
              <p className="sa-chat-sub">
                基于你的账单、回合、指标与归因回答，每个数字都能在「数据来源」里找到出处。
              </p>
            </div>
            <div className="sa-chat-actions">
              <Button
                variant="secondary"
                size="sm"
                aria-haspopup="dialog"
                onClick={openCapabilities}
              >
                能力介绍
              </Button>
              <Button variant="outline" size="sm" asChild>
                <Link to="/chat/history">问答历史</Link>
              </Button>
            </div>
          </header>
        )}
      />
    </section>
  );
}
