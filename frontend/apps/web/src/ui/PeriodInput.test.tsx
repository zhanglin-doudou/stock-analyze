import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { PeriodInput } from "./PeriodInput";

// 自定义区间的默认结束日依赖「当前日期」，冻结基准日避免跨日/跨年导致断言漂移。
const FROZEN_NOW = new Date(2026, 11, 15, 12, 0, 0);

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(FROZEN_NOW);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("PeriodInput 半年度与既有期间回归", () => {
  it("年度切换半年度保留年份，默认上半年；可改年份与上下半年", () => {
    const onChange = vi.fn();
    const { rerender } = render(<PeriodInput value="2026" onChange={onChange} />);
    fireEvent.change(screen.getByLabelText("期间类型"), { target: { value: "half" } });
    expect(onChange).toHaveBeenLastCalledWith("2026-H1");

    rerender(<PeriodInput value="2025-H2" onChange={onChange} />);
    fireEvent.change(screen.getByLabelText("年份"), { target: { value: "2024" } });
    expect(onChange).toHaveBeenLastCalledWith("2024-H2");
    fireEvent.change(screen.getByLabelText("上下半年"), { target: { value: "H1" } });
    expect(onChange).toHaveBeenLastCalledWith("2025-H1");
  });

  it("月度仍可选；切自定义按闭区间输出", () => {
    const onChange = vi.fn();
    render(<PeriodInput value="2026-06" onChange={onChange} defaultEnd="2026-06-30" />);
    expect(screen.getByLabelText("期间类型")).toHaveProperty("value", "month");
    fireEvent.change(screen.getByLabelText("期间类型"), { target: { value: "custom" } });
    expect(onChange).toHaveBeenLastCalledWith("2026-01-01..2026-06-30");
  });

  it("画像页限制期间类型时隐藏月度入口", () => {
    render(
      <PeriodInput value="2026-H1" onChange={vi.fn()} kinds={["half", "year", "custom"]} />,
    );
    const options = Array.from(
      (screen.getByLabelText("期间类型") as HTMLSelectElement).options,
    ).map((option) => option.value);
    expect(options).toEqual(["half", "year", "custom"]);
  });
});
