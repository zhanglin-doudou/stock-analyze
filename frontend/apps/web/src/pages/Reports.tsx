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
import { LoadingState } from "../components/ui/spinner";
import { ProblemView, toProblem } from "../ui/Problem";
import { toast } from "../ui/Toast";
import { TimelineList } from "../assistant/timeline";
import "./reports.css";

type ReportType = "monthly" | "annual";

const TYPE_LABELS: Record<ReportType, string> = {
  monthly: "月报",
  annual: "年报",
};

const STATUS_LABELS: Record<string, string> = {
  pending: "排队中",
  running: "生成中",
  succeeded: "已完成",
  failed: "失败",
};

function currentPeriod(type: ReportType): string {
  const now = new Date();
  if (type === "monthly") {
    return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
  }
  return String(now.getFullYear());
}

function previousPeriod(type: ReportType): string {
  const now = new Date();
  if (type === "monthly") {
    const date = new Date(now.getFullYear(), now.getMonth() - 1, 1);
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}`;
  }
  return String(now.getFullYear() - 1);
}

function statusClass(status: string): string {
  if (status === "succeeded") return "is-ok";
  if (status === "failed") return "is-failed";
  return "is-running";
}

function isActive(status: string): boolean {
  return status === "pending" || status === "running";
}

function previewOf(item: ReportListItemOut): string {
  const text = (item.preview ?? "").replace(/\s+/g, " ").trim();
  if (!text) return "（暂无预览）";
  return text.length > 96 ? `${text.slice(0, 96)}…` : text;
}

const POLL_MS = 5000;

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
  const [type, setType] = useState<ReportType>("monthly");
  const [items, setItems] = useState<ReportListItemOut[]>([]);
  const [listError, setListError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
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

  const statusRef = useRef<Map<string, string>>(new Map());

  const openReport = useCallback(async (reportId: string): Promise<void> => {
    setDetailLoading(true);
    setDetailError(null);
    setTrace(null);
    try {
      const data = await api.reports.get(reportId);
      setDetail(data);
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
  }, []);

  const loadList = useCallback(async () => {
    setListError(null);
    try {
      const data = await api.reports.list({ type });
      const next = data.items ?? [];
      const completed = pickNewlyCompleted(statusRef.current, next);
      statusRef.current = new Map(next.map((item) => [item.report_id, item.status]));
      setItems(next);
      if (completed) {
        toast.success(`${TYPE_LABELS[completed.type]} ${completed.period} 生成完成。`);
        await openReport(completed.report_id);
      }
    } catch (err) {
      setListError(err);
    } finally {
      setLoading(false);
    }
  }, [type, openReport]);

  useEffect(() => {
    statusRef.current = new Map();
    setLoading(true);
    setDetail(null);
    setTrace(null);
    void loadList();
  }, [loadList]);

  useEffect(() => {
    void api.reports
      .autoStatus()
      .then(setAutoStatus)
      .catch(() => setAutoStatus(null));
  }, []);

  useEffect(() => {
    if (!items.some((item) => isActive(item.status))) return;
    const timer = window.setInterval(() => void loadList(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [items, loadList]);

  async function generate(period?: string): Promise<void> {
    setGenerating(true);
    try {
      await api.reports.create(
        { type, period: period ?? currentPeriod(type) },
        newIdempotencyKey(),
      );
      toast.success(`已开始生成 ${TYPE_LABELS[type]} ${period ?? currentPeriod(type)}。`);
      await loadList();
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
            className="btn"
            disabled={generating}
            onClick={() => void generate()}
          >
            {generating ? "提交中…" : `生成本期${TYPE_LABELS[type]}`}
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
        <section className="reports-list" aria-label="报告列表">
          {loading ? <LoadingState label="加载报告…" /> : null}
          {listError ? (
            <ProblemView error={listError} onRetry={() => void loadList()} />
          ) : null}
          {!loading && !listError && items.length === 0 ? (
            <div className="reports-empty">
              <p>还没有{TYPE_LABELS[type]}。</p>
              <p className="muted">
                点击右上角生成本期，或到设置里开启自动生成；也可以先手动生成
                {previousPeriod(type)} 试试。
              </p>
              <button
                type="button"
                className="btn btn-ghost"
                disabled={generating}
                onClick={() => void generate(previousPeriod(type))}
              >
                生成 {previousPeriod(type)}
              </button>
            </div>
          ) : null}
          <ul className="reports-cards">
            {items.map((item) => (
              <li key={item.report_id}>
                <button
                  type="button"
                  className={`reports-card${detail?.report_id === item.report_id ? " is-active" : ""}`}
                  onClick={() => void openReport(item.report_id)}
                >
                  <div className="reports-card-head">
                    <strong>{item.period}</strong>
                    <span className={`reports-badge ${statusClass(item.status)}`}>
                      {STATUS_LABELS[item.status] ?? item.status}
                    </span>
                    <span className="reports-trigger">
                      {item.trigger === "auto" ? "自动" : "手动"}
                    </span>
                  </div>
                  <p className="reports-card-preview">{previewOf(item)}</p>
                  <div className="reports-card-foot">
                    <span>{formatChatDateTime(item.generated_at)}</span>
                    {item.data_as_of ? <span>数据截至 {item.data_as_of}</span> : null}
                    {isActive(item.status) ? <span className="reports-pulse">生成中</span> : null}
                    {item.status === "failed" ? (
                      <span
                        role="button"
                        tabIndex={0}
                        className="reports-retry"
                        onClick={(event) => {
                          event.stopPropagation();
                          void generate(item.period);
                        }}
                        onKeyDown={(event) => {
                          if (event.key === "Enter") {
                            event.stopPropagation();
                            void generate(item.period);
                          }
                        }}
                      >
                        重试
                      </span>
                    ) : null}
                  </div>
                </button>
              </li>
            ))}
          </ul>
        </section>

        <section className="reports-detail" aria-label="报告详情">
          {detailLoading ? <LoadingState label="加载正文…" /> : null}
          {detailError ? <ProblemView error={detailError} /> : null}
          {!detailLoading && !detailError && !detail ? (
            <p className="muted reports-placeholder">选择左侧报告查看全文与生成过程。</p>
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
                {trace?.events?.length ? (
                  <TimelineList events={trace.events} />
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
