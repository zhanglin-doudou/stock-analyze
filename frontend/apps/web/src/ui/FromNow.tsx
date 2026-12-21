import dayjs from "dayjs";
import type { ReactNode } from "react";
import { HintTooltip } from "@/components/ui/tooltip";
import { formatDateTime, formatFromNow } from "../lib/datetime";

export interface FromNowProps {
  /** 后端 ISO 时间串（created_at / updated_at / deleted_at 等）。 */
  value: string | number | Date | null | undefined;
  /** 空值占位，默认「—」。 */
  fallback?: ReactNode;
  /** 追加到触发区的类名（如字号、行内对齐）。 */
  className?: string;
}

/**
 * 相对时间展示：正文显示「3 分钟前」，hover / 键盘聚焦的 tooltip 显示
 * `YYYY-MM-DD HH:mm:ss` 绝对时间（同时作为可访问名称写入 `<time datetime>`）。
 *
 * 用于详情、卡片等非列表场景的 `created_at` / `updated_at` / `deleted_at`；
 * 列表单元格直接调用 `formatDateTime(value)`，避免每行多一个 tooltip。
 */
export function FromNow({ value, fallback = "—", className }: FromNowProps) {
  if (value === null || value === undefined || value === "") return <>{fallback}</>;
  const time = dayjs(value);
  if (!time.isValid()) return <>{String(value)}</>;

  const absolute = formatDateTime(value);
  return (
    <HintTooltip content={absolute} label={absolute} className={className}>
      <time dateTime={time.toISOString()}>{formatFromNow(value)}</time>
    </HintTooltip>
  );
}
