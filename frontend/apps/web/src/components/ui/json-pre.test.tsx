import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { JsonPre } from "./json-pre";

afterEach(() => {
  cleanup();
  Reflect.deleteProperty(navigator, "clipboard");
});

function stubClipboard(writeText: (text: string) => Promise<void>): void {
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
}

describe("JsonPre", () => {
  it("格式化展示 JSON，并提供带 aria-label 的复制按钮", () => {
    render(<JsonPre value={{ status: "ok", rows: 2 }} className="demo-pre" />);

    expect(screen.getByText(/"status": "ok"/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "复制 JSON 内容" })).toBeTruthy();
  });

  it("点击复制按钮写入完整文本并给出成功反馈", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    render(<JsonPre value={{ rows: 2 }} copyAriaLabel="复制工具调用" />);

    fireEvent.click(screen.getByRole("button", { name: "复制工具调用" }));

    expect(await screen.findByText("已复制")).toBeTruthy();
    expect(writeText).toHaveBeenCalledWith('{\n  "rows": 2\n}');
  });

  it("字符串内容原样展示与复制", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    render(<JsonPre value="plain text" />);

    fireEvent.click(screen.getByRole("button", { name: "复制 JSON 内容" }));

    expect(await screen.findByText("已复制")).toBeTruthy();
    expect(writeText).toHaveBeenCalledWith("plain text");
  });

  it("复制失败给出可见提示", async () => {
    stubClipboard(vi.fn().mockRejectedValue(new Error("denied")));
    render(<JsonPre value={{ rows: 2 }} />);

    fireEvent.click(screen.getByRole("button", { name: "复制 JSON 内容" }));

    expect(await screen.findByText("复制失败")).toBeTruthy();
  });
});
