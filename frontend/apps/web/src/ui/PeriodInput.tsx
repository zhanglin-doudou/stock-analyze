import { useEffect, useMemo, useState, type ReactElement } from "react";
import {
  currentDate,
  currentYearToken,
  periodHalf,
  periodKind,
  periodYear,
  toRangeToken,
  type PeriodKind,
} from "../lib/date";
import { MonthInput } from "./MonthInput";
import "./month-input.css";

export interface PeriodInputProps {
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  /** 自定义区间默认结束日（如数据截至日）；缺省用今天（U-14）。 */
  defaultEnd?: string;
  /** 允许的期间类型；缺省全部（半年度/年度/月度/自定义）。画像页不提供月度入口。 */
  kinds?: readonly PeriodKind[];
  "aria-label"?: string;
}

const ALL_KINDS: readonly PeriodKind[] = ["half", "year", "month", "custom"];

/**
 * 期间选择：半年度 / 年度 / 月度 / 自定义闭区间，输出与后端同一 period token
 * （`YYYY-H1/H2` / `YYYY` / `YYYY-MM` / `YYYY-MM-DD..YYYY-MM-DD`）。
 *
 * 低频操作者月度样本常不足，页面默认年度；仍可切回半年/月度或自选区间。
 */
export function PeriodInput({
  value,
  onChange,
  disabled,
  defaultEnd,
  kinds = ALL_KINDS,
  "aria-label": ariaLabel = "期间",
}: PeriodInputProps): ReactElement {
  const kind = periodKind(value);
  const [range, setRange] = useState<{ from: string; to: string }>(() => {
    if (kind !== "custom") return { from: "", to: "" };
    const [from = "", to = ""] = value.split("..");
    return { from, to };
  });

  useEffect(() => {
    if (kind !== "custom") return;
    const [from = "", to = ""] = value.split("..");
    setRange((current) => (current.from === from && current.to === to ? current : { from, to }));
  }, [kind, value]);

  const years = useMemo(() => {
    const year = new Date().getFullYear();
    return Array.from({ length: 12 }, (_, index) => `${year - 8 + index}`);
  }, []);

  function switchKind(next: PeriodKind): void {
    const year = periodYear(value) || currentYearToken();
    if (next === "year") {
      onChange(year);
      return;
    }
    if (next === "half") {
      onChange(`${year}-${periodHalf(value) ?? "H1"}`);
      return;
    }
    if (next === "month") {
      onChange(`${year}-01`);
      return;
    }
    const from = `${year}-01-01`;
    const to = defaultEnd ?? currentDate();
    setRange({ from, to });
    if (from <= to) onChange(toRangeToken(from, to));
  }

  function updateRange(next: { from: string; to: string }): void {
    setRange(next);
    if (next.from && next.to && next.from <= next.to) {
      onChange(toRangeToken(next.from, next.to));
    }
  }

  const rangeInvalid =
    kind === "custom" && range.from !== "" && range.to !== "" && range.from > range.to;

  return (
    <span className="period-input" aria-label={ariaLabel}>
      <select
        aria-label="期间类型"
        className="month-select"
        value={kind}
        disabled={disabled}
        onChange={(event) => switchKind(event.target.value as PeriodKind)}
      >
        {kinds.includes("half") ? <option value="half">半年度</option> : null}
        {kinds.includes("year") ? <option value="year">年度</option> : null}
        {kinds.includes("month") ? <option value="month">月度</option> : null}
        {kinds.includes("custom") ? <option value="custom">自定义</option> : null}
      </select>
      {kind === "month" ? (
        <MonthInput value={value} disabled={disabled} onChange={onChange} aria-label="月份" />
      ) : null}
      {kind === "half" ? (
        <>
          <select
            aria-label="年份"
            className="month-select"
            value={periodYear(value)}
            disabled={disabled}
            onChange={(event) => onChange(`${event.target.value}-${periodHalf(value) ?? "H1"}`)}
          >
            {years.map((year) => (
              <option key={year} value={year}>
                {year} 年
              </option>
            ))}
          </select>
          <select
            aria-label="上下半年"
            className="month-select"
            value={periodHalf(value) ?? "H1"}
            disabled={disabled}
            onChange={(event) => onChange(`${periodYear(value)}-${event.target.value}`)}
          >
            <option value="H1">上半年</option>
            <option value="H2">下半年</option>
          </select>
        </>
      ) : null}
      {kind === "year" ? (
        <select
          aria-label="年份"
          className="month-select"
          value={periodYear(value)}
          disabled={disabled}
          onChange={(event) => onChange(event.target.value)}
        >
          {years.map((year) => (
            <option key={year} value={year}>
              {year} 年
            </option>
          ))}
        </select>
      ) : null}
      {kind === "custom" ? (
        <span className="period-range">
          <input
            type="date"
            className="month-input"
            aria-label="开始日期"
            value={range.from}
            disabled={disabled}
            onChange={(event) => updateRange({ ...range, from: event.target.value })}
          />
          <span className="muted">至</span>
          <input
            type="date"
            className="month-input"
            aria-label="结束日期"
            value={range.to}
            disabled={disabled}
            onChange={(event) => updateRange({ ...range, to: event.target.value })}
          />
          {rangeInvalid ? (
            <span className="period-range-error" role="alert">
              开始日期晚于结束日期
            </span>
          ) : null}
        </span>
      ) : null}
    </span>
  );
}
