import { useId, useState } from "react";
import { useAuiState } from "@assistant-ui/react";
import type {
  ChatLlmCallTraceOut,
  ChatTimelineEventOut,
  ChatToolCallTraceOut,
  ChatTraceOut,
} from "@sa/api-client";
import { JsonPre } from "@/components/ui/json-pre";

type TimelinePayload = {
  title?: string;
  tool?: string;
  source?: string;
  status?: string;
  row_count?: number;
  latency_ms?: number;
  total_ms?: number;
  error_message?: string;
  message?: string;
  period?: string | null;
  calls?: unknown[];
  purpose?: string;
  retry?: boolean;
  attempt?: number;
  to?: string;
};

function payloadOf(event: ChatTimelineEventOut): TimelinePayload {
  return (event.payload ?? {}) as TimelinePayload;
}

const TOOL_TITLES: Record<string, string> = {
  assets_query: "资产表",
  trades_query: "流水查询",
  rounds_query: "回合列表",
  round_detail: "回合详情",
  portfolio_snapshot: "资产概览",
  performance_metrics: "绩效指标",
  attribution_summary: "五因子归因",
  nav_summary: "净值摘要",
  sector_exposure: "板块暴露",
  data_quality: "数据质量",
  metric_explain: "指标口径",
};

function displayTitle(payload: TimelinePayload): string {
  const title = payload.title || payload.tool || "工具";
  return TOOL_TITLES[title] ?? title;
}

function sourceLabel(source: string | undefined): string {
  return source === "mcp" ? "外部工具" : "内部工具";
}

/** 模型调用按 purpose 区分动作文案（2026-12-18）；未知 purpose 走「思考」兜底。 */
const MODEL_PHASE_LABELS: Record<string, { started: string; done: string; action: string }> = {
  understand_plan: {
    started: "正在理解意图并规划查询",
    done: "意图理解与查询规划完成",
    action: "意图理解与查询规划",
  },
  answer: { started: "正在组织回答", done: "回答组织完成", action: "组织回答" },
  compression: {
    started: "正在压缩较早的对话",
    done: "压缩完成",
    action: "压缩较早的对话",
  },
  "report.plan": { started: "正在规划报告", done: "报告规划完成", action: "规划报告" },
  "report.compose": { started: "正在撰写报告", done: "报告撰写完成", action: "撰写报告" },
};

function modelThinkingLabel(payload: TimelinePayload, stage: "started" | "completed"): string {
  const phase = MODEL_PHASE_LABELS[String(payload.purpose ?? "")];
  const base = phase
    ? stage === "started"
      ? phase.started
      : payload.status === "error"
        ? `${phase.action}失败`
        : phase.done
    : stage === "started"
      ? "模型正在思考"
      : payload.status === "error"
        ? "模型思考失败"
        : "模型思考完成";
  return payload.retry === true ? `正在重试 · ${base}` : base;
}

function eventLabel(event: ChatTimelineEventOut, previous: ChatTimelineEventOut | undefined): string {
  const payload = payloadOf(event);
  const title = displayTitle(payload);
  switch (event.kind) {
    case "understanding.started":
      return "正在理解用户意图";
    case "understanding.completed":
      return payload.period ? `已理解：${payload.period}` : "已理解用户意图";
    case "understanding.fallback":
      return "意图理解降级为规则匹配";
    case "plan.started":
      return "正在规划查询";
    case "plan.created":
      return `计划调用 ${payload.calls?.length ?? 0} 个工具`;
    case "model.thinking.started":
      return `${
        previous?.kind === "tool.call.succeeded" || previous?.kind === "tool.call.failed"
          ? "下一步 · "
          : ""
      }${modelThinkingLabel(payload, "started")}`;
    case "model.thinking.completed":
      return modelThinkingLabel(payload, "completed");
    case "plan.repair":
      return `计划校验未通过，正在修正（第 ${payload.attempt ?? 1} 次）`;
    case "plan.fallback":
      // to=rules：规划坏回退 RulePlanner；to=none：llm 模式失败降级直答（不是切规则）。
      return payload.to === "none"
        ? "模型规划失败，已降级直答"
        : "模型规划失败，已切换为规则查询";
    case "tool.call.started":
      return `${previous?.kind === "model.thinking.completed" ? "下一步 · " : ""}正在调用${sourceLabel(payload.source)}：${title}`;
    case "tool.call.succeeded":
      return `${title}调用成功${payload.row_count ? `（${payload.row_count} 行）` : ""}`;
    case "tool.call.failed":
      return `${title}调用失败：${payload.error_message || payload.message || "未知错误"}`;
    case "tool.call.skipped":
      return `跳过${title}`;
    case "tool.circuit_open":
      return `${title}暂时熔断`;
    case "answer.started":
      return "正在整理回答";
    case "validation.started":
      return "正在校验数字与引用";
    case "validation.passed":
      return "数字与引用校验通过";
    case "validation.failed":
      return "校验未通过，正在修正";
    case "llm.budget.exceeded":
      return "已触达本轮模型调用预算，提前收尾";
    case "fallback.triggered":
      return "已降级为结构化摘要";
    case "turn.completed":
      return "回答完成";
    case "turn.failed":
      return `处理失败${payload.message ? `：${payload.message}` : ""}`;
    default:
      return event.kind;
  }
}

function statusOf(event: ChatTimelineEventOut, isLast: boolean): "ok" | "warn" | "error" | "run" {
  if (event.kind === "tool.call.failed" || event.kind === "turn.failed") return "error";
  if (
    event.kind === "validation.failed" ||
    event.kind === "fallback.triggered" ||
    event.kind === "understanding.fallback"
  ) {
    return "warn";
  }
  if (isLast && event.kind !== "turn.completed" && event.kind !== "turn.failed") return "run";
  return "ok";
}

function summaryOf(events: ChatTimelineEventOut[]): string {
  const tools = new Set<string>();
  let totalMs = 0;
  for (const event of events) {
    const payload = payloadOf(event);
    if (event.kind === "tool.call.started" && event.call_id) tools.add(event.call_id);
    if (event.kind === "turn.completed" && payload.total_ms) totalMs = payload.total_ms;
  }
  // 2026-12-19：去掉「N 步」计数——它与事件语义对不上、有歧义；只报工具数与耗时。
  const parts = [`${tools.size} 个工具`];
  if (totalMs > 0) {
    parts.push(
      totalMs >= 1000
        ? `${Math.floor(totalMs / 1000)}.${Math.floor((totalMs % 1000) / 100)}s`
        : `${totalMs}ms`,
    );
  }
  return parts.join(" · ");
}

function markOf(status: "ok" | "warn" | "error" | "run"): string {
  return status === "error" ? "!" : status === "warn" ? "…" : status === "run" ? "•" : "✓";
}

function TimelineEventItem({
  event,
  previous,
  isLast,
}: {
  event: ChatTimelineEventOut;
  previous: ChatTimelineEventOut | undefined;
  isLast: boolean;
}) {
  const status = statusOf(event, isLast);
  return (
    <li className="sa-timeline-item" data-status={status}>
      <span className="sa-timeline-mark" aria-hidden="true">
        {markOf(status)}
      </span>
      <span className="sa-timeline-label">{eventLabel(event, previous)}</span>
      {event.kind === "tool.call.succeeded" && payloadOf(event).latency_ms ? (
        <span className="sa-timeline-meta">{payloadOf(event).latency_ms}ms</span>
      ) : null}
    </li>
  );
}

/**
 * 事件时间线。
 *
 * `markLastRunning`：最后一条是否代表“当前正在执行”。聊天窗口把最新一条移到摘要行后，
 * 历史列表的末项已不是当前步骤，需要关掉，避免旧事件被标成运行中。
 * 默认 `true`，保持报告页/历史回放等既有调用方的观感不变。
 */
export function TimelineList({
  events,
  markLastRunning = true,
}: {
  events: ChatTimelineEventOut[];
  markLastRunning?: boolean;
}) {
  return (
    <ol className="sa-timeline-list" aria-label="执行过程" aria-live="polite">
      {events.map((event, index) => (
        <TimelineEventItem
          key={`${event.seq}-${event.kind}`}
          event={event}
          previous={events[index - 1]}
          isLast={markLastRunning && index === events.length - 1}
        />
      ))}
    </ol>
  );
}

type CallStatus = "ok" | "warn" | "error" | "run";

function callStatus(status: string | null | undefined): CallStatus {
  if (status === "ok" || status === "succeeded" || status === "success") return "ok";
  if (status === "error" || status === "failed" || status === "failure") return "error";
  if (status === "running" || status === "started" || status === "pending") return "run";
  return "warn";
}

function statusText(status: string | null | undefined): string {
  if (status === "ok" || status === "succeeded" || status === "success") return "成功";
  if (status === "error" || status === "failed" || status === "failure") return "失败";
  if (status === "running" || status === "started" || status === "pending") return "进行中";
  return status || "未知";
}

/** 旧数据的新字段可能是 null/0；正数才视为有效。 */
function positiveNumberText(value: number | null | undefined): string | null {
  return typeof value === "number" && value > 0 ? String(value) : null;
}

const TOKEN_FORMAT = new Intl.NumberFormat("en-US");

/** token 计数（后端契约的 number 字段）：正数才有效，千位分隔展示。 */
function tokenNumberText(value: number | null | undefined): string | null {
  return typeof value === "number" && value > 0 ? TOKEN_FORMAT.format(value) : null;
}

function latencyText(value: number | null | undefined): string | null {
  const text = positiveNumberText(value);
  return text === null ? null : `${text}ms`;
}

function retryText(value: number | null | undefined): string | null {
  const text = positiveNumberText(value);
  return text === null ? null : `${text} 次`;
}

function metricText(value: number | null | undefined, suffix = ""): string {
  const text = positiveNumberText(value);
  return text === null ? "—" : `${text}${suffix}`;
}

function rowCountText(value: number | null | undefined): string {
  return typeof value === "number" ? `${value} 行` : "—";
}

function resultTokenText(value: number | null | undefined): string {
  const text = tokenNumberText(value);
  return text === null ? "—" : `约 ${text} tokens`;
}

function tokenCountText(value: number | null | undefined): string {
  return tokenNumberText(value) ?? "—";
}

/**
 * token 展示：有实际 usage（非 null/0）时只显示实际值；否则退化为估算；都缺失用 —。
 * 数字统一千位分隔，避免把旧数据误报为 0。
 */
function tokenText(
  estimated: number | null | undefined,
  actual: number | null | undefined,
): string {
  const used = tokenNumberText(actual);
  if (used !== null) return used;
  const estimate = tokenNumberText(estimated);
  if (estimate !== null) return `≈${estimate}`;
  return "—";
}

type TraceEntry =
  | { kind: "event"; eventIndex: number }
  | { kind: "tool"; call: ChatToolCallTraceOut }
  | { kind: "llm"; call: ChatLlmCallTraceOut };

type PendingCall = { entry: TraceEntry; eventSeq: number | null; time: number; order: number };

function timeValue(value: string | null | undefined): number {
  if (!value) return Number.POSITIVE_INFINITY;
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? Number.POSITIVE_INFINITY : parsed;
}

/** 旧数据该字段可能缺失/null；只有 number 才视为有效关联。 */
function eventSeqOf(call: { event_seq?: number | null }): number | null {
  return typeof call.event_seq === "number" ? call.event_seq : null;
}

function byFallbackOrder(left: PendingCall, right: PendingCall): number {
  if (left.time !== right.time) return left.time < right.time ? -1 : 1;
  return left.order - right.order;
}

/** 旧回合（调用无 `event_seq`）：events 与调用按时间合并，无时间的排最后。 */
function mergeByTime(events: ChatTimelineEventOut[], calls: PendingCall[]): TraceEntry[] {
  const timed: Array<{ entry: TraceEntry; time: number; order: number }> = [];
  for (const [eventIndex, event] of events.entries()) {
    timed.push({ entry: { kind: "event", eventIndex }, time: timeValue(event.at), order: timed.length });
  }
  for (const call of calls) {
    timed.push({ entry: call.entry, time: call.time, order: timed.length });
  }
  timed.sort((left, right) =>
    left.time !== right.time ? (left.time < right.time ? -1 : 1) : left.order - right.order,
  );
  return timed.map((item) => item.entry);
}

/**
 * 按后端的稳定关联 `event_seq` 把工具/LLM 调用紧跟在对应事件之后，不按 `created_at` 猜测顺序。
 *
 * - 事件按 `seq`（后端返回顺序）排列，每个事件后接 `event_seq` 指向它的事件调用；
 * - 无关联（旧回合/压缩调用等无对应事件）的调用按时间兜底追加到末尾，旧数据不丢；
 * - 整条 trace 都没有关联字段时沿用历史的时间合并顺序，旧回放观感不退化。
 */
function traceEntries(trace: ChatTraceOut): TraceEntry[] {
  const events = trace.events ?? [];
  const calls: PendingCall[] = [];
  for (const call of trace.tool_calls ?? []) {
    calls.push({
      entry: { kind: "tool", call },
      eventSeq: eventSeqOf(call),
      time: timeValue(call.created_at),
      order: calls.length,
    });
  }
  for (const call of trace.llm_calls ?? []) {
    calls.push({
      entry: { kind: "llm", call },
      eventSeq: eventSeqOf(call),
      time: timeValue(call.created_at),
      order: calls.length,
    });
  }

  const eventIndexBySeq = new Map<number, number>();
  events.forEach((event, index) => eventIndexBySeq.set(event.seq, index));

  const linked = new Map<number, TraceEntry[]>();
  const tail: PendingCall[] = [];
  for (const call of calls) {
    const index = call.eventSeq === null ? undefined : eventIndexBySeq.get(call.eventSeq);
    if (index === undefined) {
      tail.push(call);
      continue;
    }
    const bucket = linked.get(index);
    if (bucket) bucket.push(call.entry);
    else linked.set(index, [call.entry]);
  }

  if (linked.size === 0) return mergeByTime(events, calls);

  const entries: TraceEntry[] = [];
  events.forEach((_, index) => {
    entries.push({ kind: "event", eventIndex: index });
    for (const entry of linked.get(index) ?? []) entries.push(entry);
  });
  tail.sort(byFallbackOrder);
  for (const call of tail) entries.push(call.entry);
  return entries;
}

function TraceMetaRows({
  rows,
}: {
  rows: Array<[string, string | null | undefined]>;
}) {
  const visible = rows.filter(([, value]) => value);
  if (visible.length === 0) return null;
  return (
    <dl className="sa-trace-meta">
      {visible.map(([label, value]) => (
        <div key={label} className="sa-trace-meta-row">
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function ToolCallItem({ call }: { call: ChatToolCallTraceOut }) {
  const status = callStatus(call.status);
  const summaryMeta = [latencyText(call.latency_ms), retryText(call.retry_count)]
    .filter(Boolean)
    .join(" · ");
  const error = call.error_message || call.error_code || "";
  return (
    <li className="sa-timeline-item sa-trace-item" data-status={status}>
      <span className="sa-timeline-mark" aria-hidden="true">
        {markOf(status)}
      </span>
      <details className="sa-trace-call">
        <summary className="sa-trace-summary">
          <span className="sa-timeline-label">
            工具 · {call.tool || "未知工具"} · {statusText(call.status)}
          </span>
          {summaryMeta ? <span className="sa-timeline-meta">{summaryMeta}</span> : null}
          {error ? <span className="sa-trace-error">{error}</span> : null}
        </summary>
        <div className="sa-trace-body">
          <TraceMetaRows
            rows={[
              ["耗时", metricText(call.latency_ms, "ms")],
              ["重试", metricText(call.retry_count, " 次")],
              ["行数", rowCountText(call.row_count)],
              ["结果大小", metricText(call.result_bytes, " B")],
              ["结果 tokens", resultTokenText(call.result_tokens)],
              ["错误码", call.error_code || "—"],
              ["错误信息", call.error_message || "—"],
            ]}
          />
          <div className="sa-trace-payload">
            <h4>入参</h4>
            <JsonPre className="sa-trace-json" value={call.args ?? {}} />
          </div>
          <div className="sa-trace-payload">
            <h4>调用结果</h4>
            <JsonPre className="sa-trace-json" value={call.result ?? {}} />
          </div>
        </div>
      </details>
    </li>
  );
}

/** LLM 调用用途的显示名（trace `purpose` 是自由串；2026-12-18 合并调用新增 understand_plan）。
 *  只映射理解/规划系列（含历史行的 understanding/planning），其余保持原始 purpose。 */
function purposeLabel(purpose: string | null | undefined): string {
  const labels: Record<string, string> = {
    understand_plan: "理解 + 规划",
    understanding: "理解",
    planning: "规划",
  };
  return labels[purpose || ""] || purpose || "调用";
}

function LlmCallItem({ call }: { call: ChatLlmCallTraceOut }) {
  const status = callStatus(call.status);
  const model = [call.provider, call.model].filter(Boolean).join("/");
  const summaryMeta = [latencyText(call.latency_ms), retryText(call.retry_count)]
    .filter(Boolean)
    .join(" · ");
  const error = call.error_message || call.error_code || "";
  return (
    <li className="sa-timeline-item sa-trace-item" data-status={status}>
      <span className="sa-timeline-mark" aria-hidden="true">
        {markOf(status)}
      </span>
      <details className="sa-trace-call">
        <summary className="sa-trace-summary">
          <span className="sa-timeline-label">
            模型 · {purposeLabel(call.purpose)}
            {model ? ` · ${model}` : ""} · {statusText(call.status)}
          </span>
          {summaryMeta ? <span className="sa-timeline-meta">{summaryMeta}</span> : null}
          {error ? <span className="sa-trace-error">{error}</span> : null}
        </summary>
        <div className="sa-trace-body">
          <TraceMetaRows
            rows={[
              ["提示词版本", call.prompt_version || "—"],
              ["耗时", metricText(call.latency_ms, "ms")],
              ["重试", metricText(call.retry_count, " 次")],
              ["输入 tokens", tokenText(call.prompt_tokens_estimated, call.prompt_tokens)],
              [
                "输出 tokens",
                tokenText(call.completion_tokens_estimated, call.completion_tokens),
              ],
              ["合计 tokens", tokenCountText(call.total_tokens)],
              ["错误码", call.error_code || "—"],
              ["错误信息", call.error_message || "—"],
            ]}
          />
          <div className="sa-trace-payload">
            <h4>输入消息</h4>
            <JsonPre className="sa-trace-json" value={call.request ?? {}} />
          </div>
          <div className="sa-trace-payload">
            <h4>输出内容</h4>
            <JsonPre className="sa-trace-json" value={call.response ?? {}} />
          </div>
        </div>
      </details>
    </li>
  );
}

/**
 * 月报等生成过程的完整明细：保留 events 时间线，并把工具/LLM 调用挂到其 `event_seq`
 * 对应的事件之后（旧数据无关联时才按时间兜底）。
 * 调用条目可展开查看入参、结果、token 估算与错误信息。
 */
export function TraceDetailTimeline({
  trace,
  emptyText = "无过程记录。",
}: {
  trace: ChatTraceOut;
  emptyText?: string;
}) {
  const events = trace.events ?? [];
  const entries = traceEntries(trace);
  if (entries.length === 0) return <p className="muted">{emptyText}</p>;
  return (
    <ol className="sa-timeline-list sa-trace-list" aria-label="执行过程明细">
      {entries.map((entry, entryIndex) => {
        if (entry.kind === "event") {
          const event = events[entry.eventIndex];
          return (
            <TimelineEventItem
              key={`event-${event.seq}-${event.kind}`}
              event={event}
              previous={events[entry.eventIndex - 1]}
              isLast={entryIndex === entries.length - 1}
            />
          );
        }
        if (entry.kind === "tool") {
          return <ToolCallItem key={`tool-${entry.call.id ?? entry.call.seq}`} call={entry.call} />;
        }
        return <LlmCallItem key={`llm-${entry.call.id ?? entry.call.seq}`} call={entry.call} />;
      })}
    </ol>
  );
}

/**
 * 「最新消息」摘要行：始终可见的单行状态。
 *
 * - 左侧 `>` 是当前任务焦点示意，纯装饰，不进无障碍树；
 * - 文本超出时由 CSS 省略，`title` 与 DOM 文本都保留全量文案；
 * - 底部边框把它与下方的完整执行过程隔开。
 */
function LatestEventRow({
  event,
  previous,
}: {
  event: ChatTimelineEventOut;
  previous: ChatTimelineEventOut | undefined;
}) {
  const status = statusOf(event, true);
  const label = eventLabel(event, previous);
  return (
    <div className="sa-timeline-latest" data-status={status} aria-live="polite" aria-atomic="true">
      <span className="sa-timeline-focus" aria-hidden="true">
        &gt;
      </span>
      <span className="sa-timeline-latest-text" title={label}>
        {label}
      </span>
    </div>
  );
}

/**
 * 星星助手聊天消息里的执行过程。
 *
 * 默认折叠：摘要行常驻显示最新状态，展开后仍能看到完整历史时间线；最新一条已在摘要行出现，
 * 不再在时间线里重复。报告页复用的 `TraceDetailTimeline` 不经过本组件，行为保持不变。
 */
export function ExecutionProcess({
  events,
  running = false,
  defaultCollapsed = true,
  showLatestSummary = true,
}: {
  events: ChatTimelineEventOut[];
  running?: boolean;
  defaultCollapsed?: boolean;
  showLatestSummary?: boolean;
}) {
  const [open, setOpen] = useState(!defaultCollapsed);
  const panelId = useId();
  if (events.length === 0) return null;

  const summary = summaryOf(events);
  const latest = events[events.length - 1];
  const history = showLatestSummary ? events.slice(0, -1) : events;
  return (
    <div className="sa-execution">
      {showLatestSummary ? <LatestEventRow event={latest} previous={events[events.length - 2]} /> : null}
      <div className="sa-timeline">
        <button
          type="button"
          className="sa-timeline-summary"
          aria-expanded={open}
          aria-controls={panelId}
          onClick={() => setOpen((value) => !value)}
        >
          <span className="sa-timeline-chevron" aria-hidden="true">
            {open ? "▾" : "▸"}
          </span>
          <span className="sa-timeline-summary-text">
            {running ? "正在执行" : "执行过程"} · {summary}
          </span>
        </button>
        <div className="sa-timeline-panel" id={panelId} hidden={!open}>
          {history.length > 0 ? (
            <TimelineList events={history} markLastRunning={!showLatestSummary} />
          ) : (
            <p className="sa-timeline-empty">暂无更早步骤。</p>
          )}
        </div>
      </div>
    </div>
  );
}

export function ExecutionTimeline() {
  const timeline = useAuiState(
    (state) =>
      (state.message.metadata?.custom as { timeline?: ChatTimelineEventOut[] } | undefined)
        ?.timeline,
  );
  const running = useAuiState((state) => state.message.status?.type === "running");

  if (!timeline?.length) return null;
  return <ExecutionProcess events={timeline} running={running} />;
}
