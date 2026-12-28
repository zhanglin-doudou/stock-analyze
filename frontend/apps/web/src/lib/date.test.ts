import { describe, expect, it } from "vitest";
import {
  currentDate,
  currentMonth,
  currentYearToken,
  latestCompletedMonth,
  periodHalf,
  periodKind,
  periodToDateRange,
  periodYear,
  toRangeToken,
  tokenFromDateRange,
} from "./date";

describe("currentMonth", () => {
  it("按本地日历取月份（不受 UTC 影响）", () => {
    // 本地时间 2026-11-01 00:30；若用 toISOString() 在东八区会得到 10 月。
    expect(currentMonth(new Date(2026, 10, 1, 0, 30))).toBe("2026-11");
    expect(currentMonth(new Date(2026, 0, 1, 0, 0))).toBe("2026-01");
    expect(currentMonth(new Date(2026, 8, 30, 23, 59))).toBe("2026-09");
  });

  it("补零到两位数", () => {
    expect(currentMonth(new Date(2026, 2, 5))).toBe("2026-03");
  });
});

describe("latestCompletedMonth", () => {
  it("返回上一个自然月（跨年/跨月）", () => {
    expect(latestCompletedMonth(new Date(2026, 10, 1, 0, 30))).toBe("2026-10");
    expect(latestCompletedMonth(new Date(2026, 0, 15))).toBe("2025-12");
    expect(latestCompletedMonth(new Date(2026, 8, 30, 23, 59))).toBe("2026-08");
  });
});

describe("currentYearToken", () => {
  it("取本地年份（东八区年初 0:30 也不落到上一年）", () => {
    expect(currentYearToken(new Date(2026, 0, 1, 0, 30))).toBe("2026");
    expect(currentYearToken(new Date(2026, 11, 31, 23, 59))).toBe("2026");
  });
});

describe("currentDate", () => {
  it("按本地日历补零到日", () => {
    expect(currentDate(new Date(2026, 0, 5))).toBe("2026-01-05");
    expect(currentDate(new Date(2026, 10, 30))).toBe("2026-11-30");
  });
});

describe("periodKind / periodYear / toRangeToken", () => {
  it("按字符串形态判定期间种类（含半年度）", () => {
    expect(periodKind("2026")).toBe("year");
    expect(periodKind("2026-H1")).toBe("half");
    expect(periodKind("2026-H2")).toBe("half");
    expect(periodKind("2026-06")).toBe("month");
    expect(periodKind("2026-01-01..2026-06-30")).toBe("custom");
    expect(periodHalf("2026-H1")).toBe("H1");
    expect(periodHalf("2026-H2")).toBe("H2");
    expect(periodHalf("2026")).toBeNull();
    expect(periodHalf("2026-06")).toBeNull();
  });

  it("年度/半年度/月度/自定义都能取年份", () => {
    expect(periodYear("2026")).toBe("2026");
    expect(periodYear("2026-H1")).toBe("2026");
    expect(periodYear("2026-06")).toBe("2026");
    expect(periodYear("2026-01-01..2026-06-30")).toBe("2026");
  });

  it("闭区间 token 由起止日期拼接", () => {
    expect(toRangeToken("2026-01-01", "2026-06-30")).toBe("2026-01-01..2026-06-30");
  });
});

describe("periodToDateRange", () => {
  it("空 token 不按日期过滤", () => {
    expect(periodToDateRange("")).toEqual({ from: "", to: "" });
  });

  it("年度 → 年初到年末；半年度闭区间精确；月度 → 当月首末日（含闰年二月）", () => {
    expect(periodToDateRange("2026")).toEqual({ from: "2026-01-01", to: "2026-12-31" });
    expect(periodToDateRange("2026-H1")).toEqual({ from: "2026-01-01", to: "2026-06-30" });
    expect(periodToDateRange("2026-H2")).toEqual({ from: "2026-07-01", to: "2026-12-31" });
    expect(periodToDateRange("2026-06")).toEqual({ from: "2026-06-01", to: "2026-06-30" });
    expect(periodToDateRange("2024-02")).toEqual({ from: "2024-02-01", to: "2024-02-29" });
  });

  it("自定义区间按原串拆分", () => {
    expect(periodToDateRange("2026-01-01..2026-06-30")).toEqual({
      from: "2026-01-01",
      to: "2026-06-30",
    });
  });

  it("闭区间日期反推规范 token", () => {
    expect(tokenFromDateRange("2026-01-01", "2026-12-31")).toBe("2026");
    expect(tokenFromDateRange("2026-01-01", "2026-06-30")).toBe("2026-H1");
    expect(tokenFromDateRange("2026-07-01", "2026-12-31")).toBe("2026-H2");
    expect(tokenFromDateRange("2026-04-01", "2026-04-30")).toBe("2026-04");
    expect(tokenFromDateRange("2024-02-01", "2024-02-29")).toBe("2024-02");
    expect(tokenFromDateRange("2026-03-01", "2026-06-30")).toBe("2026-03-01..2026-06-30");
    expect(tokenFromDateRange("2025-12-15", "2026-01-15")).toBe("2025-12-15..2026-01-15");
  });
});
