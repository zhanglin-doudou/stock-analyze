import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";
import { PageGuide } from "./PageGuide";

afterEach(cleanup);

const CONTENT = [
  "# 指南标题",
  "",
  "| 列 A | 列 B |",
  "| --- | --- |",
  "| 1 | 2 |",
  "",
  "[站内入口](/rounds) 与 [外链](https://example.com/help)。",
  "",
  "```",
  "code sample",
  "```",
  "",
  "> 引用说明",
].join("\n");

function renderGuide(defaultOpen = false) {
  return render(
    <MemoryRouter>
      <PageGuide title="示例使用指南" content={CONTENT} defaultOpen={defaultOpen} />
    </MemoryRouter>,
  );
}

describe("PageGuide", () => {
  it("默认折叠，展开后渲染标题/表格/代码/引用与同窗口链接", async () => {
    const user = userEvent.setup();
    renderGuide();

    const toggle = screen.getByRole("button", { name: /示例使用指南/ });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("table")).toBeNull();

    await user.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("heading", { level: 1, name: "指南标题" })).toBeTruthy();
    expect(screen.getByRole("table")).toBeTruthy();
    expect(screen.getByText("code sample")).toBeTruthy();
    expect(screen.getByText("引用说明")).toBeTruthy();

    const internal = screen.getByRole("link", { name: "站内入口" });
    const external = screen.getByRole("link", { name: "外链" });
    expect(internal.getAttribute("href")).toBe("/rounds");
    expect(external.getAttribute("href")).toBe("https://example.com/help");
    for (const link of [internal, external]) {
      expect(link.getAttribute("target")).not.toBe("_blank");
    }

    await user.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("defaultOpen 时直接展开", () => {
    renderGuide(true);
    expect(screen.getByRole("button", { name: /示例使用指南/ }).getAttribute("aria-expanded")).toBe(
      "true",
    );
    expect(screen.getByRole("table")).toBeTruthy();
  });
});
