import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type {
  ChatTraceOut,
  ReportAutoStatusOut,
  ReportDetailOut,
  ReportListItemOut,
  ReportTemplateOut,
} from "@sa/api-client";
import { newIdempotencyKey } from "@sa/api-client";
import { api } from "../client";
import { formatChatDateTime } from "../lib/datetime";
import { LoadingState, Spinner } from "../components/ui/spinner";
import { ProblemView, toProblem } from "../ui/Problem";
import { toast } from "../ui/Toast";
import { TraceDetailTimeline } from "../assistant/timeline";
import { ReportPeriodPicker } from "./ReportPeriodPicker";
import {
  ReportGenerationProvider,
  generationLabel,
  useReportGeneration,
} from "./reportGeneration";
import {
  STATUS_LABELS,
  TYPE_LABELS,
  currentPeriodOf,
  isActive,
  periodLabel,
  periodYear,
  pickActiveReport,
  previousPeriodOf,
  statusClass,
  type ReportType,
} from "./reportPeriod";
import "./reports.css";

const POLL_MS = 5000;
/** 空闲时低频探测（自动报告可能在本页打开后才开始生成）。 */
const ACTIVITY_IDLE_MS = 30000;
/** 活动探测：不带 period 查最近若干个期间，每期最新 1 份即可判断是否有生成中报告。 */
const ACTIVITY_LIMIT = 1;

/** 从「上次状态 → 本次列表」中挑出刚完成的报告（列表按生成时间倒序，取最新一条）。 */
export function pickNewlyCompleted(
  previous: ReadonlyMap<string, string>,
  items: ReportListItemOut[],
): ReportListItemOut | null {
  return (
    items.find(
      (item) => item.status === "succeeded" && isActive(previous.get(item.report_id) ?? ""),
    ) ?? null
  );
}

export function Reports() {
  return (
    <ReportGenerationProvider>
      <ReportsContent />
    </ReportGenerationProvider>
  );
}

function ReportsContent() {
  const { generations, completion, viewing, track, settle, selectViewing } =
    useReportGeneration();
  const [type, setType] = useState<ReportType>("monthly");
  const [period, setPeriod] = useState(() => currentPeriodOf("monthly"));
  const [firstTradeDate, setFirstTradeDate] = useState<string | null>(null);
  const [items, setItems] = useState<ReportListItemOut[]>([]);
  const [marked, setMarked] = useState<Set<string>>(new Set());
  const [listError, setListError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [detail, setDetail] = useState<ReportDetailOut | null>(null);
  const [detailError, setDetailError] = useState<unknown>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [trace, setTrace] = useState<ChatTraceOut | null>(null);
  const [autoStatus, setAutoStatus] = useState<ReportAutoStatusOut | null>(null);
  const [template, setTemplate] = useState<ReportTemplateOut | null>(null);
  const [templateDraft, setTemplateDraft] = useState("");
  const [templateOpen, setTemplateOpen] = useState(false);
  const [templateSaving, setTemplateSaving] = useState(false);
  const [templateError, setTemplateError] = useState<string | null>(null);

  const cacheRef = useRef<Map<string, ReportListItemOut[]>>(new Map());
  const statusRef = useRef<Map<string, string>>(new Map());
  const periodRef = useRef(period);
  const handledCompletionRef = useRef<typeof completion>(null);
  /** 轮询看到的活动报告（report_id → period）：SSE 不可用时据此发现终态并刷新列表。 */
  const watchedRef = useRef<Map<string, string>>(new Map());

  const current = currentPeriodOf(type);
  const earliest = useMemo(() => {
    if (!firstTradeDate) return null;
    return type === "monthly" ? firstTradeDate.slice(0, 7) : firstTradeDate.slice(0, 4);
  }, [firstTradeDate, type]);

  const activeReport = generations.find((item) => item.type === type && !item.finished) ?? null;
  const anyActive = generations.some((item) => !item.finished);
  const activeLabel = activeReport
    ? `${generationLabel(activeReport)} ${activeReport.period} ${TYPE_LABELS[type]}`
    : null;

  const openReport = useCallback(
    async (reportId: string, reportPeriod: string, reportType: ReportType = type): Promise<void> => {
      selectViewing({ reportId, type: reportType, period: reportPeriod });
      setDetailLoading(true);
      setDetailError(null);
      setTrace(null);
      try {
        const data = await api.reports.get(reportId);
        setDetail(data);
        selectViewing({ reportId, type: data.type, period: data.period });
        if (data.turn_id) {
          const traceData = await api.chat.getTrace(data.turn_id).catch(() => null);
          setTrace(traceData);
        }
      } catch (err) {
        if (toProblem(err).code === "REPORT_NOT_READY") {
          toast.info("报告还在生成中，请稍后刷新。");
        } else {
          setDetailError(err);
        }
      } finally {
        setDetailLoading(false);
      }
    },
    [selectViewing, type],
  );

  const loadPeriod = useCallback(
    async (target: string, options: { autoOpen?: boolean } = {}): Promise<void> => {
      if (target === periodRef.current) {
        setListError(null);
        setLoading(true);
      }
      try {
        const data = await api.reports.list({ type, period: target });
        const next = data.items ?? [];
        cacheRef.current.set(target, next);
        if (next.length > 0) {
          setMarked((prev) => {
            if (prev.has(target)) return prev;
            const updated = new Set(prev);
            updated.add(target);
            return updated;
          });
        }
        if (target !== periodRef.current) return;
        setItems(next);
        const previous = statusRef.current;
        for (const item of next) {
          const before = previous.get(item.report_id);
          if (before && isActive(before) && !isActive(item.status)) {
            settle(item.report_id, item.status);
          }
        }
        const completed = pickNewlyCompleted(previous, next);
        statusRef.current = new Map(next.map((item) => [item.report_id, item.status]));
        if (completed) {
          toast.success(`${TYPE_LABELS[type]} ${completed.period} 生成完成。`);
          await openReport(completed.report_id, completed.period);
          return;
        }
        if (options.autoOpen) {
          const latest = next.find((item) => item.status === "succeeded");
          if (latest) {
            await openReport(latest.report_id, latest.period);
          } else {
            setDetail(null);
            setTrace(null);
            selectViewing(null);
          }
        }
      } catch (err) {
        if (target === periodRef.current) setListError(err);
      } finally {
        if (target === periodRef.current) setLoading(false);
      }
    },
    [type, openReport, settle, selectViewing],
  );

  /** 预取某个年份内各期间，用于日历「已生成」主题色背景（带缓存，重复调用无请求）。 */
  const ensureYear = useCallback(
    async (year: number): Promise<void> => {
      const labels: string[] = [];
      if (type === "monthly") {
        for (let month = 1; month <= 12; month += 1) {
          const value = `${year}-${String(month).padStart(2, "0")}`;
          if ((!earliest || value >= earliest) && value <= current) labels.push(value);
        }
      } else {
        const value = String(year);
        if ((!earliest || value >= earliest) && value <= current) labels.push(value);
      }
      const missing = labels.filter((label) => !cacheRef.current.has(label));
      if (missing.length === 0) return;
      const fetched = await Promise.all(
        missing.map(async (label) => {
          try {
            const data = await api.reports.list({ type, period: label });
            return [label, data.items ?? []] as const;
          } catch {
            return [label, [] as ReportListItemOut[]] as const;
          }
        }),
      );
      const found = new Set<string>();
      for (const [label, list] of fetched) {
        cacheRef.current.set(label, list);
        if (list.length > 0) found.add(label);
      }
      if (found.size > 0) {
        setMarked((prev) => {
          const updated = new Set(prev);
          for (const label of found) updated.add(label);
          return updated;
        });
      }
    },
    [type, earliest, current],
  );

  /** 探测「是否有报告正在生成」：查最近若干个期间，把 pending/running 的那条交给页面级 SSE。 */
  const refreshActivity = useCallback(async (): Promise<void> => {
    try {
      const data = await api.reports.list({ type, limit: ACTIVITY_LIMIT });
      const active = pickActiveReport(data.items ?? []);
      if (active) {
        watchedRef.current.set(active.report_id, active.period);
        track({
          reportId: active.report_id,
          type,
          period: active.period,
          status: active.status,
        });
        return;
      }
      // 活动记录消失：SSE 未收尾（断线/不可用）时由轮询兜底刷新列表与详情。
      if (watchedRef.current.size > 0) {
        const periods = new Set(watchedRef.current.values());
        watchedRef.current.clear();
        for (const item of periods) cacheRef.current.delete(item);
        if (periods.has(periodRef.current)) void loadPeriod(periodRef.current);
      }
    } catch {
      // 活动探测失败不打扰用户：保留上次已知状态，列表错误另由 ProblemView 呈现。
    }
  }, [type, track, loadPeriod]);

  const selectPeriod = useCallback(
    (next: string): void => {
      periodRef.current = next;
      setPeriod(next);
      setItems(cacheRef.current.get(next) ?? []);
      setDetail(null);
      setTrace(null);
      selectViewing(null);
      void loadPeriod(next, { autoOpen: true });
    },
    [loadPeriod, selectViewing],
  );

  // 首条账单日期 → 日历可选起始期间。
  useEffect(() => {
    let cancelled = false;
    void api.trades
      .list({ limit: 1, sort: "trade_date" })
      .then((page) => {
        if (!cancelled) setFirstTradeDate(page.items[0]?.trade_date ?? null);
      })
      .catch(() => {
        if (!cancelled) setFirstTradeDate(null);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // 月报/年报切换：重置选择并加载当期；生成状态在页面级 Context，不随 tab 重置。
  useEffect(() => {
    cacheRef.current = new Map();
    statusRef.current = new Map();
    watchedRef.current = new Map();
    const next = currentPeriodOf(type);
    periodRef.current = next;
    setPeriod(next);
    setMarked(new Set());
    setItems([]);
    setDetail(null);
    setTrace(null);
    setListError(null);
    selectViewing(null);
    void loadPeriod(next, { autoOpen: true });
    void refreshActivity();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [type]);

  useEffect(() => {
    void ensureYear(periodYear(currentPeriodOf(type)));
  }, [ensureYear, type]);

  useEffect(() => {
    void api.reports
      .autoStatus()
      .then(setAutoStatus)
      .catch(() => setAutoStatus(null));
  }, []);

  // 活动探测轮询：生成中 5s 一次；空闲 30s 一次（自动报告可能随时开始）。
  useEffect(() => {
    const timer = window.setInterval(
      () => void refreshActivity(),
      anyActive ? POLL_MS : ACTIVITY_IDLE_MS,
    );
    return () => window.clearInterval(timer);
  }, [anyActive, refreshActivity]);

  // SSE 终态（或断线后由轮询发现终态）：刷新该期间缓存与年份徽标；成功提示/自动打开交给 loadPeriod。
  useEffect(() => {
    if (!completion || handledCompletionRef.current === completion) return;
    handledCompletionRef.current = completion;
    cacheRef.current.delete(completion.period);
    if (completion.failed) {
      toast.error(completion.userMessage ?? completion.message ?? "报告生成失败，请稍后重试。");
    }
    if (completion.type === type && completion.period === periodRef.current) {
      void loadPeriod(completion.period);
    } else if (completion.type === type) {
      void ensureYear(periodYear(completion.period));
    } else {
      void refreshActivity();
    }
  }, [completion, type, loadPeriod, ensureYear, refreshActivity]);

  async function generate(target?: string): Promise<void> {
    const value = target ?? currentPeriodOf(type);
    setGenerating(true);
    try {
      const accepted = await api.reports.create({ type, period: value }, newIdempotencyKey());
      track({
        reportId: accepted.report_id,
        type,
        period: value,
        jobId: accepted.job_id,
        status: accepted.status,
      });
      toast.success(`已开始生成 ${TYPE_LABELS[type]} ${value}。`);
      periodRef.current = value;
      setPeriod(value);
      await loadPeriod(value);
    } catch (err) {
      toast.error(toProblem(err).user_message);
    } finally {
      setGenerating(false);
    }
  }

  async function openTemplateEditor(): Promise<void> {
    setTemplateOpen(true);
    setTemplateError(null);
    try {
      const data = await api.reportTemplates.get(type);
      setTemplate(data);
      setTemplateDraft(data.content);
    } catch (err) {
      setTemplateError(toProblem(err).user_message);
    }
  }

  async function saveTemplate(): Promise<void> {
    if (!template) return;
    setTemplateSaving(true);
    setTemplateError(null);
    try {
      const next = await api.reportTemplates.put(
        type,
        { content: templateDraft },
        template.skill_hash,
      );
      setTemplate(next);
      setTemplateDraft(next.content);
      toast.success("模板已保存，仅影响之后生成的报告。");
    } catch (err) {
      const problem = toProblem(err);
      setTemplateError(
        problem.code === "REPORT_TEMPLATE_CONFLICT"
          ? "模板已被其他标签页修改，请刷新后重试。"
          : problem.user_message,
      );
    } finally {
      setTemplateSaving(false);
    }
  }

  async function revertTemplate(): Promise<void> {
    setTemplateSaving(true);
    setTemplateError(null);
    try {
      const next = await api.reportTemplates.revert(type);
      setTemplate(next);
      setTemplateDraft(next.content);
      toast.success("已恢复系统默认模板。");
    } catch (err) {
      setTemplateError(toProblem(err).user_message);
    } finally {
      setTemplateSaving(false);
    }
  }

  const enabledLabel = useMemo(() => {
    if (!autoStatus) return null;
    const enabled = autoStatus.enabled;
    if (!enabled.monthly_enabled && !enabled.annual_enabled) return "自动生成：未开启";
    const parts: string[] = [];
    if (enabled.monthly_enabled) parts.push("月报");
    if (enabled.annual_enabled) parts.push("年报");
    return `自动生成：${parts.join(" / ")}已开启`;
  }, [autoStatus]);

  return (
    <div className="reports-page">
      <header className="page-head reports-head">
        <div>
          <h1>报告</h1>
          <p className="muted">
            由智能助手按你的自定义 skill.md 模板生成，正文里的数字全部来自平台只读工具。
          </p>
        </div>
        <div className="reports-head-actions">
          {enabledLabel ? <span className="reports-auto-hint">{enabledLabel}</span> : null}
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => void openTemplateEditor()}
          >
            编辑{TYPE_LABELS[type]}模板
          </button>
          <button
            type="button"
            className="btn reports-generate"
            disabled={generating || activeLabel !== null}
            aria-busy={generating || activeLabel !== null ? true : undefined}
            onClick={() => void generate()}
          >
            {activeLabel ? (
              <>
                <span className="reports-generate-icon" aria-hidden="true">
                  <Spinner />
                </span>
                {activeLabel}
              </>
            ) : generating ? (
              "提交中…"
            ) : (
              `生成本期${TYPE_LABELS[type]}`
            )}
          </button>
        </div>
      </header>

      <div className="reports-tabs" role="tablist" aria-label="报告类型">
        {(["monthly", "annual"] as ReportType[]).map((item) => (
          <button
            key={item}
            type="button"
            role="tab"
            aria-selected={type === item}
            className={`reports-tab${type === item ? " is-active" : ""}`}
            onClick={() => setType(item)}
          >
            {TYPE_LABELS[item]}
          </button>
        ))}
      </div>

      {templateOpen ? (
        <section className="reports-template" aria-label="报告模板编辑器">
          <div className="reports-template-head">
            <h2>{TYPE_LABELS[type]}模板</h2>
            <span className="muted">
              {template?.is_default ? "当前使用系统默认" : "当前使用你的自定义模板"} ·{" "}
              {template?.skill_hash?.slice(0, 19) ?? "…"}
            </span>
          </div>
          <p className="muted">
            模板中的「请调用 load_report 对比上期」等指令会随生成请求下发；保存只影响之后的新报告。
          </p>
          <textarea
            className="reports-template-editor"
            value={templateDraft}
            onChange={(event) => setTemplateDraft(event.target.value)}
            rows={18}
            spellCheck={false}
            aria-label="模板正文"
          />
          {templateError ? <p className="reports-error">{templateError}</p> : null}
          <div className="reports-template-actions">
            <button
              type="button"
              className="btn"
              disabled={templateSaving || !templateDraft.trim()}
              onClick={() => void saveTemplate()}
            >
              {templateSaving ? "保存中…" : "保存模板"}
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              disabled={templateSaving}
              onClick={() => void revertTemplate()}
            >
              恢复默认
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => setTemplateOpen(false)}
            >
              关闭
            </button>
          </div>
        </section>
      ) : null}

      <div className="reports-body">
        <section className="reports-period" aria-label="报告期间选择">
          <ReportPeriodPicker
            type={type}
            period={period}
            earliest={earliest}
            marked={marked}
            items={items}
            loading={loading}
            generating={generating}
            activeLabel={activeLabel}
            open={pickerOpen}
            onOpenChange={setPickerOpen}
            viewing={viewing}
            onSelect={selectPeriod}
            onGenerate={(value) => void generate(value)}
            onOpenReport={(reportId, reportPeriod) => void openReport(reportId, reportPeriod)}
            onViewYear={(year) => void ensureYear(year)}
          />
        </section>

        <section className="reports-detail" aria-label="报告详情">
          {detailLoading ? <LoadingState label="加载正文…" /> : null}
          {listError ? <ProblemView error={listError} onRetry={() => void loadPeriod(period)} /> : null}
          {detailError ? <ProblemView error={detailError} /> : null}
          {!detailLoading && !listError && !detailError && !detail ? (
            <div className="reports-empty">
              {items.length === 0 ? (
                <>
                  <p>
                    还没有 {periodLabel(type, period)}
                    {TYPE_LABELS[type]}。
                  </p>
                  <p className="muted">
                    从右侧日历选择其他期间，或直接生成本期；也可以在设置里开启自动生成。
                  </p>
                  <div className="reports-empty-actions">
                    <button
                      type="button"
                      className="btn reports-generate"
                      disabled={generating || activeLabel !== null}
                      aria-busy={generating || activeLabel !== null ? true : undefined}
                      onClick={() => void generate()}
                    >
                      {activeLabel ? (
                        <>
                          <span className="reports-generate-icon" aria-hidden="true">
                            <Spinner />
                          </span>
                          {activeLabel}
                        </>
                      ) : (
                        `生成本期${TYPE_LABELS[type]}`
                      )}
                    </button>
                    <button
                      type="button"
                      className="btn btn-ghost"
                      disabled={generating || activeLabel !== null}
                      onClick={() => void generate(previousPeriodOf(type))}
                    >
                      生成 {previousPeriodOf(type)}
                    </button>
                  </div>
                </>
              ) : (
                <p>该期报告尚未生成成功，可在右侧日历中查看状态或重新生成。</p>
              )}
            </div>
          ) : null}
          {detail ? (
            <>
              <div className="reports-detail-head">
                <h2>
                  {detail.period} {TYPE_LABELS[detail.type]}
                </h2>
                <span className={`reports-badge ${statusClass(detail.status)}`}>
                  {STATUS_LABELS[detail.status] ?? detail.status}
                </span>
              </div>
              <p className="muted">
                {detail.trigger === "auto" ? "自动生成" : "手动生成"} ·{" "}
                {formatChatDateTime(detail.generated_at)}
                {detail.data_as_of ? ` · 数据截至 ${detail.data_as_of}` : ""}
              </p>
              {detail.error ? <p className="reports-error">{detail.error}</p> : null}
              {detail.content ? (
                <article className="reports-markdown">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{detail.content}</ReactMarkdown>
                </article>
              ) : (
                <p className="muted">正文尚未生成。</p>
              )}
              <details className="reports-trace">
                <summary>生成过程（工具与模型调用）</summary>
                {trace ? (
                  <TraceDetailTimeline trace={trace} />
                ) : (
                  <p className="muted">无过程记录。</p>
                )}
              </details>
            </>
          ) : null}
        </section>
      </div>
    </div>
  );
}
