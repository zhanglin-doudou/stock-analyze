import type { ReactElement } from "react";
import { AssistantChat, useAssistantBoot } from "../assistant/AssistantChat";

/**
 * 星星助手全页对话（/chat）：与悬浮窗共用 `AssistantChat` 与同一后端会话，
 * 只是外壳变为页面级容器；问答历史仍在 `/chat/history`。
 */
export function ChatPage(): ReactElement {
  const bootData = useAssistantBoot();
  return (
    <section className="sa-assistant-page" aria-label="星星助手" data-testid="chat-page">
      <AssistantChat variant="page" data={bootData} />
    </section>
  );
}
