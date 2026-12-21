import dayjs from "dayjs";
import "dayjs/locale/zh-cn";
import relativeTime from "dayjs/plugin/relativeTime";

dayjs.locale("zh-cn");
dayjs.extend(relativeTime);

/** 对话/历史统一时间格式：同一天只显示时分，跨年显示完整日期。 */
export function formatChatTime(value: string | number | Date): string {
  const time = dayjs(value);
  if (!time.isValid()) return String(value);
  if (time.isSame(dayjs(), "day")) return time.format("HH:mm");
  if (time.isSame(dayjs(), "year")) return time.format("MM-DD HH:mm");
  return time.format("YYYY-MM-DD HH:mm");
}

/** 全站绝对时间格式：YYYY-MM-DD HH:mm:ss（列表列与 tooltip 共用）。 */
export function formatDateTime(value: string | number | Date): string {
  const time = dayjs(value);
  return time.isValid() ? time.format("YYYY-MM-DD HH:mm:ss") : String(value);
}

/** 中文相对时间（几秒前 / 3 分钟前 / 2 天前）；非法值原样返回。 */
export function formatFromNow(value: string | number | Date): string {
  const time = dayjs(value);
  return time.isValid() ? time.fromNow() : String(value);
}
