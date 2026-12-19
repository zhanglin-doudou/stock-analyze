import { useEffect, useState, type ReactElement, type SyntheticEvent } from "react";
import { HintTooltip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { formatChatDateTime, formatFromNow, parseTime } from "../lib/datetime";

export interface FromNowProps {
  /** 后端 `created_at` / `updated_at` 时间戳；空值或无效值显示「—」。 */
  value: string | Date | null | undefined;
  /** 额外类名，用于调用方控制排版（如聊天消息时间）。 */
  className?: string;
}

const REFRESH_MS = 60_000;

/**
 * 通用相对时间展示：显示「3 分钟前」「2 天前」。
 *
 * - hover/focus 用 Radix Tooltip 给出完整时间 `YYYY-MM-DD HH:mm:ss`；
 * - 触发区由 `HintTooltip` 提供可聚焦 `<span>`，键盘 Tab 与移动端点按都能打开；
 * - 每 60 秒刷新一次；空值/无效值显示「—」且不挂 tooltip；
 * - `<time dateTime>` 保留机器可读时间，排序/筛选仍由调用方使用原始字段。
 */
export function FromNow({ value, className }: FromNowProps): ReactElement {
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), REFRESH_MS);
    return () => window.clearInterval(timer);
  }, []);

  const time = parseTime(value);
  if (!time) {
    return <span className={cn("tw-text-faint", className)}>—</span>;
  }

  // 表格行常带整行点击：触发区的 pointer/click 不冒泡，移动端 tap 只开 tooltip 不触发行动作。
  const stopActivation = (event: SyntheticEvent): void => event.stopPropagation();

  return (
    <HintTooltip
      content={formatChatDateTime(time.toDate())}
      className="tw-align-middle"
      onPointerDown={stopActivation}
      onClick={stopActivation}
    >
      <time
        className={cn("tw-whitespace-nowrap tw-tabular-nums", className)}
        dateTime={time.toISOString()}
      >
        {formatFromNow(time.toDate(), now)}
      </time>
    </HintTooltip>
  );
}
