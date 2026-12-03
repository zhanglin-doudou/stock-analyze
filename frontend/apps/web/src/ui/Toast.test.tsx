import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Toaster, toast } from "./Toast";

describe("Toast", () => {
  beforeEach(() => {
    toast.clear();
    vi.useFakeTimers();
  });

  afterEach(() => {
    cleanup();
    toast.clear();
    vi.useRealTimers();
  });

  it("四类消息使用不同图标并顶部堆叠", () => {
    render(<Toaster />);

    act(() => {
      toast.success("保存成功");
      toast.error("请求失败");
      toast.warning("注意风险");
      toast.info("提示信息");
    });

    expect(screen.getByText("保存成功")).toBeTruthy();
    expect(screen.getByText("请求失败")).toBeTruthy();
    expect(screen.getByText("注意风险")).toBeTruthy();
    expect(screen.getByText("提示信息")).toBeTruthy();

    const region = screen.getByLabelText("消息提示");
    expect(region.children).toHaveLength(4);
    const shapes = Array.from(region.querySelectorAll("svg"), (icon) => icon.innerHTML);
    expect(new Set(shapes).size).toBe(4);
  });

  it("按类型时长自动关闭，错误停留最久", () => {
    render(<Toaster />);

    act(() => {
      toast.success("保存成功");
      toast.error("请求失败");
    });

    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(screen.queryByText("保存成功")).toBeNull();
    expect(screen.getByText("请求失败")).toBeTruthy();

    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(screen.queryByText("请求失败")).toBeNull();
  });

  it("可手动关闭且关掉后不再渲染", () => {
    render(<Toaster />);

    act(() => {
      toast.info("可关闭");
    });
    fireEvent.click(screen.getByRole("button", { name: "关闭提示" }));

    expect(screen.queryByText("可关闭")).toBeNull();
  });

  it("最多同时展示 4 条，新的顶掉最旧的", () => {
    render(<Toaster />);

    act(() => {
      for (let index = 0; index < 6; index += 1) toast.info(`消息 ${index}`);
    });

    expect(screen.getByLabelText("消息提示").children).toHaveLength(4);
    expect(screen.queryByText("消息 0")).toBeNull();
    expect(screen.getByText("消息 5")).toBeTruthy();
  });
});
