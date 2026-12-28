import type { PersonaSummary } from "@sa/api-client";

/** 历史年度卡片分槽与排序（设计预览 v2 / PRD AC-14，纯展示口径）。 */

export type PersonaSlotKind = "h1" | "h2" | "year" | "custom";

export interface PersonaSlot {
  key: string;
  kind: PersonaSlotKind;
  /** 槽位标题：如 `2026 上半年` / `2026 年度` / `自定义期间1`。 */
  label: string;
  item: PersonaSummary;
}

export interface PersonaYearGroup {
  year: string;
  /** 固定顺序：上半年、下半年、年度、自定义期间1..N（缺项不占位）。 */
  slots: PersonaSlot[];
}

/** 由实际起止日期判定槽位（不信任 DB 旧 `period_kind`）。 */
export function slotKindOf(item: Pick<PersonaSummary, "period_start" | "period_end">): PersonaSlotKind {
  const { period_start: start, period_end: end } = item;
  const year = start.slice(0, 4);
  if (start.slice(0, 4) === end.slice(0, 4)) {
    if (start === `${year}-01-01` && end === `${year}-12-31`) return "year";
    if (start === `${year}-01-01` && end === `${year}-06-30`) return "h1";
    if (start === `${year}-07-01` && end === `${year}-12-31`) return "h2";
  }
  return "custom";
}

/** 把去重后的历史快照按 `period_end` 年份归组：年份倒序 + 同年前 4 槽固定顺序。 */
export function groupPersonaHistory(items: readonly PersonaSummary[]): PersonaYearGroup[] {
  // 防御性去重：同 (period_start, period_end) 仅保留 computed_at 最新（并列取 persona_id 最大）。
  const latest = new Map<string, PersonaSummary>();
  for (const item of items) {
    const key = `${item.period_start}|${item.period_end}`;
    const existing = latest.get(key);
    if (
      !existing ||
      item.computed_at > existing.computed_at ||
      (item.computed_at === existing.computed_at && item.persona_id > existing.persona_id)
    ) {
      latest.set(key, item);
    }
  }

  const byYear = new Map<string, PersonaSummary[]>();
  for (const item of latest.values()) {
    const year = item.period_end.slice(0, 4);
    if (!/^\d{4}$/.test(year)) continue;
    const bucket = byYear.get(year) ?? [];
    bucket.push(item);
    byYear.set(year, bucket);
  }

  const years = Array.from(byYear.keys()).sort((a, b) => b.localeCompare(a));
  return years.map((year) => {
    const buckets = byYear.get(year) ?? [];
    const pick = (kind: PersonaSlotKind) =>
      buckets.find((item) => slotKindOf(item) === kind) ?? null;
    const h1 = pick("h1");
    const h2 = pick("h2");
    const wholeYear = pick("year");
    const customs = buckets
      .filter((item) => slotKindOf(item) === "custom")
      .sort((a, b) =>
        b.period_end === a.period_end
          ? b.period_start.localeCompare(a.period_start)
          : b.period_end.localeCompare(a.period_end),
      );
    const slots: PersonaSlot[] = [];
    if (h1) slots.push({ key: `${year}-H1`, kind: "h1", label: `${year} 上半年`, item: h1 });
    if (h2) slots.push({ key: `${year}-H2`, kind: "h2", label: `${year} 下半年`, item: h2 });
    if (wholeYear) {
      slots.push({ key: `${year}-Y`, kind: "year", label: `${year} 年度`, item: wholeYear });
    }
    customs.forEach((item, index) => {
      slots.push({
        key: `${year}-C${index + 1}`,
        kind: "custom",
        label: `自定义期间${index + 1}`,
        item,
      });
    });
    return { year, slots };
  });
}

/** 卡片首屏只展示前 4 槽（缺项不占位、后项补位）。 */
export function visibleSlots(group: PersonaYearGroup): PersonaSlot[] {
  return group.slots.slice(0, 4);
}

/** 单条快照的槽位标题（用于上期对比等展示）。 */
export function slotTitleOf(item: Pick<PersonaSummary, "period_start" | "period_end">): string {
  const kind = slotKindOf(item);
  const year = item.period_end.slice(0, 4);
  if (kind === "h1") return `${year} 上半年`;
  if (kind === "h2") return `${year} 下半年`;
  if (kind === "year") return `${year} 年度`;
  return `${item.period_start} ~ ${item.period_end}`;
}

/** 对比口径的期间大类：上半年/下半年同属「半年」，其余按槽位。 */
function periodCategoryOf(item: Pick<PersonaSummary, "period_start" | "period_end">): string {
  const kind = slotKindOf(item);
  return kind === "h1" || kind === "h2" ? "half" : kind;
}

/** 找上一期对比快照：同期间类型（半年/年度/自定义）且 period_end 早于当前。 */
export function findPreviousSnapshot(
  current: PersonaSummary,
  items: readonly PersonaSummary[],
): PersonaSummary | null {
  const category = periodCategoryOf(current);
  let best: PersonaSummary | null = null;
  for (const item of items) {
    if (item.persona_id === current.persona_id) continue;
    if (periodCategoryOf(item) !== category) continue;
    if (item.period_end >= current.period_end) continue;
    if (!best || item.period_end > best.period_end) best = item;
  }
  return best;
}
