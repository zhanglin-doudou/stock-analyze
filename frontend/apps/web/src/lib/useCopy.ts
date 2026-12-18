import { useCallback, useEffect, useRef, useState } from "react";

export type CopyStatus = "idle" | "copied" | "failed";

/**
 * 复制文本并给出短暂的视觉反馈（`copied`/`failed`，到点自动回到 `idle`）。
 *
 * 仅前端内部复用：分享链接、流水 ID、JSON 块都走同一套 clipboard 处理；
 * 调用方仍决定是否额外弹 toast。
 */
export function useCopy(resetMs = 1600): {
  status: CopyStatus;
  copy: (text: string) => Promise<boolean>;
} {
  const [status, setStatus] = useState<CopyStatus>("idle");
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );

  const copy = useCallback(
    async (text: string): Promise<boolean> => {
      if (timer.current) clearTimeout(timer.current);
      let ok = false;
      try {
        await navigator.clipboard.writeText(text);
        setStatus("copied");
        ok = true;
      } catch {
        setStatus("failed");
      }
      timer.current = setTimeout(() => setStatus("idle"), resetMs);
      return ok;
    },
    [resetMs],
  );

  return { status, copy };
}
