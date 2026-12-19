import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { StrategyGuide } from "./StrategyGuide";

function renderGuide() {
  return render(
    <MemoryRouter>
      <StrategyGuide />
    </MemoryRouter>,
  );
}

describe("StrategyGuide", () => {
  it("默认折叠，展开后渲染标题、表格、代码与同窗口链接", async () => {
    const user = userEvent.setup();
    renderGuide();

    const toggle = screen.getByRole("button", { name: /认知策略使用指南/ });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText("认知策略是什么")).toBeNull();

    await user.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("button", { name: /收起/ })).toBeTruthy();

    expect(screen.getAllByRole("heading", { level: 2 }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("table").length).toBeGreaterThan(0);
    expect(screen.getAllByRole("link").length).toBeGreaterThan(0);
    for (const link of screen.getAllByRole("link")) {
      expect(link.getAttribute("target")).not.toBe("_blank");
    }

    // 目录锚点与标题 id 对齐（标题、列表、表格之外的结构也要能定位）。
    const toc = screen.getByRole("link", { name: "8. N/M 与覆盖率" });
    expect(decodeURIComponent(toc.getAttribute("href") ?? "")).toBe("#8-nm-与覆盖率");
    expect(document.getElementById("8-nm-与覆盖率")).toBeTruthy();

    await user.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText("认知策略是什么")).toBeNull();
  });
});
