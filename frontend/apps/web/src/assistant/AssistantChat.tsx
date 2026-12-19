import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  AssistantDialogDescription,
  AssistantDialogTitle,
} from "@/components/ui/assistant-dialog";
import { HintTooltip, Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { isApiProblemError, type ChatCapabilitiesOut, type ChatMessageOut } from "@sa/api-client";
import type { ThreadMessageLike } from "@assistant-ui/react";
import { api } from "../client";
import { Icon } from "../ui/icons";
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

  function handleResumeDone(message: ChatMessageOut): void {
    if (message.status === "awaiting_input") {
      const prompt = (message.pending_prompt ?? {}) as { question?: string };
      setPendingTurn({
        turn_id: message.turn_id,
        status: "awaiting_input",
        question: prompt.question ?? "",
        pending_prompt: message.pending_prompt ?? null,
      });
      setPendingPrompt({ text: "", nonce: Date.now() });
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
    markPaused: (turnId) =>
      setPendingTurn({ turn_id: turnId, status: "paused", question: "", pending_prompt: null }),
  };
}

export interface AssistantChatProps {
  /** dialog：悬浮窗内；page：/chat 全页。二者共用同一套会话与消息逻辑。 */
  variant: "dialog" | "page";
  data: AssistantBootData;
  canDock?: boolean;
  docked?: boolean;
  onToggleMode?: () => void;
  onClose?: () => void;
}

function AssistantHeader({
  variant,
  canDock,
  docked,
  onToggleMode,
  onClose,
  onOpenCapabilities,
}: {
  variant: "dialog" | "page";
  canDock: boolean;
  docked: boolean;
  onToggleMode?: () => void;
  onClose?: () => void;
  onOpenCapabilities: () => void;
}) {
  const modeLabel = docked ? "切换为悬浮窗" : "固定到右侧";
  return (
    <header className="sa-assistant-header">
      <div>
        <div className="sa-assistant-title-row">
          {variant === "dialog" ? (
            <AssistantDialogTitle className="sa-assistant-title">星星助手</AssistantDialogTitle>
          ) : (
            <h1 className="sa-assistant-title">星星助手</h1>
          )}
          <button
            type="button"
            className="sa-cap-trigger"
            onClick={onOpenCapabilities}
            aria-haspopup="dialog"
          >
            能力介绍
          </button>
          {/* 图标单独可聚焦；DOM 放最后、视觉用 order 提前，避免自动聚焦时先打开 tooltip。 */}
          <HintTooltip content="问答助手" label="问答助手" className="sa-assistant-icon-help">
            <Icon name="star" size={20} />
          </HintTooltip>
        </div>
        {variant === "dialog" ? (
          <AssistantDialogDescription id="sa-assistant-desc" className="sa-assistant-subtitle">
            基于你的账单、回合、指标与归因回答
          </AssistantDialogDescription>
        ) : (
          <p id="sa-assistant-desc" className="sa-assistant-subtitle">
            基于你的账单、回合、指标与归因回答
          </p>
        )}
      </div>
      <div className="sa-assistant-header-actions">
        {variant === "dialog" && canDock && onToggleMode ? (
          <button
            type="button"
            className="sa-icon-button sa-assistant-mode-toggle"
            title={modeLabel}
            aria-label={modeLabel}
            aria-pressed={docked}
            onClick={onToggleMode}
          >
            <Icon name="chevron" size={16} />
          </button>
        ) : null}
        <Link
          to="/chat/history"
          className="sa-icon-button"
          title="问答历史"
          aria-label="问答历史"
          onClick={onClose}
        >
          <Icon name="history" size={16} />
        </Link>
        {onClose ? (
          <Tooltip delayDuration={150}>
            <TooltipTrigger asChild>
              <button type="button" className="sa-icon-button" aria-label="关闭" onClick={onClose}>
                <span aria-hidden="true">×</span>
              </button>
            </TooltipTrigger>
            <TooltipContent side="bottom">关闭</TooltipContent>
          </Tooltip>
        ) : null}
      </div>
    </header>
  );
}

/** 星星助手对话主体：悬浮窗与 `/chat` 共用同一会话、同一 SSE/工具/引用渲染。 */
export function AssistantChat({
  variant,
  data,
  canDock = false,
  docked = false,
  onToggleMode,
  onClose,
}: AssistantChatProps) {
  const [capabilitiesOpen, setCapabilitiesOpen] = useState(false);
  const { boot, capabilities, capabilitiesError, pendingPrompt, pendingTurn } = data;

  return (
    <>
      <AssistantHeader
        variant={variant}
        canDock={canDock}
        docked={docked}
        onToggleMode={onToggleMode}
        onClose={onClose}
        onOpenCapabilities={() => setCapabilitiesOpen(true)}
      />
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
