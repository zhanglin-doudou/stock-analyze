import { useEffect, useState, type ReactNode } from "react";
import { isApiProblemError, type ChatCapabilitiesOut, type ChatMessageOut } from "@sa/api-client";
import type { ThreadMessageLike } from "@assistant-ui/react";
import { api } from "../client";
import {
  AssistantSessionProvider,
  AssistantThread,
  toInitialMessages,
  type PendingPrompt,
  type PendingTurn,
} from "./AssistantRuntime";
import { CapabilityDialog } from "./capabilities/CapabilityDialog";
import { LoadingState } from "../components/ui/spinner";

type BootState =
  | { status: "idle" | "loading" }
  | {
      status: "ready";
      sessionId: string;
      initialMessages: ThreadMessageLike[];
      nextCursor: string | null;
    }
  | { status: "error"; message: string };

/** 悬浮窗与全页共用的会话/待处理状态；由外层持有，切换外壳时不重复拉取。 */
export interface AssistantBootData {
  boot: BootState;
  capabilities: ChatCapabilitiesOut | null;
  capabilitiesError: string | null;
  pendingPrompt: PendingPrompt | null;
  pendingTurn: PendingTurn | null;
  consumePrompt: () => void;
  consumePendingTurn: () => void;
  fillPrompt: (text: string) => void;
  handleResumeDone: (message: ChatMessageOut) => void;
  handleTurnDone: (message: ChatMessageOut) => void;
  markPaused: (turnId: string) => void;
}

export function useAssistantBoot(enabled = true): AssistantBootData {
  const [boot, setBoot] = useState<BootState>({ status: "loading" });
  const [capabilities, setCapabilities] = useState<ChatCapabilitiesOut | null>(null);
  const [capabilitiesError, setCapabilitiesError] = useState<string | null>(null);
  const [pendingPrompt, setPendingPrompt] = useState<PendingPrompt | null>(null);
  // 待处理轮次：paused 显示「继续」；awaiting_input 自动弹澄清输入框并把输入路由到 clarify。
  const [pendingTurn, setPendingTurn] = useState<PendingTurn | null>(null);

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    setBoot({ status: "loading" });
    setCapabilities(null);
    setCapabilitiesError(null);
    void (async () => {
      try {
        const caps = await api.chat.capabilities();
        if (!cancelled) setCapabilities(caps);
      } catch {
        if (!cancelled) setCapabilitiesError("能力介绍暂时不可用，请稍后重试。");
      }
    })();
    void (async () => {
      try {
        const session = await api.chat.ensureSession();
        const conversation = await api.chat.getConversation({ limit: 8 });
        if (!cancelled) {
          setBoot({
            status: "ready",
            sessionId: session.conversation_id,
            initialMessages: toInitialMessages(conversation),
            nextCursor: conversation.next_cursor ?? null,
          });
          const pending = conversation.pending_turn ?? null;
          setPendingTurn(pending);
          // 重开对话：有等待澄清的轮次 → 自动聚焦输入框（提示条展示澄清问题）。
          if (pending?.status === "awaiting_input") {
            setPendingPrompt({ text: "", nonce: Date.now() });
          }
        }
      } catch (err) {
        if (!cancelled) {
          setBoot({
            status: "error",
            message: isApiProblemError(err)
              ? `${err.user_message}${err.what_to_do ? ` ${err.what_to_do}` : ""}`
              : "星星助手暂时连不上，请稍后重试。",
          });
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [enabled]);

  function fillPrompt(text: string): void {
    // 明确覆盖：无论输入框是否已有内容，都替换为所点击的示例问法。
    setPendingPrompt({ text, nonce: Date.now() });
  }

  function awaitingTurn(message: ChatMessageOut): void {
    const prompt = (message.pending_prompt ?? {}) as { question?: string };
    setPendingTurn({
      turn_id: message.turn_id,
      status: "awaiting_input",
      question: prompt.question ?? "",
      pending_prompt: message.pending_prompt ?? null,
    });
    setPendingPrompt({ text: "", nonce: Date.now() });
  }

  function handleResumeDone(message: ChatMessageOut): void {
    if (message.status === "awaiting_input") {
      awaitingTurn(message);
      return;
    }
    if (message.status === "paused" || message.status === "abort" || message.status === "cancelled") {
      setPendingTurn({
        turn_id: message.turn_id,
        status: "paused",
        question: "",
        pending_prompt: null,
      });
      return;
    }
    setPendingTurn(null);
  }

  /** 现场轮次落定：只登记澄清挂起；暂停/停止仍由「暂停」按钮的 markPaused 负责。 */
  function handleTurnDone(message: ChatMessageOut): void {
    if (message.status === "awaiting_input") {
      awaitingTurn(message);
      return;
    }
    setPendingTurn(null);
  }

  return {
    boot,
    capabilities,
    capabilitiesError,
    pendingPrompt,
    pendingTurn,
    consumePrompt: () => setPendingPrompt(null),
    consumePendingTurn: () => setPendingTurn(null),
    fillPrompt,
    handleResumeDone,
    handleTurnDone,
    markPaused: (turnId) =>
      setPendingTurn({ turn_id: turnId, status: "paused", question: "", pending_prompt: null }),
  };
}

export interface AssistantConversationProps {
  data: AssistantBootData;
  /**
   * 外壳顶部栏：悬浮窗与 `/chat` 各自渲染（弹窗标题/关闭，或页面标题/说明），
   * 共享层只注入「打开能力介绍」，避免两种外壳互相耦合。
   */
  header?: (actions: { openCapabilities: () => void }) => ReactNode;
}

/** 星星助手对话主体：会话、SSE、工具与引用渲染；顶部栏由外壳传入。 */
export function AssistantConversation({ data, header }: AssistantConversationProps) {
  const [capabilitiesOpen, setCapabilitiesOpen] = useState(false);
  const { boot, capabilities, capabilitiesError, pendingPrompt, pendingTurn } = data;

  return (
    <>
      {header?.({ openCapabilities: () => setCapabilitiesOpen(true) })}
      <CapabilityDialog
        open={capabilitiesOpen}
        data={capabilities}
        error={capabilitiesError}
        onOpenChange={setCapabilitiesOpen}
        onSelectPrompt={(text) => {
          data.fillPrompt(text);
          setCapabilitiesOpen(false);
        }}
      />
      {boot.status === "ready" ? (
        <AssistantSessionProvider
          key={boot.sessionId}
          sessionId={boot.sessionId}
          initialMessages={boot.initialMessages}
          pendingTurn={pendingTurn}
          onPendingConsumed={data.consumePendingTurn}
          onTurnDone={data.handleTurnDone}
        >
          <AssistantThread
            initialCursor={boot.nextCursor}
            suggestions={capabilities?.suggestions ?? []}
            pendingPrompt={pendingPrompt}
            onPromptConsumed={data.consumePrompt}
            pendingTurn={pendingTurn}
            onResumeDone={data.handleResumeDone}
            onPaused={data.markPaused}
          />
        </AssistantSessionProvider>
      ) : boot.status === "error" ? (
        <div className="sa-assistant-error" role="alert">
          {boot.message}
        </div>
      ) : (
        <div className="sa-assistant-empty">
          <LoadingState label="正在准备你的对话…" />
        </div>
      )}
    </>
  );
}
