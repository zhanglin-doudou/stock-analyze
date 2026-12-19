import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { CardHelp, strategyHelpText, type HelpPage } from "./CardHelp";

/** 页面里实际使用的卡片标题；缺一行 tooltip 就会在这里失败，禁止猜文案。 */
const USED_HELP: Array<[HelpPage, string]> = [
  ["策略中心", "当前策略"],
  ["策略中心", "已确认规则（全部版本）"],
  ["策略中心", "最新评估"],
  ["策略中心", "双覆盖"],
  ["策略中心", "策略列表"],
  ["概览", "当前版本"],
  ["概览", "规则状态"],
  ["概览", "最近评估"],
  ["概览", "N / M"],
  ["概览", "规则覆盖"],
  ["概览", "数据覆盖"],
  ["规则审核", "规则审核"],
  ["规则审核", "阈值"],
  ["规则审核", "样本下限"],
  ["规则审核", "作用域"],
  ["规则审核", "证据特征"],
  ["规则审核", "抽取原文"],
  ["规则审核", "置信度"],
  ["评估报告", "结论"],
  ["评估报告", "规则总数"],
  ["评估报告", "符合"],
  ["评估报告", "违背"],
  ["评估报告", "样本不足"],
  ["评估报告", "不适用"],
  ["评估报告", "样本 / 可判定"],
  ["评估报告", "规则明细"],
  ["评估报告", "证据"],
  ["人物画像", "人物画像"],
  ["人物画像", "画像概览"],
  ["人物画像", "维度卡"],
  ["人物画像", "画像历史"],
  ["对比", "对比条件"],
  ["对比", "声明 vs 实际"],
  ["对比", "期间 A/B"],
  ["对比", "版本 A/B"],
  ["对比", "口径差异"],
  ["对比", "结论"],
  ["模板库", "模板库"],
  ["模板库", "模板卡"],
  ["模板库", "查看正文"],
  ["模板库", "复制并新建"],
];

describe("CardHelp 文案来源", () => {
  it("页面使用的每个卡片都能在 tooltips 表里找到文案", () => {
    for (const [page, card] of USED_HELP) {
      expect(strategyHelpText(page, card), `缺少 ${page} / ${card}`).toBeTruthy();
    }
  });

  it("找不到文案时不渲染问号，也不猜内容", () => {
    const { container } = render(<CardHelp page="策略中心" card="不存在的卡片" />);
    expect(container.querySelector("button")).toBeNull();
  });
});

describe("CardHelp 交互", () => {
  it("键盘聚焦显示说明，点击可切换（移动端 tap）", async () => {
    const user = userEvent.setup();
    render(<CardHelp page="策略中心" card="当前策略" />);
    const trigger = screen.getByRole("button", { name: "当前策略说明" });

    await user.tab();
    expect(trigger).toBe(document.activeElement);
    expect(await screen.findByRole("tooltip")).toBeTruthy();
    expect(screen.getByRole("tooltip").textContent).toContain(
      strategyHelpText("策略中心", "当前策略") as string,
    );

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("tooltip")).toBeNull();
    await user.click(trigger);
    expect(await screen.findByRole("tooltip")).toBeTruthy();
  });

  it("hover 目标可聚焦（hover 行为由浏览器验收覆盖）", () => {
    render(<CardHelp page="概览" card="数据覆盖" />);
    const trigger = screen.getByRole("button", { name: "数据覆盖说明" });
    expect(trigger.getAttribute("type")).toBe("button");
    expect(trigger.getAttribute("aria-label")).toBe("数据覆盖说明");
  });
});
