import { renderToString } from "react-dom/server";
import { FAQ, GuideApp } from "./GuideApp";

/** 构建期预渲染入口：renderToString 输出未登录版本静态 HTML（SEO 友好，无 window 依赖）。 */
export function render(): string {
  return renderToString(<GuideApp />);
}

/**
 * 引导页 SEO 元数据（构建期由 scripts/prerender-guide.mjs 读取，生成 <head> meta 与 JSON-LD）。
 * FAQ 直接复用 GuideApp.tsx 中的同一份文案，供 FAQPage 结构化数据使用。
 */
export const SEO = {
  title: "交易复盘 · 导入券商对账单，自动生成持仓回合与净值分析",
  description:
    "面向个人 A 股投资者的交易复盘系统：导入券商对账单，自动解析、对账并落库，生成资产持仓、FIFO 回合、净值收益、18 项行为指标与五因子归因，并通过看板与智能问答助手完成复盘分析。",
  keywords:
    "股票复盘,交易复盘,券商对账单,交割单导入,持仓回合,FIFO,净值曲线,收益归因,五因子归因,行为指标,资产配置,A股,投资分析,智能问答助手",
  faqs: FAQ,
};
