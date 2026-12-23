import { useId, useState, type ReactElement } from "react";
import { QuestionMarkCircledIcon } from "@/components/ui/radix-icons";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import tooltipsMarkdown from "../../../../../../docs/user-guide/cognitive-strategy-tooltips.md?raw";

/** 指南文档中的页面分组（与 tooltips 表第一列一致）。 */
export type HelpPage = "策略中心" | "概览" | "规则审核" | "评估报告" | "人物画像" | "对比" | "模板库";

/**
 * 解析产品维护的 tooltip 表格：`| 页面 | 卡片标题 | Tooltip |`，一行一句。
 * 文案是唯一来源，前端只读不维护第二份；缺行时卡片不渲染问号（由测试兜底）。
 */
export function parseTooltipTable(markdown: string): Map<string, string> {
  const map = new Map<string, string>();
  for (const rawLine of markdown.split("\n")) {
    const line = rawLine.trim();
    if (!line.startsWith("|")) continue;
    const cells = line
      .split("|")
      .slice(1, -1)
      .map((cell) => cell.trim());
    if (cells.length < 3) continue;
    const [page, card, text] = cells;
    if (!page || !card || !text) continue;
    if (page === "页面" || /^-+$/.test(card.replace(/:/g, ""))) continue;
    map.set(`${page}|${card}`, text);
  }
  return map;
}

const TOOLTIP_BY_KEY = parseTooltipTable(tooltipsMarkdown);

/** 取卡片说明；找不到时返回 null，禁止用猜测文案兜底。 */
export function strategyHelpText(page: HelpPage, card: string): string | null {
  return TOOLTIP_BY_KEY.get(`${page}|${card}`) ?? null;
}

export interface CardHelpProps {
  page: HelpPage;
  /** tooltips 表里的「卡片标题」，必须逐字一致；同时也是问号的可访问名称来源。 */
  card: string;
  /** 卡片右上角：绝对定位；KPI/行内说明用默认 inline。 */
  corner?: boolean;
  /**
   * 直接指定说明文案：用于文案来自其它产品文档的场景（如人物画像维度卡读
   * `cognitive-strategy-persona.md`）。提供时不再查 tooltips 表。
   */
  text?: string | null;
}

/**
 * 卡片右上角问号：hover/focus 由 Radix 打开，移动端点击切换；
 * 触发按钮可 Tab 聚焦、Enter/Space 打开，不依赖 hover。
 */
export function CardHelp({ page, card, corner = false, text: override }: CardHelpProps): ReactElement | null {
  const [open, setOpen] = useState(false);
  const id = useId();
  const text = override ?? strategyHelpText(page, card);
  if (!text) return null;
  return (
    <Tooltip open={open} onOpenChange={setOpen} delayDuration={150}>
      <TooltipTrigger asChild>
        <button
          type="button"
          className={`strategy-card-help${corner ? " is-corner" : ""}`}
          aria-label={`${card}说明`}
          aria-describedby={open ? id : undefined}
          onClick={(event) => {
            // 卡片/链接内的问号不能触发行跳转，只切换说明。
            event.preventDefault();
            event.stopPropagation();
            setOpen((value) => !value);
          }}
        >
          <QuestionMarkCircledIcon width={14} height={14} aria-hidden="true" />
        </button>
      </TooltipTrigger>
      <TooltipContent id={id} side="top" align={corner ? "end" : "center"} className="tw-max-w-xs tw-leading-body">
        {text}
      </TooltipContent>
    </Tooltip>
  );
}
