import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import type {
  ReportDoneData,
  ReportErrorData,
  ReportEvent,
  ReportMetaData,
  ReportProgressData,
  ReportStepData,
} from "@sa/api-client";
import { api } from "../client";
import { Spinner } from "../components/ui/spinner";
import { HintTooltip } from "../components/ui/tooltip";
import type { ReportType } from "./reportPeriod";

/** SSE 重连上限（指数退避 500ms × attempt）。 */
const STREAM_MAX_ATTEMPTS = 5;
const STREAM_RETRY_BASE_MS = 500;

/** 页面级共享的单个报告生成状态（月报/年报共用同一份，不随 tab/popover 卸载丢失）。 */
export interface TrackedReport {
  reportId: string;
  type: ReportType;
  period: string;
  jobId: string | null;
  status: string;
  stage: string | null;
  progress: number | null;
  message: string | null;
  latestEvent: ReportEvent | null;
  finished: boolean;
  failed: boolean;
}

/** 终态快照：页面据此刷新列表/详情（SSE 断线时由轮询兜底）。 */
export interface ReportCompletion {
  reportId: string;
  type: ReportType;
  period: string;
  status: string;
  failed: boolean;
  message: string | null;
  userMessage: string | null;
}

/** 摘要位置只渲染这一份：状态文案 + 最新一条 event 的文案。 */
export interface ReportGenerationSummary {
  label: string;
  message: string | null;
  tone: "queued" | "running" | "ok" | "failed";
  active: boolean;
}

export interface ReportGenerationValue {
  latestEvent: ReportEvent | null;
  latest: TrackedReport | null;
  summary: ReportGenerationSummary | null;
  generations: readonly TrackedReport[];
  viewing: { reportId: string; type: ReportType; period: string } | null;
  completion: ReportCompletion | null;
  track(input: {
    reportId: string;
    type: ReportType;
    period: string;
    jobId?: string | null;
    status?: string;
  }): void;
  /** 轮询兜底发现终态时收尾（SSE 断线/不可用）。 */
  settle(reportId: string, status: string): void;
  selectViewing(
    input: { reportId: string; type: ReportType; period: string } | null,
  ): void;
}

/**
 * 状态文案：只有 SSE 明确收到 `queued` 阶段才显示「排队中」；
 * 其余（含列表里的 pending/尚未收到事件）一律「生成中」。
 */
export function generationLabel(report: TrackedReport | null): string | null {
  if (!report) return null;
  if (report.failed) return "失败";
  if (report.finished) return report.status === "cancelled" ? "已取消" : "已完成";
  if (report.stage === "queued") return "排队中";
  return "生成中";
}

export function generationSummaryOf(report: TrackedReport | null): ReportGenerationSummary | null {
  const label = generationLabel(report);
  if (!report || !label) return null;
  let tone: ReportGenerationSummary["tone"] = "running";
  if (report.failed) tone = "failed";
  else if (report.finished) tone = report.status === "cancelled" ? "running" : "ok";
  else if (report.stage === "queued") tone = "queued";
  return { label, message: report.message, tone, active: !report.finished };
}

function applyReportEvent(report: TrackedReport, event: ReportEvent): TrackedReport {
  if (event.event === "meta") {
    const data = event.data as ReportMetaData;
    return {
      ...report,
      status: data.status ?? report.status,
      jobId: data.job_id ?? report.jobId,
      message: data.latest_message ?? report.message,
      latestEvent: event,
    };
  }
  if (event.event === "step") {
    const data = event.data as ReportStepData;
    return {
      ...report,
      status: data.status ?? report.status,
      // 收到步骤事件说明任务已开始执行：queued → 生成中。
      stage: report.stage === "queued" ? "generate" : report.stage,
      message: data.latest_message ?? data.message ?? report.message,
      latestEvent: event,
    };
  }
  if (event.event === "progress") {
    const data = event.data as ReportProgressData;
    return {
      ...report,
      status: data.status ?? report.status,
      stage: data.stage ?? report.stage,
      progress: typeof data.progress === "number" ? data.progress : report.progress,
      message: data.latest_message ?? data.message ?? report.message,
      latestEvent: event,
    };
  }
  if (event.event === "done") {
    const data = event.data as ReportDoneData;
    return {
      ...report,
      status: data.status ?? report.status,
      progress: 100,
      message: data.latest_message ?? data.message ?? report.message,
      latestEvent: event,
      finished: true,
      failed: false,
    };
  }
  const data = event.data as ReportErrorData;
  return {
    ...report,
    status: data.status ?? report.status,
    message: data.latest_message ?? data.user_message ?? data.message ?? report.message,
    latestEvent: event,
    finished: true,
    failed: true,
  };
}

function completionOf(report: TrackedReport, event: ReportEvent): ReportCompletion {
  const data = event.data as Partial<ReportDoneData & ReportErrorData>;
  const failed = event.event === "error";
  return {
    reportId: report.reportId,
    type: report.type,
    period: report.period,
    status: data.status ?? report.status,
    failed,
    message: (failed ? data.user_message : data.message) ?? data.latest_message ?? null,
    userMessage: data.user_message ?? null,
  };
}

export const ReportGenerationContext = createContext<ReportGenerationValue | null>(null);

export function useReportGeneration(): ReportGenerationValue {
  const value = useContext(ReportGenerationContext);
  if (!value) throw new Error("useReportGeneration 必须在 ReportGenerationProvider 内使用");
  return value;
}

interface Store {
  records: Record<string, TrackedReport>;
  latestId: string | null;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * 页面级 SSE 连接：报告详情/期间弹层只消费状态，不各自开流。
 * 断线用 `Last-Event-ID` 续传；流异常结束由页面既有的列表轮询兜底。
 */
function ReportStream({
  reportId,
  onEvent,
}: {
  reportId: string;
  onEvent: (reportId: string, event: ReportEvent) => void;
}) {
  const eventRef = useRef(onEvent);
  eventRef.current = onEvent;

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    let lastEventId: string | undefined;
    let terminated = false;
    let attempt = 0;
    let startTimer: ReturnType<typeof setTimeout> | null = null;

    async function run(): Promise<void> {
      while (!cancelled && !terminated && attempt < STREAM_MAX_ATTEMPTS) {
        try {
          for await (const event of api.reports.events(reportId, {
            lastEventId,
            signal: controller.signal,
          })) {
            if (cancelled) return;
            if (event.id) lastEventId = event.id;
            eventRef.current(reportId, event);
            if (event.event === "done" || event.event === "error") {
              terminated = true;
              return;
            }
          }
          // 流正常结束但没有终态：带 Last-Event-ID 重连。
          attempt += 1;
        } catch {
          if (cancelled) return;
          attempt += 1;
        }
        if (!terminated && !cancelled) await sleep(STREAM_RETRY_BASE_MS * attempt);
      }
    }

    // 延迟一个宏任务再建连：React 18 StrictMode 会「挂载→清理→再挂载」，
    // 同步建连会让第一次请求立即被 abort（本地看到一次 canceled 的 events）。
    // 清理时若尚未开始则直接取消定时器，只保留第二次挂载的唯一连接。
    startTimer = setTimeout(() => {
      startTimer = null;
      if (!cancelled) void run();
    }, 0);
    return () => {
      cancelled = true;
      if (startTimer !== null) {
        clearTimeout(startTimer);
        startTimer = null;
      }
      controller.abort();
    };
  }, [reportId]);

  return null;
}

export function ReportGenerationProvider({ children }: { children: ReactNode }) {
  const [store, setStore] = useState<Store>({ records: {}, latestId: null });
  const [latestEvent, setLatestEvent] = useState<ReportEvent | null>(null);
  const [viewing, setViewing] = useState<ReportGenerationValue["viewing"]>(null);
  const [completion, setCompletion] = useState<ReportCompletion | null>(null);
  const storeRef = useRef(store);
  storeRef.current = store;
  const notifiedRef = useRef<Set<string>>(new Set());

  const track = useCallback<ReportGenerationValue["track"]>((input) => {
    setStore((prev) => {
      const existing = prev.records[input.reportId];
      if (existing) {
        if (existing.finished) return prev;
        const status = input.status ?? existing.status;
        const jobId = input.jobId ?? existing.jobId;
        if (status === existing.status && jobId === existing.jobId) return prev;
        return {
          ...prev,
          records: {
            ...prev.records,
            [input.reportId]: { ...existing, status, jobId },
          },
        };
      }
      return {
        latestId: input.reportId,
        records: {
          ...prev.records,
          [input.reportId]: {
            reportId: input.reportId,
            type: input.type,
            period: input.period,
            jobId: input.jobId ?? null,
            status: input.status ?? "pending",
            stage: null,
            progress: null,
            message: null,
            latestEvent: null,
            finished: false,
            failed: false,
          },
        },
      };
    });
  }, []);

  const handleEvent = useCallback((reportId: string, event: ReportEvent) => {
    setLatestEvent(event);
    const record = storeRef.current.records[reportId];
    setStore((prev) => {
      const current = prev.records[reportId];
      if (!current) return prev;
      return {
        latestId: reportId,
        records: { ...prev.records, [reportId]: applyReportEvent(current, event) },
      };
    });

    if (event.event !== "done" && event.event !== "error") return;
    const key = `${reportId}:${event.event}`;
    if (notifiedRef.current.has(key)) return;
    notifiedRef.current.add(key);
    if (record) setCompletion(completionOf(record, event));
  }, []);

  const selectViewing = useCallback<ReportGenerationValue["selectViewing"]>((input) => {
    setViewing(input);
  }, []);

  const settle = useCallback<ReportGenerationValue["settle"]>((reportId, status) => {
    if (!["succeeded", "failed", "cancelled"].includes(status)) return;
    setStore((prev) => {
      const record = prev.records[reportId];
      if (!record || record.finished) return prev;
      return {
        ...prev,
        records: {
          ...prev.records,
          [reportId]: {
            ...record,
            status,
            finished: true,
            failed: status === "failed",
          },
        },
      };
    });
  }, []);

  const generations = useMemo(() => Object.values(store.records), [store.records]);
  const latest = store.latestId ? store.records[store.latestId] ?? null : null;
  const summary = useMemo(() => generationSummaryOf(latest), [latest]);

  const value = useMemo<ReportGenerationValue>(
    () => ({
      latestEvent,
      latest,
      summary,
      generations,
      viewing,
      completion,
      track,
      settle,
      selectViewing,
    }),
    [latestEvent, latest, summary, generations, viewing, completion, track, settle, selectViewing],
  );

  return (
    <ReportGenerationContext.Provider value={value}>
      {children}
      {generations
        .filter((item) => !item.finished)
        .map((item) => (
          <ReportStream key={item.reportId} reportId={item.reportId} onEvent={handleEvent} />
        ))}
    </ReportGenerationContext.Provider>
  );
}

/** 摘要位置（Context.Consumer 订阅）：只显示最新一条 event 的状态与文案。 */
export function ReportGenerationStatus({ compact = false }: { compact?: boolean }) {
  return (
    <ReportGenerationContext.Consumer>
      {(value) => {
        const summary = value?.summary;
        if (!summary) return null;
        return (
          <div
            className={`reports-generation-status is-${summary.tone}${
              compact ? " is-compact" : ""
            }`}
            role="status"
            aria-live="polite"
          >
            {summary.active ? (
              <span className="reports-generate-icon" aria-hidden="true">
                <Spinner />
              </span>
            ) : null}
            <span className="reports-generation-label">{summary.label}</span>
            {summary.message ? (
              // 单行省略；整条 hover（含键盘聚焦）用 tooltip 显示完整内容。
              <HintTooltip content={summary.message} className="reports-generation-tip">
                <span className="reports-generation-message">{summary.message}</span>
              </HintTooltip>
            ) : null}
          </div>
        );
      }}
    </ReportGenerationContext.Consumer>
  );
}
