import { useCallback, useEffect, useRef, useState } from "react";
import type { ReportListItemOut } from "@sa/api-client";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Spinner } from "@/components/ui/spinner";
import { formatDateTime } from "../lib/datetime";
import { ReportGenerationStatus } from "./reportGeneration";
import {
  STATUS_LABELS,
  TYPE_LABELS,
  currentPeriodOf,
  periodLabel,
  periodYear,
  statusClass,
  type ReportType,
} from "./reportPeriod";

const POPOVER_STYLE = { width: 352, maxWidth: "calc(100vw - 24px)" };
const EMPTY_YEARS: ReadonlySet<number> = new Set();

/** 月份网格（仅月报）/ 单年浏览（仅年报，年份即期间）/ 年份平铺（全部可选年份一次展示）。 */
type PickerView = "months" | "year" | "years-flat";

function previewOf(item: ReportListItemOut): string {
  const text = (item.preview ?? "").replace(/\s+/g, " ").trim();
  if (!text) return "（暂无预览）";
  return text.length > 64 ? `${text.slice(0, 64)}…` : text;
}

interface ReportPeriodPickerProps {
  type: ReportType;
  period: string;
  earliest: string | null;
  marked: ReadonlySet<string>;
  items: ReportListItemOut[];
  loading: boolean;
  /** 按年懒加载中的年份（弹层打开/切换年度时查询该年各期间，用于 loading 状态）。 */
  loadingYears?: ReadonlySet<number>;
  generating: boolean;
  /** 正在生成中的按钮文案（状态 + 期间 + 类型；排队中/生成中由页面级 SSE 决定）。 */
  activeLabel: string | null;
  /** 弹层开关提升到页面级：报告详情变化不会导致选择器卸载/重建。 */
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** 当前正在查看详情的报告（期间格子/报告条目高亮边框）。 */
  viewing: { reportId: string; type: ReportType; period: string } | null;
  onSelect: (period: string) => void;
  onGenerate: (period: string) => void;
  onOpenReport: (reportId: string, period: string) => void;
  onViewYear: (year: number) => void;
}

/**
 * 「按年浏览」不渲染年份格子：挂载或 `year` 变化时直接触发既有的选择逻辑。
 * 用 ref 记录上一次 `year`，避免父组件重渲染时重复触发/死循环。
 */
function YearAutoSelect({ year, onSelect }: { year: number; onSelect: (year: number) => void }) {
  const lastYearRef = useRef<number | null>(null);
  useEffect(() => {
    if (lastYearRef.current === year) return;
    lastYearRef.current = year;
    onSelect(year);
  }, [year, onSelect]);
  return null;
}

/** Radix Popover 风格的期间选择器：月报按月份、年报只按年份；有报告的期间带主题色背景。 */
export function ReportPeriodPicker({
  type,
  period,
  earliest,
  marked,
  items,
  loading,
  loadingYears = EMPTY_YEARS,
  generating,
  activeLabel,
  open,
  onOpenChange,
  viewing,
  onSelect,
  onGenerate,
  onOpenReport,
  onViewYear,
}: ReportPeriodPickerProps) {
  const [view, setView] = useState<PickerView>("months");
  const [viewYear, setViewYear] = useState(() => periodYear(period));

  const current = currentPeriodOf(type);
  const currentYear = periodYear(current);
  const earliestYear = earliest ? periodYear(earliest) : currentYear;
  const years: number[] = [];
  for (let year = currentYear; year >= earliestYear; year -= 1) years.push(year);

  useEffect(() => {
    if (!open) return;
    // 年报没有月份维度，默认直接平铺全部年份；月报仍从月份网格开始。
    setView(type === "annual" ? "years-flat" : "months");
  }, [open, type]);

  // 期间变化时同步浏览年份；不重置视图，保证「按年浏览」里 ‹ › 选中后仍停留在单年浏览。
  useEffect(() => {
    setViewYear(periodYear(period));
  }, [period]);

  // 预取当前视图涉及的期间，用于「已生成」主题色背景（已缓存的期间不重复请求）。
  useEffect(() => {
    if (!open) return;
    if (view === "years-flat") {
      for (let year = currentYear; year >= earliestYear; year -= 1) onViewYear(year);
      return;
    }
    onViewYear(viewYear);
  }, [open, view, viewYear, earliestYear, currentYear, onViewYear]);

  const yearHasReport = (year: number): boolean => {
    if (type === "annual") return marked.has(String(year));
    const prefix = `${year}-`;
    return Array.from(marked).some((item) => item.startsWith(prefix));
  };

  const monthsLoading = view === "months" && loadingYears.has(viewYear);
  const yearsLoading = view !== "months" && years.some((year) => loadingYears.has(year));
  const selectedLabel = periodLabel(type, period);
  const firstVisible = items[0];
  const canGenerate = (!earliest || period >= earliest) && period <= current;

  /** 年份即期间（年报）或跳转到该年月份（月报）：平铺网格与按年浏览共用同一选择逻辑。 */
  const selectYear = useCallback(
    (year: number): void => {
      const value = String(year);
      const inRange = year >= earliestYear && year <= currentYear;
      if (type === "annual") {
        if (inRange || marked.has(value)) onSelect(value);
        return;
      }
      setViewYear(year);
      setView("months");
    },
    [type, earliestYear, currentYear, marked, onSelect],
  );

  const renderYearCell = (year: number) => {
    const value = String(year);
    const hasReport = yearHasReport(year);
    // 年份按「年份区间」判断：月报起始期间是 2021-10 时，2021 年仍可选。
    const inRange = year >= earliestYear && year <= currentYear;
    const selected = type === "monthly" ? year === viewYear : value === period;
    const isViewing = viewing?.type === type && viewing.period === value;
    const className = [
      "reports-period-year-cell",
      hasReport ? "has-report" : "",
      selected ? "is-selected" : "",
      isViewing ? "is-viewing" : "",
    ]
      .filter(Boolean)
      .join(" ");
    return (
      <button
        key={value}
        type="button"
        role="gridcell"
        className={className}
        aria-label={`${value}年`}
        aria-pressed={selected}
        disabled={!inRange && !hasReport}
        onClick={() => selectYear(year)}
      >
        {year}
      </button>
    );
  };

  return (
    <div className="reports-period-card">
      <Popover open={open} onOpenChange={onOpenChange}>
        <PopoverTrigger asChild>
          <button
            type="button"
            className="reports-period-trigger"
            aria-label={`切换报告期间，当前 ${selectedLabel}`}
          >
            <span className="reports-period-trigger-label">{selectedLabel}</span>
            <span className="reports-period-caret" aria-hidden="true">
              ▾
            </span>
          </button>
        </PopoverTrigger>
        <PopoverContent
          className="reports-period-popover"
          style={POPOVER_STYLE}
          align="end"
          sideOffset={6}
        >
          <div className="reports-period-nav">
            {view === "months" ? (
              <>
                <button
                  type="button"
                  className="reports-period-nav-btn"
                  aria-label="上一年"
                  disabled={viewYear <= earliestYear}
                  onClick={() => setViewYear(viewYear - 1)}
                >
                  ‹
                </button>
                <button
                  type="button"
                  className="reports-period-year-label"
                  onClick={() => setView("years-flat")}
                  aria-label={`选择年份，当前 ${viewYear}年`}
                >
                  {viewYear}年
                </button>
                <button
                  type="button"
                  className="reports-period-nav-btn"
                  aria-label="下一年"
                  disabled={viewYear >= currentYear}
                  onClick={() => setViewYear(viewYear + 1)}
                >
                  ›
                </button>
              </>
            ) : view === "year" ? (
              <>
                <button
                  type="button"
                  className="reports-period-nav-btn"
                  aria-label="上一年"
                  disabled={viewYear <= earliestYear}
                  onClick={() => setViewYear(viewYear - 1)}
                >
                  ‹
                </button>
                <span className="reports-period-year-label">{viewYear}年</span>
                <button
                  type="button"
                  className="reports-period-nav-btn"
                  aria-label="下一年"
                  disabled={viewYear >= currentYear}
                  onClick={() => setViewYear(viewYear + 1)}
                >
                  ›
                </button>
                <button
                  type="button"
                  className="reports-period-nav-btn reports-period-back"
                  aria-label="平铺展示全部年份"
                  onClick={() => setView("years-flat")}
                >
                  平铺
                </button>
              </>
            ) : (
              <>
                <span className="reports-period-year-label">选择年份</span>
                <button
                  type="button"
                  className="reports-period-nav-btn reports-period-back"
                  aria-label={type === "annual" ? "切换为单年浏览" : "返回月份"}
                  onClick={() => setView(type === "annual" ? "year" : "months")}
                >
                  {type === "annual" ? "单年浏览" : "返回月份"}
                </button>
              </>
            )}
          </div>

          {monthsLoading || yearsLoading ? (
            <p className="reports-period-loading" role="status" data-testid="reports-period-loading">
              <Spinner />
              {monthsLoading ? `正在加载 ${viewYear} 年各月报告…` : "正在加载各年度报告…"}
            </p>
          ) : null}

          {view === "months" ? (
            <div className="reports-period-months" role="grid" aria-label={`${viewYear}年月份`}>
              {Array.from({ length: 12 }, (_, index) => index + 1).map((month) => {
                const value = `${viewYear}-${String(month).padStart(2, "0")}`;
                const hasReport = marked.has(value);
                const inRange = (!earliest || value >= earliest) && value <= current;
                const selected = value === period;
                const isViewing = viewing?.type === type && viewing.period === value;
                const className = [
                  "reports-period-month",
                  hasReport ? "has-report" : "",
                  selected ? "is-selected" : "",
                  isViewing ? "is-viewing" : "",
                ]
                  .filter(Boolean)
                  .join(" ");
                return (
                  <button
                    key={value}
                    type="button"
                    role="gridcell"
                    className={className}
                    aria-label={`${viewYear}年${month}月`}
                    aria-pressed={selected}
                    disabled={!inRange && !hasReport}
                    onClick={() => onSelect(value)}
                  >
                    {month}月
                  </button>
                );
              })}
            </div>
          ) : view === "year" ? (
            <YearAutoSelect year={viewYear} onSelect={selectYear} />
          ) : (
            <div className="reports-period-years is-flat" role="grid" aria-label="全部可选年份">
              {years.map(renderYearCell)}
            </div>
          )}

          <div className="reports-period-section">
            <p className="reports-period-section-title">
              {TYPE_LABELS[type]} · {selectedLabel} 最新报告
            </p>
            <ReportGenerationStatus compact />
            {loading ? <p className="reports-period-empty">加载中…</p> : null}
            {!loading && items.length === 0 ? (
              <p className="reports-period-empty">还没有该期报告，可以直接生成。</p>
            ) : null}
            {!loading
              ? items.slice(0, 2).map((item) => {
                  const isViewing =
                    viewing?.type === item.type && viewing.reportId === item.report_id;
                  return (
                    <button
                      key={item.report_id}
                      type="button"
                      className={`reports-period-report${isViewing ? " is-viewing" : ""}`}
                      aria-label={`打开 ${periodLabel(type, item.period)} ${
                        STATUS_LABELS[item.status] ?? item.status
                      } 报告`}
                      onClick={() => onOpenReport(item.report_id, item.period)}
                    >
                      <span className="reports-period-report-head">
                        <span className={`reports-badge ${statusClass(item.status)}`}>
                          {STATUS_LABELS[item.status] ?? item.status}
                        </span>
                        <span>{formatDateTime(item.generated_at)}</span>
                        {item.data_as_of ? <span>截至 {item.data_as_of}</span> : null}
                      </span>
                      <span className="reports-period-report-preview">{previewOf(item)}</span>
                    </button>
                  );
                })
              : null}
            <button
              type="button"
              className="btn btn-ghost reports-period-generate"
              disabled={generating || activeLabel !== null || !canGenerate}
              aria-busy={generating || activeLabel !== null ? true : undefined}
              onClick={() => onGenerate(period)}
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
                `生成 ${selectedLabel} 报告`
              )}
            </button>
          </div>
        </PopoverContent>
      </Popover>
      <ReportGenerationStatus />
      <p className="reports-period-caption">
        {loading
          ? "加载报告…"
          : items.length > 0
            ? `已生成 ${items.length} 份${firstVisible?.data_as_of ? ` · 数据截至 ${firstVisible.data_as_of}` : ""}`
            : "该期还没有报告"}
      </p>
    </div>
  );
}
