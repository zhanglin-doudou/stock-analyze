import type { ReactElement } from "react";
import { cn } from "@/lib/utils";
import { QuestionMarkCircledIcon } from "./radix-icons";
import { HintTooltip } from "./tooltip";

export interface QuestionTextProps {
  /** hover / 键盘聚焦时展示的说明文案。 */
  text: string;
  /** 触发图标的可访问名称，默认与 `text` 相同。 */
  label?: string;
  className?: string;
}

/**
 * 通用问号说明：14px 问号图标 + 主题色 tooltip。
 *
 * 触发区由 `HintTooltip` 包装为可聚焦 `span`，hover、Tab 聚焦都能打开；
 * 页面只需传文案，不再复制图标与 tooltip 组合。
 */
export function QuestionText({ text, label, className }: QuestionTextProps): ReactElement {
  return (
    <HintTooltip
      content={text}
      label={label ?? text}
      className={cn("tw-text-muted-foreground", className)}
    >
      <QuestionMarkCircledIcon width={14} height={14} aria-hidden="true" />
    </HintTooltip>
  );
}
