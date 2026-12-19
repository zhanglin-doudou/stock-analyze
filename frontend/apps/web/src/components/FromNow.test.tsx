import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { FromNow } from "./FromNow";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("FromNow 相对时间", () => {
  it("显示相对时间、time[dateTime]，并按分钟自动刷新", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-20T10:00:00"));

    const { container } = render(<FromNow value="2026-12-20T09:57:00" />);
    expect(screen.getByText("3 分钟前")).toBeTruthy();

    const time = container.querySelector("time");
    expect(time?.getAttribute("datetime")).toBe(new Date("2026-12-20T09:57:00").toISOString());

    act(() => {
      vi.advanceTimersByTime(60_000);
    });
    expect(screen.getByText("4 分钟前")).toBeTruthy();
  });

  it("未来时间按 locale 显示「…内」", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-20T10:00:00"));

    render(<FromNow value="2026-12-20T10:05:00" />);
    expect(screen.getByText("5 分钟内")).toBeTruthy();
  });
});

describe("FromNow 空值与无效值", () => {
  it.each([null, undefined, ""])("空值 %s 显示「—」且不渲染 time", (value) => {
    const { container } = render(<FromNow value={value} />);
    expect(screen.getByText("—")).toBeTruthy();
    expect(container.querySelector("time")).toBeNull();
  });

  it("无效时间字符串显示「—」而不是 Invalid Date", () => {
    const { container } = render(<FromNow value="not-a-date" />);
    expect(screen.getByText("—")).toBeTruthy();
    expect(container.querySelector("time")).toBeNull();
  });
});

describe("FromNow 触发区与行点击", () => {
  it("点击触发区不冒泡到行点击（移动端 tap 只开 tooltip，不触发行动作）", async () => {
    const user = userEvent.setup();
    const onRowClick = vi.fn();
    render(
      <div onClick={onRowClick}>
        <FromNow value="2026-12-20T09:57:05" />
      </div>,
    );

    const time = document.querySelector("time");
    if (!time) throw new Error("缺少 time 元素");
    await user.click(time);

    expect(onRowClick).not.toHaveBeenCalled();
  });
});

describe("FromNow 完整时间 tooltip", () => {
  it("hover 显示 YYYY-MM-DD HH:mm:ss", async () => {
    const user = userEvent.setup();
    const { container } = render(<FromNow value="2026-12-20T09:57:05" />);

    const time = container.querySelector("time");
    if (!time) throw new Error("缺少 time 元素");
    await user.hover(time);

    const tooltip = await screen.findByRole("tooltip");
    expect(tooltip.textContent).toBe("2026-12-20 09:57:05");
  });

  it("键盘 Tab 聚焦也能打开同格式 tooltip", async () => {
    const user = userEvent.setup();
    render(<FromNow value="2026-12-20T09:57:05" />);

    await user.tab();
    expect(document.activeElement?.tagName).toBe("SPAN");
    const tooltip = await screen.findByRole("tooltip");
    expect(tooltip.textContent).toBe("2026-12-20 09:57:05");
  });
});
