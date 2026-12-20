import dayjs from "dayjs";
import type { Dayjs } from "dayjs";import relativeTime from "dayjs/plugin/relativeTime";
import "dayjs/locale/zh-cn";

dayjs.extend(relativeTime);
dayjs.locale("zh-cn");

/** 解析后端时间戳；空值/无效值返回 null（不抛错、不回退到当前时间）。 */
export function parseTime(value: string | Date | null | undefined): Dayjs | null {
  if (value === null || value === undefined || value === "") return null;
  const time = dayjs(value);
  return time.isValid() ? time : null;
}

/** 相对时间（如「3 分钟前」）；`now` 可注入，便于测试每分钟刷新。 */
export function formatFromNow(value: string | number | Date, now: number = Date.now()): string {
  const time = dayjs(value);
  if (!time.isValid()) return "—";
  return time.from(dayjs(now));
}

/** 统一完整时间：YYYY-MM-DD HH:mm:ss（浏览器本地时区）。列表与 tooltip 共用。 */
export function formatDateTime(value: string | number | Date): string {
  const time = dayjs(value);
  return time.isValid() ? time.format("YYYY-MM-DD HH:mm:ss") : String(value);
}
