import { describe, expect, it } from "vitest";
import type { PersonaSummary } from "@sa/api-client";
import {
  findPreviousSnapshot,
  groupPersonaHistory,
  slotKindOf,
  slotTitleOf,
  visibleSlots,
} from "./history";

function snap(
  id: string,
  start: string,
  end: string,
  computedAt = "2026-12-20T10:00:00+08:00",
): PersonaSummary {
  return {
    persona_id: id,
    period_start: start,
    period_end: end,
    status: "insufficient",
    engine_version: "persona_engine@1.2.0",
    features_version: "features@1.1",
    sample: {
      period_kind: "custom",
      days: 0,
      entries: 0,
      exits: 0,
      rounds: 0,
      flags: 0,
      rule_measurable: 0,
      rule_data_coverage: 0,
    },
    dimensions: [],
    tags: [],
    comparison: {},
    missing: [],
    computed_at: computedAt,
  } as unknown as PersonaSummary;
}

describe("画像历史槽位", () => {
  it("按实际日期判定槽位（旧月/季归 custom）", () => {
    expect(slotKindOf(snap("a", "2026-01-01", "2026-06-30"))).toBe("h1");
    expect(slotKindOf(snap("b", "2026-07-01", "2026-12-31"))).toBe("h2");
    expect(slotKindOf(snap("c", "2026-01-01", "2026-12-31"))).toBe("year");
    expect(slotKindOf(snap("d", "2026-01-01", "2026-03-31"))).toBe("custom");
    expect(slotKindOf(snap("e", "2026-02-01", "2026-02-28"))).toBe("custom");
  });

  it("金标 §8.3：固定顺序取前 4 槽，缺项不占位、允许后项补位", () => {
    const items = [
      snap("y", "2026-01-01", "2026-12-31", "2026-12-20T10:05:00+08:00"),
      snap("h1", "2026-01-01", "2026-06-30", "2026-12-20T10:04:00+08:00"),
      snap("c1", "2026-05-01", "2026-05-31", "2026-12-20T10:01:00+08:00"),
      snap("c2", "2026-08-01", "2026-08-31", "2026-12-20T10:02:00+08:00"),
      snap("c3", "2026-10-01", "2026-10-31", "2026-12-20T10:03:00+08:00"),
    ];
    const [group] = groupPersonaHistory(items);
    expect(group.year).toBe("2026");
    expect(group.slots.map((slot) => slot.label)).toEqual([
      "2026 上半年",
      "2026 年度",
      "自定义期间1",
      "自定义期间2",
      "自定义期间3",
    ]);
    expect(group.slots.map((slot) => slot.item.persona_id)).toEqual([
      "h1",
      "y",
      "c3",
      "c2",
      "c1",
    ]);
    expect(visibleSlots(group).map((slot) => slot.label)).toEqual([
      "2026 上半年",
      "2026 年度",
      "自定义期间1",
      "自定义期间2",
    ]);
  });

  it("同 (period_start, period_end) 仅保留 computed_at 最新", () => {
    const older = snap("old", "2025-02-01", "2025-02-28", "2026-01-01T00:00:00+08:00");
    const newer = snap("new", "2025-02-01", "2025-02-28", "2026-02-01T00:00:00+08:00");
    const [group] = groupPersonaHistory([older, newer]);
    expect(group.slots).toHaveLength(1);
    expect(group.slots[0].item.persona_id).toBe("new");
  });

  it("年份倒序 + 槽位标题", () => {
    const groups = groupPersonaHistory([
      snap("y2024", "2024-01-01", "2024-12-31"),
      snap("h2", "2026-07-01", "2026-12-31"),
      snap("custom", "2026-02-01", "2026-02-28"),
    ]);
    expect(groups.map((group) => group.year)).toEqual(["2026", "2024"]);
    expect(groups[0].slots.map((slot) => slot.label)).toEqual(["2026 下半年", "自定义期间1"]);
    expect(slotTitleOf(snap("x", "2026-01-01", "2026-06-30"))).toBe("2026 上半年");
    expect(slotTitleOf(snap("x", "2026-07-01", "2026-12-31"))).toBe("2026 下半年");
    expect(slotTitleOf(snap("x", "2026-01-01", "2026-12-31"))).toBe("2026 年度");
    expect(slotTitleOf(snap("x", "2026-02-01", "2026-02-28"))).toBe(
      "2026-02-01 ~ 2026-02-28",
    );
  });

  it("上期对比只找同类型且更早的期间", () => {
    const current = snap("cur", "2026-07-01", "2026-12-31");
    const previousH1 = snap("prev", "2026-01-01", "2026-06-30");
    const olderH2 = snap("older", "2025-07-01", "2025-12-31");
    const year = snap("year", "2025-01-01", "2025-12-31");
    expect(findPreviousSnapshot(current, [current, previousH1, olderH2, year])?.persona_id).toBe(
      "prev",
    );
    expect(findPreviousSnapshot(snap("c", "2026-02-01", "2026-02-28"), [year])).toBeNull();
  });
});
