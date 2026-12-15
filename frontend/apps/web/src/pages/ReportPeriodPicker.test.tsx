import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ReportPeriodPicker } from "./ReportPeriodPicker";
import { currentPeriodOf, periodYear, type ReportType } from "./reportPeriod";

afterEach(() => cleanup());

const CURRENT_YEAR = periodYear(currentPeriodOf("annual"));

function Harness({
  type,
  earliest,
  onSelect,
}: {
  type: ReportType;
  earliest: string | null;
  onSelect: (period: string) => void;
}) {
  const [period, setPeriod] = useState(() => currentPeriodOf(type));
  const [open, setOpen] = useState(false);
  return (
    <ReportPeriodPicker
      type={type}
      period={period}
      earliest={earliest}
      marked={new Set()}
      items={[]}
      loading={false}
      generating={false}
      activeLabel={null}
      open={open}
      onOpenChange={setOpen}
      viewing={null}
      onSelect={(next) => {
        onSelect(next);
        setPeriod(next);
      }}
      onGenerate={() => undefined}
      onOpenReport={() => undefined}
      onViewYear={() => undefined}
    />
  );
}

describe("ReportPeriodPicker", () => {
  it("年报默认进入年份平铺模式，不渲染月份", async () => {
    render(<Harness type="annual" earliest={`${CURRENT_YEAR - 3}-01`} onSelect={vi.fn()} />);

    fireEvent.click(screen.getByRole("button", { name: /切换报告期间/ }));
    const flat = await screen.findByRole("grid", { name: "全部可选年份" });
    expect(within(flat).getAllByRole("gridcell").map((cell) => cell.textContent)).toEqual([
      String(CURRENT_YEAR),
      String(CURRENT_YEAR - 1),
      String(CURRENT_YEAR - 2),
      String(CURRENT_YEAR - 3),
    ]);
    expect(screen.queryByRole("grid", { name: /月份/ })).toBeNull();
    expect(screen.queryByRole("grid", { name: "年份" })).toBeNull();
  });

  it("按年浏览不渲染年份格子：挂载与 ‹ › 改年时触发选择，且不重复触发", async () => {
    const onSelect = vi.fn();
    render(<Harness type="annual" earliest={`${CURRENT_YEAR - 3}-01`} onSelect={onSelect} />);

    fireEvent.click(screen.getByRole("button", { name: /切换报告期间/ }));
    await screen.findByRole("grid", { name: "全部可选年份" });
    fireEvent.click(screen.getByRole("button", { name: "切换为单年浏览" }));

    // 进入按年浏览即自动选中当前年份。
    await waitFor(() => expect(onSelect).toHaveBeenCalledWith(String(CURRENT_YEAR)));
    expect(onSelect).toHaveBeenCalledTimes(1);
    // 不渲染任何年份格子。
    expect(screen.queryByRole("gridcell")).toBeNull();

    // 重渲染不重复触发（ref 记录上一次 year）。
    await waitFor(() => expect(screen.queryByRole("gridcell")).toBeNull());
    expect(onSelect).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "上一年" }));
    await waitFor(() => expect(onSelect).toHaveBeenLastCalledWith(String(CURRENT_YEAR - 1)));
    expect(onSelect).toHaveBeenCalledTimes(2);

    // 仍停留在按年浏览，可继续用 ‹ › 切换。
    expect(screen.queryByRole("gridcell")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "上一年" }));
    await waitFor(() => expect(onSelect).toHaveBeenLastCalledWith(String(CURRENT_YEAR - 2)));
    expect(onSelect).toHaveBeenCalledTimes(3);
  });

  it("平铺模式仍可直接点年份选中", async () => {
    const onSelect = vi.fn();
    render(<Harness type="annual" earliest={`${CURRENT_YEAR - 3}-01`} onSelect={onSelect} />);

    fireEvent.click(screen.getByRole("button", { name: /切换报告期间/ }));
    const flat = await screen.findByRole("grid", { name: "全部可选年份" });
    fireEvent.click(within(flat).getByRole("gridcell", { name: `${CURRENT_YEAR - 2}年` }));
    await waitFor(() => expect(onSelect).toHaveBeenCalledWith(String(CURRENT_YEAR - 2)));
    expect(onSelect).toHaveBeenCalledTimes(1);
  });
});
