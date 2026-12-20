import { useEffect, useMemo, useState, type ReactNode } from "react";
import type {
  ChatConversationOut,
  ChatReplayOut,
  ChatTraceOut,
  ChatHistoryMessageOut,
} from "@sa/api-client";
import { api } from "../client";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { JsonPre } from "@/components/ui/json-pre";
import { formatDateTime } from "../lib/datetime";
import { LoadingState } from "../components/ui/spinner";
import { ProblemView } from "../ui/Problem";
import { TraceDetailTimeline } from "../assistant/timeline";import "./chat-history.css";

type TurnRow = {
  turnId: string;
  question: string;
  answer: string;
  status: string;
  createdAt: string;
  citations: CitationItem[];
};

/** `content_json.citations` 的收窄形状（后端 ChatCitationOut；content_json 是自由 dict）。 */
type CitationItem = {
  number: number;
  citation_id: string;
  label: string;
  value: string;
  source_endpoint?: string | null;
  source_params?: Record<string, unknown> | null;
  definition_version?: string | null;
  data_as_of?: string | null;
};

function citationsOf(message: ChatHistoryMessageOut): CitationItem[] {
  const contentJson = message.content_json as { citations?: unknown } | null | undefined;
  const raw = contentJson?.citations;
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((item) => (typeof item === "object" && item !== null ? [item as CitationItem] : []));
}

/** citation_id 与 number 都能定位条目：历史回答里标记可能是 id，也可能已是序号。 */
function citationIndex(citations: CitationItem[]): Map<string, CitationItem> {
  const byKey = new Map<string, CitationItem>();
  for (const item of citations) {
    if (item.citation_id) byKey.set(item.citation_id, item);
    if (typeof item.number === "number") byKey.set(String(item.number), item);
  }
  return byKey;
}

/**
 * 标记移除后收敛标点前的空白；`[[n]]` 查不到引用时直接移除，不把内部 citation_id 泄漏到页面。
 */
function collapseMarkerSpacing(text: string): string {
  return text.replace(/\s+([，。、；：！？）】》])/g, "$1");
}

/** 详情正文：`[[id]]` 按 citations 渲染为原位引用上标（title 带引用条目）。 */
function renderAnswerWithMarkers(text: string, citations: CitationItem[]): ReactNode[] {
  const byKey = citationIndex(citations);
  const cleaned = collapseMarkerSpacing(
    text.replace(/\[\[([^\]]+)\]\]/g, (marker, key: string) => (byKey.has(key) ? marker : "")),
  );
  return cleaned.split(/(\[\[[^\]]+\]\])/g).map((part, index) => {
    const match = /^\[\[([^\]]+)\]\]$/.exec(part);
    if (!match) return <span key={index}>{part}</span>;
    const item = byKey.get(match[1]);
    return (
      <sup key={index} className="chat-cite-marker" title={item ? citationText(item) : undefined}>
        [{item?.number ?? match[1]}]
      </sup>
    );
  });
}

function citationText(item: CitationItem): string {
  const meta = [
    item.source_endpoint ? String(item.source_endpoint) : "",
    item.data_as_of ? `截至 ${item.data_as_of}` : "",
  ]
    .filter(Boolean)
    .join("，");
  const base = `[${item.number}] ${item.label}：${item.value}`;
  return meta ? `${base}（${meta}）` : base;
}

function buildTurns(conversation: ChatConversationOut): TurnRow[] {
  const byTurn = new Map<string, TurnRow>();
  for (const message of conversation.messages as ChatHistoryMessageOut[]) {
    if (!message.turn_id) continue;
    const current = byTurn.get(message.turn_id) ?? {
      turnId: message.turn_id,
      question: "",
      answer: "",
      status: message.status,
      createdAt: message.created_at,
      citations: [],
    };
    if (message.role === "user") {
      current.question = message.content;
      current.createdAt = message.created_at;
    } else {
      current.answer = message.content;
      current.status = message.status;
      current.citations = citationsOf(message);
    }
    byTurn.set(message.turn_id, current);
  }
  return [...byTurn.values()].sort(
    (left, right) => Date.parse(right.createdAt) - Date.parse(left.createdAt),
  );
}

/** 用户停止：后端 status 为 abort（兼容早期已落库的 cancelled）。 */
function isStoppedStatus(status: string): boolean {
  return status === "abort" || status === "cancelled";
}

function statusClass(status: string): string {
  if (status === "ok") return "is-ok";
  if (status === "blocked") return "is-blocked";
  if (isStoppedStatus(status)) return "is-cancelled";
  return "is-degraded";
}

function statusLabel(status: string): string {
  if (status === "ok") return "正常";
  if (status === "blocked") return "数据阻断";
  if (isStoppedStatus(status)) return "已停止";
  if (status === "needs_clarification") return "待澄清";
  return "已降级";
}

function answerPreview(answer: string, citations: CitationItem[]): string {
  const byKey = citationIndex(citations);
  const text = collapseMarkerSpacing(
    answer.replace(/\[\[([^\]]+)\]\]/g, (_, key: string) => {
      const item = byKey.get(key);
      return item ? `[${item.number}]` : "";
    }),
  )
    .replace(/\s+/g, " ")
    .trim();
  return text.length > 72 ? `${text.slice(0, 72)}…` : text || "（无回答）";
}

function TraceUnderstanding({ trace }: { trace: ChatTraceOut }) {
  const turn = trace.turn as Record<string, unknown>;
  return (
    <div className="chat-detail-section">
      <h3>理解与指代</h3>
      <div className="chat-trace-row">
        <span className="chat-trace-key">改写问题</span>
        <span className="chat-trace-value">{String(turn.resolved_query ?? "—")}</span>
      </div>
      <div className="chat-trace-row">
        <span className="chat-trace-key">状态</span>
        <span className="chat-trace-value">{String(turn.status ?? "—")}</span>
      </div>
      <details>
        <summary className="chat-trace-key">understanding JSON</summary>
        <JsonPre className="chat-detail-pre" value={turn.understanding ?? {}} />
      </details>
    </div>
  );
}

function traceEntryCount(trace: ChatTraceOut): number {
  return (
    (trace.events?.length ?? 0) +
    (trace.tool_calls?.length ?? 0) +
    (trace.llm_calls?.length ?? 0)
  );
}

export function ChatHistory() {
  const [conversation, setConversation] = useState<ChatConversationOut | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [selectedTurn, setSelectedTurn] = useState<string | null>(null);
  const [trace, setTrace] = useState<ChatTraceOut | null>(null);
  const [traceLoading, setTraceLoading] = useState(false);
  const [traceError, setTraceError] = useState<unknown>(null);
  const [replay, setReplay] = useState<ChatReplayOut | null>(null);
  const [replayError, setReplayError] = useState<unknown>(null);
  const [replayLoading, setReplayLoading] = useState(false);
  const [clearOpen, setClearOpen] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [clearError, setClearError] = useState<unknown>(null);
  const [notice, setNotice] = useState("");

  const turns = useMemo(() => (conversation ? buildTurns(conversation) : []), [conversation]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      setLoading(true);
      setError(null);
      try {
        await api.chat.ensureSession();
        const data = await api.chat.getConversation({ limit: 100 });
        if (cancelled) return;
        setConversation(data);
        setSelectedTurn((current) => current ?? buildTurns(data)[0]?.turnId ?? null);
      } catch (err) {
        if (!cancelled) setError(err);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!selectedTurn) {
      setTrace(null);
      return;
    }
    let cancelled = false;
    void (async () => {
      setTraceLoading(true);
      setTraceError(null);
      setReplay(null);
      setReplayError(null);
      try {
        const data = await api.chat.getTrace(selectedTurn);
        if (!cancelled) setTrace(data);
      } catch (err) {
        if (!cancelled) setTraceError(err);
      } finally {
        if (!cancelled) setTraceLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [selectedTurn]);

  async function clearHistory() {
    setClearing(true);
    setClearError(null);
    try {
      await api.chat.deleteConversation();
      setConversation(null);
      setSelectedTurn(null);
      setTrace(null);
      setReplay(null);
      setNotice("问答历史已清空。");
      setClearOpen(false);
    } catch (err) {
      setClearError(err);
    } finally {
      setClearing(false);
    }
  }

  async function runReplay() {
    if (!selectedTurn) return;
    setReplayLoading(true);
    setReplayError(null);
    try {
      setReplay(await api.chat.replay(selectedTurn, "deterministic"));
    } catch (err) {
      setReplayError(err);
    } finally {
      setReplayLoading(false);
    }
  }

  const selected = turns.find((turn) => turn.turnId === selectedTurn) ?? null;

  return (
    <div className="chat-history" data-testid="chat-history-page">
      <header className="chat-history-head">
        <div>
          <h1 className="chat-history-title">问答历史</h1>
          <p className="chat-history-sub">
            每次提问都会保存理解、工具调用、模型调用和最终回答；可以在这里逐轮回看并做确定性回放。
          </p>
        </div>
        <div className="chat-history-actions">
          <AlertDialog open={clearOpen} onOpenChange={setClearOpen}>
            <AlertDialogTrigger asChild>
              <Button
                variant="outline"
                size="sm"
                className="tw-border-danger tw-text-danger hover:tw-bg-danger-soft"
                disabled={clearing || turns.length === 0}
              >
                清空问答历史
              </Button>
            </AlertDialogTrigger>
            <AlertDialogContent>
              <AlertDialogHeader>
                <AlertDialogTitle>确认清空问答历史？</AlertDialogTitle>
                <AlertDialogDescription>
                  清空后当前会话与历史轮次将不再显示，且无法恢复。请确认是否继续。
                </AlertDialogDescription>
              </AlertDialogHeader>
              <AlertDialogFooter>
                <AlertDialogCancel>取消</AlertDialogCancel>
                <AlertDialogAction
                  className="tw-bg-destructive tw-text-destructive-foreground hover:tw-opacity-90"
                  disabled={clearing}
                  onClick={(event) => {
                    event.preventDefault();
                    void clearHistory();
                  }}
                >
                  {clearing ? "清空中…" : "确认清空"}
                </AlertDialogAction>
              </AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
        </div>
      </header>

      {notice ? (
        <p className="chat-history-notice" role="status">
          {notice}
        </p>
      ) : null}
      <ProblemView error={clearError} />

      {loading ? <LoadingState label="加载中…" /> : null}
      <ProblemView error={error} />
      {!loading && !error && turns.length === 0 ? (
        <div className="chat-history-card chat-history-empty">
          还没有问答记录。点击右下角的「星星助手」开始第一次提问。
        </div>
      ) : null}

      {turns.length > 0 ? (
        <div className="chat-history-grid">
          <aside className="chat-history-card chat-history-list" aria-label="问答轮次">
            <div className="chat-history-list-head">共 {turns.length} 轮 · 最新在前</div>
            {turns.map((turn) => (
              <div
                key={turn.turnId}
                className={`chat-turn${turn.turnId === selectedTurn ? " is-active" : ""}`}
              >
                <button
                  type="button"
                  className="chat-turn-button"
                  onClick={() => setSelectedTurn(turn.turnId)}
                >
                  <div className="chat-turn-question">{turn.question || "（无问题）"}</div>
                  <div className="chat-turn-preview">{answerPreview(turn.answer, turn.citations)}</div>
                </button>
                <div className="chat-turn-meta">
                  <span className={`chat-history-status ${statusClass(turn.status)}`}>
                    {statusLabel(turn.status)}
                  </span>
                  <span>{formatDateTime(turn.createdAt)}</span>
                </div>
              </div>
            ))}
          </aside>

          <article className="chat-history-card chat-history-detail">
            {selected ? (
              <>
                <h2 className="chat-detail-question">{selected.question || "（无问题）"}</h2>
                <div className="chat-detail-actions">
                  <span className={`chat-history-status ${statusClass(selected.status)}`}>
                    {statusLabel(selected.status)}
                  </span>
                  <button
                    type="button"
                    className="btn"
                    disabled={replayLoading}
                    onClick={() => void runReplay()}
                  >
                    {replayLoading ? <LoadingState label="回放中…" /> : "回放（确定性）"}
                  </button>
                </div>
                <div className="chat-detail-answer">
                  {selected.answer
                    ? renderAnswerWithMarkers(selected.answer, selected.citations)
                    : "（无回答）"}
                </div>
                {selected.citations.length > 0 ? (
                  <details className="chat-detail-section chat-detail-citations">
                    <summary className="chat-trace-key">
                      数据来源（{selected.citations.length}）
                    </summary>
                    <ul className="chat-citation-list">
                      {selected.citations.map((item, index) => (
                        <li key={item.citation_id || String(item.number ?? index)}>
                          {citationText(item)}
                        </li>
                      ))}
                    </ul>
                  </details>
                ) : null}
                <ProblemView error={replayError} />
                {replay ? (
                  replay.match ? (
                    <p className="chat-replay-ok">回放结果与原始回答一致。</p>
                  ) : (
                    <div className="chat-replay-diff">
                      <strong>回放存在差异</strong>
                      <JsonPre className="chat-detail-pre" value={replay.diffs} />
                    </div>
                  )
                ) : null}

                <div className="chat-detail-section">
                  <h3>回放轨迹</h3>
                  {traceLoading ? <LoadingState label="加载轨迹中…" /> : null}
                  <ProblemView error={traceError} />
                  {trace ? (
                    <>
                      <TraceUnderstanding trace={trace} />
                      <div className="chat-detail-section">
                        <h3>执行过程（{traceEntryCount(trace)}）</h3>
                        <TraceDetailTimeline
                          trace={trace}
                          emptyText="无过程记录（旧回合或已超过 180 天）。"
                        />
                      </div>
                    </>
                  ) : null}
                </div>
              </>
            ) : (
              <p className="muted">从左侧选择一轮问答。</p>
            )}
          </article>
        </div>
      ) : null}
    </div>
  );
}
