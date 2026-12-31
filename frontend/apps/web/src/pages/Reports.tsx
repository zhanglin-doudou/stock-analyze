import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import type {
  ChatTraceOut,
  ReportAutoStatusOut,
  ReportDetailOut,
  ReportListItemOut,
  PromptTemplateOut,
} from "@sa/api-client";
import { newIdempotencyKey } from "@sa/api-client";
import { api } from "../client";
import { formatDateTime } from "../lib/datetime";
import { LoadingState, Spinner } from "../components/ui/spinner";
import { ProblemView, toProblem } from "../ui/Problem";
import { toast } from "../ui/Toast";
import { ReportBody } from "../ui/ReportBody";
import { TraceDetailTimeline } from "../assistant/timeline";
import { ReportPeriodPicker } from "./ReportPeriodPicker";
import { SharePopover } from "../components/SharePopover";
import {
  ReportGenerationProvider,
  generationLabel,
  useReportGeneration,
} from "./reportGeneration";
import {
  REPORT_ID_PARAM,
  REPORT_TYPE_PARAM,
  STATUS_LABELS,
  TYPE_LABELS,
  currentPeriodOf,
  isActive,
  parseReportType,
  periodLabel,
  periodYear,
  pickActiveReport,
  statusClass,
  type ReportType,
} from "./reportPeriod";
import "./reports.css";

/** 活动探测：不带 period 查最近若干个期间，每期最新 1 份即可判断是否有生成中报告（仅首次/切换 tab 时各查一次）。 */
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
  const [searchParams, setSearchParams] = useSearchParams();

  /** 只在首帧读取 URL：之后 tab / 选中报告由用户操作与数据加载驱动，URL 只作为输出同步。 */
  const initialRef = useRef<{ type: ReportType; reportId: string | null } | null>(null);
  if (initialRef.current === null) {
    initialRef.current = {
      type: parseReportType(searchParams.get(REPORT_TYPE_PARAM)) ?? "monthly",
      reportId: searchParams.get(REPORT_ID_PARAM) || null,
    };
  }
  const initial = initialRef.current;
  const [type, setType] = useState<ReportType>(initial.type);
  const [period, setPeriod] = useState(() => currentPeriodOf(initial.type));
  const [firstTradeDate, setFirstTradeDate] = useState<string | null>(null);
  const [items, setItems] = useState<ReportListItemOut[]>([]);
  const [marked, setMarked] = useState<Set<string>>(new Set());
  const [listError, setListError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [loadingYears, setLoadingYears] = useState<Set<number>>(new Set());
  const [detail, setDetail] = useState<ReportDetailOut | null>(null);
  const [detailError, setDetailError] = useState<unknown>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [trace, setTrace] = useState<ChatTraceOut | null>(null);
  const [autoStatus, setAutoStatus] = useState<ReportAutoStatusOut | null>(null);
  const [template, setTemplate] = useState<PromptTemplateOut | null>(null);
  const [templateDraft, setTemplateDraft] = useState("");
  const [templateOpen, setTemplateOpen] = useState(false);
  const [templateSaving, setTemplateSaving] = useState(false);
  const [templateError, setTemplateError] = useState<string | null>(null);

  const cacheRef = useRef<Map<string, ReportListItemOut[]>>(new Map());
  const loadingYearsRef = useRef<Set<number>>(new Set());
  const statusRef = useRef<Map<string, string>>(new Map());
  const periodRef = useRef(period);
  const handledCompletionRef = useRef<typeof completion>(null);
  /** 初始 URL 的 reportId，恢复一次后置空；用于跳过默认的 autoOpen 以免覆盖深链。 */
  const restoreRef = useRef<string | null>(initial.reportId);
  const restoreStartedRef = useRef(false);
  /** reportId 属于另一个 tab 时，切 tab 的重置逻辑需保留已打开的详情。 */
  const keepViewRef = useRef<{ period: string } | null>(null);

  /**
   * URL 同步：只改 type / reportId，保留其它无关参数；全部走 replace，不污染浏览器历史。
   * 用函数式更新基于最新 query 计算，避免把旧值写回 URL。
   */
  const updateUrl = useCallback(
    (next: { type?: ReportType; reportId?: string | null }): void => {
      setSearchParams(
        (prev) => {
          const draft = new URLSearchParams(prev);
          if (next.type !== undefined) draft.set(REPORT_TYPE_PARAM, next.type);
          if (next.reportId === null) draft.delete(REPORT_ID_PARAM);
          else if (next.reportId !== undefined) draft.set(REPORT_ID_PARAM, next.reportId);
          return draft;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );

  const openReport = useCallback(
    async (
      reportId: string,
      reportPeriod = "",
      reportType: ReportType = type,
      options: { silent?: boolean } = {},
    ): Promise<ReportDetailOut | null> => {
      updateUrl({ reportId });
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
        return data;
      } catch (err) {
        if (toProblem(err).code === "REPORT_NOT_READY") {
          if (!options.silent) toast.info("报告还在生成中，请稍后刷新。");
        } else if (!options.silent) {
          setDetailError(err);
        }
        return null;
      } finally {
        setDetailLoading(false);
      }
    },
    [selectViewing, type, updateUrl],
  );

  const current = currentPeriodOf(type);
  const earliest = useMemo(() => {
    if (!firstTradeDate) return null;
    return type === "monthly" ? firstTradeDate.slice(0, 7) : firstTradeDate.slice(0, 4);
  }, [firstTradeDate, type]);

  // 一个用户同时只允许一份报告在生成：状态不按当前 tab 过滤，切 tab 后按钮仍显示生成中。
  const activeReport = generations.find((item) => !item.finished) ?? null;
  const activeLabel = activeReport
    ? `${generationLabel(activeReport)} ${activeReport.period} ${
        TYPE_LABELS[activeReport.type]
      }`
    : null;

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

  /** 按需加载某个年份内各期间（弹层打开/切换年度时触发），期间用「已生成」主题色背景（带缓存，重复调用无请求）。 */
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
      if (loadingYearsRef.current.has(year)) return;
      loadingYearsRef.current.add(year);
      setLoadingYears((prev) => new Set(prev).add(year));
      try {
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
      } finally {
        loadingYearsRef.current.delete(year);
        setLoadingYears((prev) => {
          const updated = new Set(prev);
          updated.delete(year);
          return updated;
        });
      }
    },
    [type, earliest, current],
  );

  /**
   * 一次性活动探测：首次进入/切换月年时查一次最近期间，把 pending/running 的报告交给页面级 SSE。
   * 不做定时轮询；之后的状态只由 SSE 推送，断线仅走 ReportStream 自带重连。
   */
  const probeActiveReport = useCallback(async (): Promise<void> => {
    // 月报 / 年报都要探测：任一类型有生成中的报告都视为占用，避免切 tab 或刷新后并行发起第二份。
    await Promise.all(
      (["monthly", "annual"] as ReportType[]).map(async (reportType) => {
        try {
          const data = await api.reports.list({ type: reportType, limit: ACTIVITY_LIMIT });
          const active = pickActiveReport(data.items ?? []);
          if (active) {
            track({
              reportId: active.report_id,
              type: active.type ?? reportType,
              period: active.period,
              status: active.status,
            });
          }
        } catch {
          // 活动探测失败不打扰用户：保留上次已知状态，列表错误另由 ProblemView 呈现。
        }
      }),
    );
  }, [track]);

  /** 用 URL 的 reportId 恢复详情；非法/不存在时清掉该参数并按默认期间自动打开最新报告。 */
  const restoreFromUrl = useCallback(
    async (reportId: string): Promise<void> => {
      const data = await openReport(reportId, "", type, { silent: true });
      restoreRef.current = null;
      if (!data) {
        updateUrl({ reportId: null });
        await loadPeriod(currentPeriodOf(type), { autoOpen: true });
        return;
      }
      if (data.type !== type) {
        // reportId 属于另一个 tab：切到该类型，但保留已打开的详情（不重新 autoOpen）。
        keepViewRef.current = { period: data.period };
        updateUrl({ type: data.type });
        setType(data.type);
        return;
      }
      periodRef.current = data.period;
      setPeriod(data.period);
      setItems(cacheRef.current.get(data.period) ?? []);
      void loadPeriod(data.period);
    },
    [loadPeriod, openReport, type, updateUrl],
  );

  const selectPeriod = useCallback(
    (next: string): void => {
      periodRef.current = next;
      setPeriod(next);
      setItems(cacheRef.current.get(next) ?? []);
      setDetail(null);
      setTrace(null);
      selectViewing(null);
      updateUrl({ reportId: null });
      void loadPeriod(next, { autoOpen: true });
    },
    [loadPeriod, selectViewing, updateUrl],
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
    setMarked(new Set());
    setListError(null);

    // 1) 由 URL reportId 恢复但类型不同：保留详情，只把期间切到该报告所属期间。
    const keep = keepViewRef.current;
    keepViewRef.current = null;
    if (keep) {
      periodRef.current = keep.period;
      setPeriod(keep.period);
      setItems(cacheRef.current.get(keep.period) ?? []);
      void loadPeriod(keep.period);
      void probeActiveReport();
      return;
    }

    // 2) 首次进入且 URL 带 reportId：按深链恢复，跳过 autoOpen 避免覆盖。
    // StrictMode 会重复执行挂载 effect，用 started 标记避免重复恢复。
    if (restoreRef.current) {
      if (!restoreStartedRef.current) {
        restoreStartedRef.current = true;
        void restoreFromUrl(restoreRef.current);
        void probeActiveReport();
      }
      return;
    }

    const next = currentPeriodOf(type);
    periodRef.current = next;
    setPeriod(next);
    setItems([]);
    setDetail(null);
    setTrace(null);
    selectViewing(null);
    void loadPeriod(next, { autoOpen: true });
    void probeActiveReport();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [type]);

  useEffect(() => {
    void api.reports
      .autoStatus()
      .then(setAutoStatus)
      .catch(() => setAutoStatus(null));
  }, []);

  // SSE 终态：仅做一次按需刷新（当前期间）或年份徽标刷新；不恢复任何定时轮询。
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
    }
  }, [completion, type, loadPeriod, ensureYear]);

  async function generate(target?: string): Promise<void> {
    if (generating || activeReport) return;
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
      const data = await api.promptTemplates.get("report", type);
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
      const next = await api.promptTemplates.put(
        "report",
        type,
        { content: templateDraft },
        template.content_hash,
      );
      setTemplate(next);
      setTemplateDraft(next.content);
      toast.success("模板已保存，仅影响之后生成的报告。");
    } catch (err) {
      const problem = toProblem(err);
      setTemplateError(
        problem.code === "PROMPT_TEMPLATE_CONFLICT"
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
      const next = await api.promptTemplates.revert("report", type);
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
                  <Spinner style={{ color: 'inherit' }} />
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
            onClick={() => {
              if (item === type) return;
              // 切 tab：写类型并清掉选中报告，避免 URL 残留上一个 tab 的 reportId；
              // 同时立即清空列表/详情并进入 loading，避免请求返回前闪一帧空态或上一 tab 正文。
              updateUrl({ type: item, reportId: null });
              setItems([]);
              setDetail(null);
              setTrace(null);
              setLoading(true);
              selectViewing(null);
              setType(item);
            }}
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
              {template?.content_hash?.slice(0, 19) ?? "…"}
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
          <SharePopover
            className="reports-share"
            ariaLabel="报告分享"
            shareable={Boolean(detail && detail.status === "succeeded" && detail.content)}
            hint={
              !detail
                ? "打开一份已生成的报告后可生成链接。"
                : detail.status !== "succeeded"
                  ? "报告生成完成后可生成链接。"
                  : !detail.content
                    ? "报告正文尚未生成，暂不能生成链接。"
                    : null
            }
            reloadKey={detail?.report_id ?? ""}
            loadShare={() =>
              detail ? api.shares.getForReport(detail.report_id) : Promise.resolve({ share: null })
            }
            createShare={() =>
              detail
                ? api.shares.create(detail.report_id, newIdempotencyKey())
                : Promise.resolve({ share: null })
            }
            revokeShare={(shareId) => api.shares.revoke(shareId)}
          />
          <ReportPeriodPicker
            type={type}
            period={period}
            earliest={earliest}
            marked={marked}
            items={items}
            loading={loading}
            loadingYears={loadingYears}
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
          {/* 列表请求中且尚无详情时显示 loading，避免先闪一帧「还没有报告」空态。 */}
          {!detailLoading && loading && !detail ? (
            <LoadingState label="加载报告列表…" />
          ) : null}
          {listError ? <ProblemView error={listError} onRetry={() => void loadPeriod(period)} /> : null}
          {detailError ? <ProblemView error={detailError} /> : null}
          {!loading && !detailLoading && !listError && !detailError && !detail ? (
            <div className="reports-empty">
              {items.length === 0 ? (
                <>
                  <p>
                    还没有 {periodLabel(type, period)}
                    {TYPE_LABELS[type]}。
                  </p>
                  <p className="muted">
                    从右侧日历选择其他期间，或直接生成所选期间；也可以在设置里开启自动生成。
                  </p>
                  <div className="reports-empty-actions">
                    <button
                      type="button"
                      className="btn reports-generate"
                      disabled={generating || activeLabel !== null}
                      aria-busy={generating || activeLabel !== null ? true : undefined}
                      onClick={() => void generate(period)}
                    >
                      {activeLabel ? (
                        <>
                          <span className="reports-generate-icon" aria-hidden="true">
                            <Spinner />
                          </span>
                          {activeLabel}
                        </>
                      ) : (
                        `生成 ${periodLabel(type, period)} 报告`
                      )}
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
                {formatDateTime(detail.generated_at)}
                {detail.data_as_of ? ` · 数据截至 ${detail.data_as_of}` : ""}
              </p>
              {detail.error ? <p className="reports-error">{detail.error}</p> : null}
              <ReportBody content={detail.content} />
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
