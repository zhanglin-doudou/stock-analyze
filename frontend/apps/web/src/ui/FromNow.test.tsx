import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { formatDateTime } from "../lib/datetime";
import { FromNow } from "./FromNow";

// 相对时间依赖「当前时间」，冻结基准日避免断言漂移。
const FROZEN_NOW = new Date(2026, 11, 15, 12, 0, 0);

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(FROZEN_NOW);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("FromNow", () => {
  it("正文显示中文相对时间，绝对时间写入 <time datetime>", () => {
    const threeMinutesAgo = new Date(Date.now() - 3 * 60 * 1000);
    render(<FromNow value={threeMinutesAgo.toISOString()} />);

    const node = screen.getByText("3 分钟前");
    expect(node.tagName).toBe("TIME");
    expect(node.getAttribute("datetime")).toBe(threeMinutesAgo.toISOString());
  });

  it("tooltip 显示 YYYY-MM-DD HH:mm:ss 绝对时间", async () => {
    const user = userEvent.setup();
    const iso = "2026-06-01T08:10:00Z";
    render(<FromNow value={iso} />);

    await user.tab();
    const tooltip = await screen.findByRole("tooltip");
    expect(tooltip.textContent).toBe(formatDateTime(iso));
    expect(tooltip.textContent).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/);
  });

  it("空值走占位，非法值原样输出", () => {
    const { container } = render(
      <div>
        <FromNow value={null} />
        <FromNow value={undefined} fallback="未提供" />
        <FromNow value="not-a-date" />
      </div>,
    );

    expect(container.textContent).toContain("—");
    expect(container.textContent).toContain("未提供");
    expect(container.textContent).toContain("not-a-date");
  });
});
