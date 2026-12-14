import { useEffect, useRef, useState, type ReactElement } from "react";
import { cn } from "@/lib/utils";
import { CheckIcon, CopyIcon } from "./radix-icons";
import { focusRing } from "./styles";

export interface JsonPreProps {
  /** 任意可 JSON 序列化的值；字符串按原样展示。 */
  value: unknown;
  /** 透传给 `<pre>` 的样式类（如页面既有的 pre 样式）。 */
  className?: string;
  /** 复制按钮的无障碍名称。 */
  copyAriaLabel?: string;
}

function toText(value: unknown): string {
  if (typeof value === "string") return value;
  return JSON.stringify(value, null, 2) ?? String(value);
}

/**
 * JSON 展示块：hover/focus 时在右下角浮出复制按钮，点击复制完整文本并给轻量反馈。
 *
 * 组件位于 UI 包装层，可消费 `@radix-ui/react-icons`；页面只按子模块导入本组件。
 */
export function JsonPre({
  value,
  className,
  copyAriaLabel = "复制 JSON 内容",
}: JsonPreProps): ReactElement {
  const text = toText(value);
  const [status, setStatus] = useState<"idle" | "copied" | "failed">("idle");
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );

  async function copy(): Promise<void> {
    if (timer.current) clearTimeout(timer.current);
    try {
      await navigator.clipboard.writeText(text);
      setStatus("copied");
    } catch {
      setStatus("failed");
    }
    timer.current = setTimeout(() => setStatus("idle"), 1600);
  }

  return (
    <div className="tw-group tw-relative">
      <pre className={className}>{text}</pre>
      <div className="tw-absolute tw-bottom-2 tw-right-2 tw-flex tw-items-center tw-gap-1">
        {status !== "idle" ? (
          <span
            role="status"
            aria-live="polite"
            className="tw-rounded-sm tw-bg-foreground tw-px-1.5 tw-py-0.5 tw-text-micro tw-text-background"
          >
            {status === "copied" ? "已复制" : "复制失败"}
          </span>
        ) : null}
        <button
          type="button"
          aria-label={copyAriaLabel}
          title="复制"
          onClick={() => void copy()}
          className={cn(
            "tw-inline-flex tw-h-7 tw-w-7 tw-items-center tw-justify-center tw-rounded-sm tw-border tw-border-border tw-bg-surface-raised tw-text-muted-foreground tw-shadow-1 tw-transition-opacity tw-duration-ui hover:tw-text-foreground",
            "tw-opacity-0 group-hover:tw-opacity-100 focus:tw-opacity-100 focus-visible:tw-opacity-100",
            focusRing,
          )}
        >
          {status === "copied" ? <CheckIcon aria-hidden="true" /> : <CopyIcon aria-hidden="true" />}
        </button>
      </div>
    </div>
  );
}
