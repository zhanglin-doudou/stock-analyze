/**
 * Phase 3a · 本地日期辅助。
 *
 * 约束：页面默认月份必须用**本地时区**（用户所在时区），不能用
 * `toISOString().slice(0,7)`（UTC）——否则月初 0:00–8:00（东八区）会落到上一个月。
 *
 * 期间 token（与后端同一约定，零口径：只拼字符串，不做数值换算）：
 * - `YYYY-MM` 月；`YYYY` 年；`YYYY-H1/H2` 半年度；`YYYY-MM-DD..YYYY-MM-DD` 自定义闭区间。
 */
export function currentMonth(now: Date = new Date()): string {
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  return `${year}-${month}`;
}

/** 最近一个完整自然月（P0-4：指标页默认月份，避免展示进行中的当月）。 */
export function latestCompletedMonth(now: Date = new Date()): string {
  return currentMonth(new Date(now.getFullYear(), now.getMonth() - 1, 1));
}

/** 本地今天（`YYYY-MM-DD`）；看板年度区间终点用。 */
export function currentDate(now: Date = new Date()): string {
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${now.getFullYear()}-${month}-${day}`;
}

/** 今年（`YYYY`）：指标页/看板默认年度口径（低频操作者月度样本不足）。 */
export function currentYearToken(now: Date = new Date()): string {
  return `${now.getFullYear()}`;
}

export type PeriodKind = "half" | "year" | "month" | "custom";

/** 字符串级判定期间种类，不做任何取值换算。 */
export function periodKind(value: string): PeriodKind {
  if (value.includes("..")) return "custom";
  if (value.length === 4) return "year";
  if (/^\d{4}-H[12]$/.test(value)) return "half";
  return "month";
}

/** 半年度 token 的半年标识；非半年度返回 null。 */
export function periodHalf(value: string): "H1" | "H2" | null {
  if (value.endsWith("-H1")) return "H1";
  if (value.endsWith("-H2")) return "H2";
  return null;
}

/** 自定义闭区间 token（ISO 日期串比较即可判大小）。 */
export function toRangeToken(from: string, to: string): string {
  return `${from}..${to}`;
}

/** 取 token 的年份部分（月/年/自定义都能取）。 */
export function periodYear(value: string): string {
  return value.slice(0, 4);
}

/**
 * 期间 token → 闭区间日期串（`from`/`to`），用于只接受日期范围的旧筛选接口。
 *
 * 仅做日历换算（年初/年末、当月首末日），不解析或格式化任何业务数值；
 * 空 token 表示「不按日期过滤」。
 */
export function periodToDateRange(value: string): { from: string; to: string } {
  if (value === "") return { from: "", to: "" };
  if (value.includes("..")) {
    const [from = "", to = ""] = value.split("..");
    return { from, to };
  }
  if (value.length === 4) return { from: `${value}-01-01`, to: `${value}-12-31` };
  const half = periodHalf(value);
  if (half === "H1") return { from: `${periodYear(value)}-01-01`, to: `${periodYear(value)}-06-30` };
  if (half === "H2") return { from: `${periodYear(value)}-07-01`, to: `${periodYear(value)}-12-31` };
  const monthEnd = new Date(`${value}-01T00:00:00`);
  monthEnd.setMonth(monthEnd.getMonth() + 1, 0);
  const day = String(monthEnd.getDate()).padStart(2, "0");
  return { from: `${value}-01`, to: `${value}-${day}` };
}

/** 闭区间日期串 → 规范 period token（整年/半年/整月优先，否则 `from..to`）。 */
export function tokenFromDateRange(from: string, to: string): string {
  if (from === "" || to === "") return "";
  const year = from.slice(0, 4);
  if (from.slice(0, 4) === to.slice(0, 4)) {
    if (from === `${year}-01-01` && to === `${year}-12-31`) return year;
    if (from === `${year}-01-01` && to === `${year}-06-30`) return `${year}-H1`;
    if (from === `${year}-07-01` && to === `${year}-12-31`) return `${year}-H2`;
  }
  const month = from.slice(0, 7);
  if (from === `${month}-01` && to.slice(0, 7) === month) {
    const monthEnd = new Date(`${month}-01T00:00:00`);
    monthEnd.setMonth(monthEnd.getMonth() + 1, 0);
    const day = String(monthEnd.getDate()).padStart(2, "0");
    if (to === `${month}-${day}`) return month;
  }
  return toRangeToken(from, to);
}

function isIsoDate(value: string): boolean {
  return /^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$/.test(value);
}

/**
 * 期间 token 是否合法（`YYYY` / `YYYY-MM` / `YYYY-MM-DD..YYYY-MM-DD`，闭区间需 from ≤ to）。
 *
 * 用于 URL 等外部来源的 token：不合法时调用方按「无筛选」处理，
 * 避免把 `abc` 之类拼成日期后发给后端（`periodToDateRange` 只假定 token 合法）。
 */
export function isValidPeriod(value: string): boolean {
  if (value === "") return false;
  if (value.includes("..")) {
    const parts = value.split("..");
    if (parts.length !== 2) return false;
    const [from = "", to = ""] = parts;
    return isIsoDate(from) && isIsoDate(to) && from <= to;
  }
  if (/^\d{4}$/.test(value)) return true;
  if (/^\d{4}-H[12]$/.test(value)) return true;
  return /^\d{4}-(0[1-9]|1[0-2])$/.test(value);
}
