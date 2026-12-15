import type { ReportListItemOut } from "@sa/api-client";

export type ReportType = "monthly" | "annual";

/** 报告页 URL 参数：`?type=monthly|annual&reportId=<report_id>`（与页面 tab / 选中报告同步）。 */
export const REPORT_TYPE_PARAM = "type";
export const REPORT_ID_PARAM = "reportId";

/** URL 里的类型参数只接受白名单，非法值按缺省处理（回退月报）。 */
export function parseReportType(value: string | null | undefined): ReportType | null {
  if (value === "monthly" || value === "annual") return value;
  return null;
}

export const TYPE_LABELS: Record<ReportType, string> = {
  monthly: "月报",
  annual: "年报",
};

export const STATUS_LABELS: Record<string, string> = {
  pending: "排队中",
  running: "生成中",
  succeeded: "已完成",
  failed: "失败",
};

export function statusClass(status: string): string {
  if (status === "succeeded") return "is-ok";
  if (status === "failed") return "is-failed";
  return "is-running";
}

export function isActive(status: string): boolean {
  return status === "pending" || status === "running";
}

export function currentPeriodOf(type: ReportType, now = new Date()): string {
  if (type === "monthly") {
    return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
  }
  return String(now.getFullYear());
}

export function previousPeriodOf(type: ReportType, now = new Date()): string {
  if (type === "monthly") {
    const date = new Date(now.getFullYear(), now.getMonth() - 1, 1);
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}`;
  }
  return String(now.getFullYear() - 1);
}

/** 期间展示文案：月报 `2026年12月`、年报 `2026年`。 */
export function periodLabel(type: ReportType, period: string): string {
  if (type === "annual") return `${period.slice(0, 4)}年`;
  const month = period.slice(5);
  return `${period.slice(0, 4)}年${month.startsWith("0") ? month.slice(1) : month}月`;
}

/** 从期间标签取年份（保持数字，仅用于日历翻页）。 */
export function periodYear(period: string): number {
  return new Date(`${period.slice(0, 4)}-01-01T12:00:00`).getFullYear();
}

/**
 * 从报告列表（不带 period 查询，后端返回最近若干个 period 的最新若干份）里挑出
 * 正在生成中的报告（`pending`/`running`）；多条取生成时间最新的一条。
 * 没有正在生成的报告返回 null。
 */
export function pickActiveReport(items: readonly ReportListItemOut[]): ReportListItemOut | null {
  const active = items.filter((item) => isActive(item.status));
  if (active.length === 0) return null;
  return active.reduce((picked, item) =>
    item.generated_at > picked.generated_at ? item : picked,
  );
}

/** 首条账单日期 → 可选起始期间；无账单返回 null（不限制下限）。 */
export function earliestPeriodOf(tradeDate: string | null, type: ReportType): string | null {
  if (!tradeDate) return null;
  return type === "monthly" ? tradeDate.slice(0, 7) : tradeDate.slice(0, 4);
}
