import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MutableRefObject,
  type ReactNode,
} from "react";
import {
  AssistantRuntimeProvider,
  useLocalRuntime,
  type ChatModelAdapter,
  type ChatModelRunResult,
} from "@assistant-ui/react";
import { MarkdownTextPrimitive } from "@assistant-ui/react-markdown";
import {
  ComposerPrimitive,
  MessagePrimitive,
  ThreadPrimitive,
  useAui,
  useAuiState,
  type ThreadMessage,
  type ThreadMessageLike,
} from "@assistant-ui/react";
import remarkGfm from "remark-gfm";
import {
  isApiProblemError,
  type ChatConversationOut,
  type ChatMessageOut,
  type ChatPendingTurnOut,
  type ChatTimelineEventOut,
} from "@sa/api-client";
import { api } from "../client";
import { formatChatTime } from "../lib/datetime";
import { LoadingState } from "../components/ui/spinner";
import { parseSse } from "./sse";
import { ExecutionTimeline } from "./timeline";
import "./assistant.css";

function MarkdownText() {
  return <MarkdownTextPrimitive remarkPlugins={[remarkGfm]} className="sa-markdown" />;
}

function messageText(message: ThreadMessageLike): string {
  const content = message.content;
  if (typeof content === "string") return content;
  return content
    .filter((part): part is { type: "text"; text: string } => part.type === "text")
    .map((part) => part.text)
    .join("\n");
}

const STOPPED_TEXT = "用户已停止对话";
const PAUSED_TEXT = "已暂停，可继续。";

/** 用户停止(=暂停)/历史已停：后端 status 为 paused（兼容旧 abort/cancelled）。 */
function isStoppedStatus(status: string | undefined): boolean {
  return status === "paused" || status === "abort" || status === "cancelled";
}

function isAwaitingInput(status: string | undefined): boolean {
  return status === "awaiting_input";
}

/** 待处理轮次（暂停可 resume；澄清可 clarify）：重开对话时据此续跑/弹澄清。 */
export type PendingTurn = ChatPendingTurnOut;

export function toInitialMessages(conversation: ChatConversationOut): ThreadMessageLike[] {
  return [...(conversation.messages ?? [])]
    .sort((left, right) => {
      const byTime = Date.parse(left.created_at) - Date.parse(right.created_at);
      return byTime !== 0 ? byTime : left.message_id.localeCompare(right.message_id);
    })
    .filter((message) => message.content.trim().length > 0)
    .map((message) => ({
      id: message.message_id,
      role: message.role,
      content: [{ type: "text", text: message.content }],
      createdAt: new Date(message.created_at),
      ...(message.role === "assistant"
        ? {
            status: isStoppedStatus(message.status)
              ? { type: "incomplete" as const, reason: "cancelled" as const }
              : { type: "complete" as const, reason: "stop" as const },
          }
        : {}),
    }));
}

function renderAnswer(data: ChatMessageOut): string {
  const citations = data.citations ?? [];
  // 标记可能写 citation_id，也可能写编号（历史/降级数据）：两种键都能定位引用。
  const numbers = new Map<string, number>();
  for (const item of citations) {
    if (item.citation_id) numbers.set(item.citation_id, item.number);
    if (typeof item.number === "number") numbers.set(String(item.number), item.number);
  }
  let removedMarker = false;
  let text = data.answer.replace(/\[\[([^\]]+)\]\]/g, (_, id: string) => {
    const number = numbers.get(id);
    if (number === undefined) {
      // 引用条目缺失：直接移除标记，避免把内部 citation_id 暴露到回答里。
      removedMarker = true;
      return "";
    }
    return `[${number}]`;
  });
  if (removedMarker) {
    // 标记移除后收敛标点前多余空白（不做数字整形）。
    text = text.replace(/\s+([，。、；：！？）】》])/g, "$1");
  }

  // 暂停/已停止：不叠加降级提示与数据来源；暂停保留可继续语义。
  if (isStoppedStatus(data.status)) {
    return text.trim() ? text : data.status === "paused" ? PAUSED_TEXT : STOPPED_TEXT;
  }

  // 澄清挂起：直接展示后端给出的澄清问题（自动弹框的另一处入口）。
  if (isAwaitingInput(data.status)) {
    const prompt = (data.pending_prompt ?? {}) as { question?: string };
    return prompt.question || "需要补充一点信息，请在输入框补充后发送。";
  }

  if (!text.trim()) text = "星星助手暂时没有拿到可回答的数据。";

  if (data.status !== "ok" || data.fallback || data.what_to_do) {
    const reason =
      data.degrade_message ||
      data.degrade_reason ||
      (data.status === "needs_clarification" ? "需要补充一点信息" : "本次回答已降级");
    const action = data.what_to_do ? `\n>\n> ${data.what_to_do}` : "";
    text = `> ${reason}${action}\n\n${text}`;
  }

  if (citations.length > 0) {
    const sources = citations
      .map(
        (item) =>
          `- [${item.number}] ${item.label}：${item.value}（${item.source_endpoint}${
            item.data_as_of ? `，截至 ${item.data_as_of}` : ""
          }）`,
      )
      .join("\n");
    text = `${text}\n\n**数据来源**\n${sources}`;
  }
  return text;
}

/** 当前在途回合 id：adapter 在 meta 事件写入，停止按钮读取后调 API-122。 */
const TurnIdContext = createContext<MutableRefObject<string | null>>({ current: null });
function useTurnIdRef(): MutableRefObject<string | null> {
  return useContext(TurnIdContext);
}

export function createChatAdapter(
  sessionId: string,
  turnIdRef: MutableRefObject<string | null> = { current: null },
  pendingTurnRef: MutableRefObject<PendingTurn | null> = { current: null },
  onPendingConsumed: () => void = () => undefined,
  onTurnDone: (message: ChatMessageOut) => void = () => undefined,
): ChatModelAdapter {
  return {
    async *run({ messages, abortSignal }) {
      const lastUser = [...messages].reverse().find((message) => message.role === "user");
      const prompt = lastUser ? messageText(lastUser).trim() : "";
      if (!prompt) {
        yield { content: [{ type: "text" as const, text: "请先输入一个问题。" }] };
        return;
      }
      let timeline: ChatTimelineEventOut[] = [];
      // 停止后 assistant-ui 的状态：incomplete/cancelled 即「已中止」，前端据此显示已暂停。
      const stoppedStatus = { type: "incomplete" as const, reason: "cancelled" as const };
      const update = (text: string, stopped = false) => ({
        // step 可能先于首个 delta 到达；用零宽占位确保 assistant-ui 先建立消息气泡。
        content: [{ type: "text" as const, text: text || "\u200b" }],
        metadata: { custom: { timeline } },
        ...(stopped ? { status: stoppedStatus } : {}),
      });
      // text 提到 try 外：abort 时 catch 能保留已收到的分片，再追加停止说明。
      let text = "";
      try {
        // 重开对话时存在待澄清轮次：本次输入作为澄清补充，恢复挂起节点并续跑。
        const pending = pendingTurnRef.current;
        if (pending) {
          // awaiting_input：本次输入作为澄清补充走 clarify；
          // paused：发新消息会让后端把旧轮次置为 abort（不可恢复），同步清掉「继续」提示。
          pendingTurnRef.current = null;
          onPendingConsumed();
        }
        let response: Response;
        if (pending && pending.status === "awaiting_input") {
          response = await api.chat.clarifyTurn(
            pending.turn_id,
            { answer_text: prompt },
            { signal: abortSignal },
          );
        } else {
          response = await api.chat.streamMessage(
            sessionId,
            { message: prompt },
            { signal: abortSignal },
          );
        }
        const contentType = response.headers.get("content-type") ?? "";
        if (!contentType.includes("text/event-stream")) {
          const data = (await response.json()) as ChatMessageOut;
          timeline = data.timeline ?? [];
          yield update(renderAnswer(data));
          onTurnDone(data);
          return;
        }

        for await (const event of parseSse(response)) {
          if (event.event === "meta") {
            turnIdRef.current = (event.data as { turn_id?: string }).turn_id ?? null;
          } else if (event.event === "step") {
            const next = event.data as ChatTimelineEventOut;
            timeline = [...timeline.filter((item) => item.seq !== next.seq), next].sort(
              (left, right) => left.seq - right.seq,
            );
            yield update(text);
          } else if (event.event === "delta") {
            const delta = (event.data as { text?: string }).text ?? "";
            if (!delta) continue;
            text += delta;
            yield update(text);
          } else if (event.event === "done") {
            const message = (event.data as { message?: ChatMessageOut }).message;
            if (message) {
              timeline = message.timeline ?? timeline;
              yield update(renderAnswer(message), isStoppedStatus(message.status));
              // 现场落定即登记待处理轮次：澄清挂起时下一条输入直接走 clarify。
              onTurnDone(message);
            }
            return;
          } else if (event.event === "error") {
            const problem = event.data as { user_message?: string; what_to_do?: string };
            throw new Error(
              `${problem.user_message ?? "模型服务暂不可用"}${problem.what_to_do ? ` ${problem.what_to_do}` : ""}`,
            );
          }
        }
      } catch (err) {
        // 用户点「停止」→ composer.cancel() 中断 fetch：保留已收分片并追加停止说明。
        if (err instanceof Error && err.name === "AbortError") {
          yield update(text ? `${text}\n\n${STOPPED_TEXT}` : STOPPED_TEXT, true);
          return;
        }
        const message = isApiProblemError(err)
          ? `${err.user_message}${err.what_to_do ? ` ${err.what_to_do}` : ""}`
          : err instanceof Error
            ? err.message
            : "星星助手暂时不可用，请稍后重试。";
        yield update(`> ⚠ ${message}`);
      }
    },
  };
}

function toThreadMessageLike(message: ThreadMessage): ThreadMessageLike {
  return {
    id: message.id,
    role: message.role,
    content: message.content as ThreadMessageLike["content"],
    createdAt: message.createdAt,
    status: message.status,
  };
}

function LoadEarlier({ initialCursor }: { initialCursor: string | null }) {
  const aui = useAui();
  const current = useAuiState((state) => state.thread.messages);
  const [cursor, setCursor] = useState(initialCursor);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!cursor) return null;

  async function load() {
    setLoading(true);
    setError(null);
    try {
      const data = await api.chat.getConversation({ limit: 8, before_id: cursor ?? undefined });
      const older = toInitialMessages(data);
      aui.thread.reset([...older, ...current.map(toThreadMessageLike)]);
      setCursor(data.next_cursor ?? null);
    } catch {
      setError("加载失败，请重试。");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="sa-load-earlier">
      {error ? (
        <span className="sa-load-earlier-error" role="alert">
          {error}
        </span>
      ) : null}
      {loading ? <LoadingState /> :
      <button
        type="button"
        className="sa-load-earlier-button"
        onClick={() => void load()}
        disabled={loading}
        aria-busy={loading}
      >
        加载更多
      </button>}
    </div>
  );
}

function MessageTimestamp() {
  const createdAt = useAuiState((state) => state.message.createdAt);
  return <time className="sa-message-time">{formatChatTime(createdAt)}</time>;
}

function MessageStoppedBadge() {
  const stopped = useAuiState(
    (state) =>
      state.message.status?.type === "incomplete" && state.message.status.reason === "cancelled",
  );
  return stopped ? <span className="sa-message-stopped">已暂停</span> : null;
}

function ChatMessage() {
  return (
    <MessagePrimitive.Root>
      <MessagePrimitive.If user>
        <div className="sa-message" data-role="user">
          <div className="sa-message-stack">
            <div className="sa-message-bubble">
              <MessagePrimitive.Parts />
            </div>
            <MessageTimestamp />
          </div>
        </div>
      </MessagePrimitive.If>
      <MessagePrimitive.If assistant>
        <div className="sa-message" data-role="assistant">
          <div className="sa-message-stack">
            <div className="sa-message-bubble">
              <ExecutionTimeline />
              <MessagePrimitive.Parts components={{ Text: MarkdownText }} />
            </div>
            <div className="sa-message-meta">
              <MessageStoppedBadge />
              <MessageTimestamp />
            </div>
          </div>
        </div>
      </MessagePrimitive.If>
    </MessagePrimitive.Root>
  );
}

export type PendingPrompt = { text: string; nonce: number };

function PromptComposer({
  pendingPrompt,
  onPromptConsumed,
  onPaused,
  clarifyQuestion = null,
}: {
  pendingPrompt: PendingPrompt | null;
  onPromptConsumed: () => void;
  onPaused: (turnId: string) => void;
  clarifyQuestion?: string | null;
}) {
  const aui = useAui();
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const consumedRef = useRef(onPromptConsumed);
  consumedRef.current = onPromptConsumed;
  const turnIdRef = useTurnIdRef();
  const [stopping, setStopping] = useState(false);

  async function handleStop() {
    const turnId = turnIdRef.current;
    if (!turnId) {
      // meta 还没到，拿不到 turn_id：只能本地中断，等后端断流。
      aui.composer.cancel();
      return;
    }
    // 停止=暂停：等后端推 done(status=paused)，由 adapter 落定消息；随后展示「继续」。
    setStopping(true);
    try {
      const result = await api.chat.stopTurn(turnId);
      if (result.status === "paused" || result.status === "cancelled") {
        onPaused(turnId);
      }
    } catch {
      // 暂停请求失败：退化为本地中断，后端断流后仍会落库 paused。
      aui.composer.cancel();
    } finally {
      setStopping(false);
    }
  }

  useEffect(() => {
    if (!pendingPrompt) return;
    // 先写入再聚焦：覆盖已有草稿；由父组件在能力弹窗点击示例问法时触发。
    aui.composer.setText(pendingPrompt.text);
    inputRef.current?.focus();
    consumedRef.current();
  }, [aui, pendingPrompt]);

  return (
    <ComposerPrimitive.Root className="sa-assistant-composer">
      <ComposerPrimitive.Input
        ref={inputRef}
        className="sa-assistant-input"
        placeholder={
          clarifyQuestion
            ? `需要补充：${clarifyQuestion}`
            : "问点什么，比如：这个月为什么亏？"
        }
        rows={1}
        aria-label="向星星助手提问"
      />
      <ThreadPrimitive.If running={false}>
        <ComposerPrimitive.Send className="sa-send">发送</ComposerPrimitive.Send>
      </ThreadPrimitive.If>
      <ThreadPrimitive.If running>
        <button
          type="button"
          className="sa-stop"
          onClick={() => void handleStop()}
          disabled={stopping}
          aria-label="暂停回答"
          aria-busy={stopping}
        >
          {stopping ? "暂停中…" : "暂停"}
        </button>
      </ThreadPrimitive.If>
    </ComposerPrimitive.Root>
  );
}

function resumeErrorMessage(err: unknown): string {
  return isApiProblemError(err)
    ? `${err.user_message}${err.what_to_do ? ` ${err.what_to_do}` : ""}`
    : err instanceof Error
      ? err.message
      : "继续失败，请稍后重试。";
}

type ResumeStreamOptions = {
  turnId: string;
  initialText: string;
  initialTimeline: ChatTimelineEventOut[];
  abortSignal: AbortSignal;
  turnIdRef: MutableRefObject<string | null>;
  onDone: (message: ChatMessageOut) => void;
  onError: (message: string) => void;
};

/** 将 API-123 的恢复事件直接转成 assistant-ui run 更新，驱动当前对话气泡。 */
async function* resumeTurnStream({
  turnId,
  initialText,
  initialTimeline,
  abortSignal,
  turnIdRef,
  onDone,
  onError,
}: ResumeStreamOptions): AsyncGenerator<ChatModelRunResult, void, unknown> {
  let timeline = initialTimeline;
  let text = initialText;
  let replayedAnswer = "";
  const stoppedStatus = { type: "incomplete" as const, reason: "cancelled" as const };
  const update = (value: string, stopped = false): ChatModelRunResult => ({
    content: [{ type: "text" as const, text: value || "\u200b" }],
    metadata: { custom: { timeline } },
    ...(stopped ? { status: stoppedStatus } : {}),
  });

  turnIdRef.current = turnId;
  // 恢复查询期间先保留暂停前的回答，避免新 run 建立时出现空气泡。
  yield update(text);
  try {
    const response = await api.chat.resumeTurn(turnId, { signal: abortSignal });
    const finish = (message: ChatMessageOut): ChatModelRunResult => {
      timeline = message.timeline ?? timeline;
      return update(renderAnswer(message), isStoppedStatus(message.status));
    };
    if (!(response.headers.get("content-type") ?? "").includes("text/event-stream")) {
      const message = (await response.json()) as ChatMessageOut;
      yield finish(message);
      onDone(message);
      return;
    }

    for await (const event of parseSse(response)) {
      if (event.event === "meta") {
        turnIdRef.current = (event.data as { turn_id?: string }).turn_id ?? turnId;
      } else if (event.event === "step") {
        const next = event.data as ChatTimelineEventOut;
        timeline = [...timeline.filter((item) => item.seq !== next.seq), next].sort(
          (left, right) => left.seq - right.seq,
        );
        yield update(text);
      } else if (event.event === "delta") {
        const delta = (event.data as { text?: string }).text ?? "";
        if (!delta) continue;
        // 后端恢复流从最终答案开头重放；暂停文本若是其前缀则保留到流超过它。
        replayedAnswer += delta;
        const overlapsPausedText =
          initialText.startsWith(replayedAnswer) || replayedAnswer.startsWith(initialText);
        text = overlapsPausedText && initialText.length > replayedAnswer.length
          ? initialText
          : replayedAnswer;
        yield update(text);
      } else if (event.event === "done") {
        const message = (event.data as { message?: ChatMessageOut }).message;
        if (message) {
          yield finish(message);
          onDone(message);
        }
        return;
      } else if (event.event === "error") {
        const problem = event.data as { user_message?: string; what_to_do?: string };
        throw new Error(
          `${problem.user_message ?? "继续失败"}${problem.what_to_do ? ` ${problem.what_to_do}` : ""}`,
        );
      }
    }
    throw new Error("恢复流中断，请重试。");
  } catch (err) {
    if (err instanceof Error && err.name === "AbortError") {
      yield update(text ? `${text}\n\n${STOPPED_TEXT}` : STOPPED_TEXT, true);
      return;
    }
    onError(resumeErrorMessage(err));
    // 恢复失败保留当前回答与「继续」入口，不用错误文案覆盖暂停前输出。
    yield update(text, true);
  }
}

function ResumeBanner({
  pendingTurn,
  onDone,
}: {
  pendingTurn: PendingTurn;
  onDone: (message: ChatMessageOut) => void;
}) {
  const aui = useAui();
  const turnIdRef = useTurnIdRef();
  const [resuming, setResuming] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleResume() {
    setResuming(true);
    setError(null);
    try {
      const previous = [...aui.thread.getState().messages]
        .reverse()
        .find((message) => message.role === "assistant");
      if (!previous) throw new Error("找不到暂停前的回答，请重新提问。");
      const parentId = aui.thread.message({ id: previous.id }).getState().parentId;
      const initialTimeline =
        (previous.metadata?.custom as { timeline?: ChatTimelineEventOut[] } | undefined)?.timeline ??
        [];
      await aui.thread.resumeRun({
        parentId,
        sourceId: previous.id,
        stream: ({ abortSignal }) =>
          resumeTurnStream({
            turnId: pendingTurn.turn_id,
            initialText: messageText(toThreadMessageLike(previous)),
            initialTimeline,
            abortSignal,
            turnIdRef,
            onDone,
            onError: setError,
          }),
      });
    } catch (err) {
      setError(resumeErrorMessage(err));
    } finally {
      setResuming(false);
    }
  }

  return (
    <div className="sa-resume-banner" role="status">
      <span>上次回答已暂停。</span>
      {error ? (
        <span className="sa-resume-error" role="alert">
          {error}
        </span>
      ) : null}
      <button
        type="button"
        className="sa-resume-button"
        onClick={() => void handleResume()}
        disabled={resuming}
      >
        {resuming ? "继续中…" : "继续"}
      </button>
    </div>
  );
}

export function AssistantThread({
  initialCursor,
  suggestions = [],
  pendingPrompt = null,
  onPromptConsumed,
  pendingTurn = null,
  onResumeDone,
  onPaused,
}: {
  initialCursor: string | null;
  suggestions?: string[];
  pendingPrompt?: PendingPrompt | null;
  onPromptConsumed?: () => void;
  pendingTurn?: PendingTurn | null;
  onResumeDone?: (message: ChatMessageOut) => void;
  onPaused?: (turnId: string) => void;
}) {
  const clarifyQuestion =
    pendingTurn?.status === "awaiting_input"
      ? ((pendingTurn.pending_prompt ?? {}) as { question?: string }).question ?? pendingTurn.question
      : null;
  return (
    <ThreadPrimitive.Root className="sa-assistant-thread">
      <ThreadPrimitive.Viewport className="sa-assistant-viewport" autoScroll>
        <LoadEarlier initialCursor={initialCursor} />
        <ThreadPrimitive.Empty>
          <div className="sa-assistant-empty">
            <div>
              <strong>星星助手</strong>
              <br />
              基于你的账单、回合、指标和归因回答；每个数字都能在“数据来源”里找到出处。
            </div>
            {suggestions.length > 0 ? (
              <div className="sa-suggestions">
                {suggestions.map((prompt) => (
                  <ThreadPrimitive.Suggestion key={prompt} prompt={prompt} send className="sa-suggestion">
                    {prompt}
                  </ThreadPrimitive.Suggestion>
                ))}
              </div>
            ) : null}
          </div>
        </ThreadPrimitive.Empty>
        <ThreadPrimitive.Messages>{() => <ChatMessage />}</ThreadPrimitive.Messages>
        <ThreadPrimitive.If running>
          <LoadingState label="星星正在看数据…" className="sa-thinking" />
        </ThreadPrimitive.If>
      </ThreadPrimitive.Viewport>
      {pendingTurn && pendingTurn.status === "paused" ? (
        <ResumeBanner
          key={pendingTurn.turn_id}
          pendingTurn={pendingTurn}
          onDone={onResumeDone ?? (() => undefined)}
        />
      ) : null}
      <PromptComposer
        pendingPrompt={pendingPrompt}
        onPromptConsumed={onPromptConsumed ?? (() => undefined)}
        onPaused={onPaused ?? (() => undefined)}
        clarifyQuestion={clarifyQuestion}
      />
    </ThreadPrimitive.Root>
  );
}

export function AssistantSessionProvider({
  sessionId,
  initialMessages,
  pendingTurn = null,
  onPendingConsumed,
  onTurnDone,
  children,
}: {
  sessionId: string;
  initialMessages: ThreadMessageLike[];
  pendingTurn?: PendingTurn | null;
  onPendingConsumed?: () => void;
  onTurnDone?: (message: ChatMessageOut) => void;
  children: ReactNode;
}) {
  const turnIdRef = useRef<string | null>(null);
  const pendingTurnRef = useRef<PendingTurn | null>(pendingTurn);
  const consumedRef = useRef(onPendingConsumed);
  consumedRef.current = onPendingConsumed;
  const turnDoneRef = useRef(onTurnDone);
  turnDoneRef.current = onTurnDone;
  useEffect(() => {
    pendingTurnRef.current = pendingTurn;
  }, [pendingTurn]);
  const adapter = useMemo(
    () =>
      createChatAdapter(
        sessionId,
        turnIdRef,
        pendingTurnRef,
        () => consumedRef.current?.(),
        (message) => turnDoneRef.current?.(message),
      ),
    [sessionId],
  );
  const runtime = useLocalRuntime(adapter, { initialMessages });
  return (
    <TurnIdContext.Provider value={turnIdRef}>
      <AssistantRuntimeProvider runtime={runtime}>{children}</AssistantRuntimeProvider>
    </TurnIdContext.Provider>
  );
}
