import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent } from "react";
import { Link } from "react-router-dom";
import {
  AssistantDialog,
  AssistantDialogContent,
  AssistantDialogTrigger,
} from "@/components/ui/assistant-dialog";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { CardStackPlusIcon } from "@/components/ui/radix-icons";
import { Icon } from "../ui/icons";
import { useMediaQuery } from "../layout/useMediaQuery";
import { AssistantChat, useAssistantBoot } from "./AssistantChat";
import "./assistant.css";

type AssistantMode = "dialog" | "docked";

const DEFAULT_WIDTH_PERCENT = 35;
const MIN_WIDTH_PERCENT = 25;
const MAX_WIDTH_PERCENT = 50;
const DOCK_QUERY = "(min-width: 1920px) and (min-height: 1080px)";
const MODE_STORAGE_KEY = "sa.assistant.mode";

function readStoredMode(): AssistantMode {
  try {
    return window.localStorage.getItem(MODE_STORAGE_KEY) === "docked" ? "docked" : "dialog";
  } catch {
    return "dialog";
  }
}

function persistMode(mode: AssistantMode): void {
  try {
    window.localStorage.setItem(MODE_STORAGE_KEY, mode);
  } catch {
    // 隐私模式忽略即可，不影响当前会话
  }
}

function clampWidth(width: number): number {
  return Math.min(MAX_WIDTH_PERCENT, Math.max(MIN_WIDTH_PERCENT, width));
}

function widthFromClientX(element: HTMLElement, clientX: number): number | null {
  const bounds = element.parentElement?.getBoundingClientRect();
  if (!bounds || bounds.width <= 0) return null;
  return clampWidth(((bounds.right - clientX) / bounds.width) * 100);
}

/** 悬浮入口：主按钮打开弹窗，次级按钮进入 `/chat` 全页对话。 */
function AssistantFabGroup({ open, onOpen }: { open: boolean; onOpen: () => void }) {
  return (
    <div className="sa-assistant-fab-group">
      <AssistantDialogTrigger asChild>
        <button
          type="button"
          className="sa-assistant-fab"
          aria-label="打开星星助手"
          hidden={open}
          onClick={onOpen}
        >
          <Icon name="star" className="sa-star" size={22} />
          <span>星星助手</span>
        </button>
      </AssistantDialogTrigger>
      <Tooltip delayDuration={150}>
        <TooltipTrigger asChild>
          <Link to="/chat" className="sa-assistant-fab-secondary" aria-label="页面对话">
            <CardStackPlusIcon width={20} height={20} aria-hidden="true" />
          </Link>
        </TooltipTrigger>
        <TooltipContent side="top">页面对话</TooltipContent>
      </Tooltip>
    </div>
  );
}

export function StarAssistant() {
  const canDock = useMediaQuery(DOCK_QUERY);
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<AssistantMode>(readStoredMode);
  const [widthPercent, setWidthPercent] = useState(DEFAULT_WIDTH_PERCENT);
  const dragging = useRef(false);
  const asideRef = useRef<HTMLElement>(null);
  const docked = open && canDock && mode === "docked";
  // 状态放在外壳层：右侧固定/弹窗往返不重新拉会话，也避免切换模式重复请求。
  const bootData = useAssistantBoot(open);

  useEffect(() => {
    if (!canDock && mode === "docked") setMode("dialog");
  }, [canDock, mode]);

  useEffect(() => {
    if (docked) asideRef.current?.focus();
  }, [docked]);

  function close(): void {
    setOpen(false);
  }

  function toggleMode(): void {
    const next = mode === "docked" ? "dialog" : "docked";
    setMode(next);
    persistMode(next);
  }

  function resizeFromPointer(event: PointerEvent<HTMLDivElement>): void {
    const nextWidth = widthFromClientX(event.currentTarget, event.clientX);
    if (nextWidth !== null) setWidthPercent(nextWidth);
  }

  function startDragging(event: PointerEvent<HTMLDivElement>): void {
    if (event.button !== 0) return;
    event.preventDefault();
    dragging.current = true;
    event.currentTarget.setPointerCapture(event.pointerId);
    resizeFromPointer(event);
  }

  function moveDragging(event: PointerEvent<HTMLDivElement>): void {
    if (dragging.current) resizeFromPointer(event);
  }

  function stopDragging(event: PointerEvent<HTMLDivElement>): void {
    dragging.current = false;
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
  }

  function resizeFromKeyboard(event: KeyboardEvent<HTMLDivElement>): void {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const direction = event.key === "ArrowLeft" ? 1 : -1;
    const step = event.shiftKey ? 5 : 1;
    setWidthPercent((current) => clampWidth(current + direction * step));
  }

  const chat = (
    <AssistantChat
      variant="dialog"
      data={bootData}
      canDock={canDock}
      docked={docked}
      onToggleMode={toggleMode}
      onClose={close}
    />
  );

  const surface = docked ? (
    <>
      <div
        className="sa-assistant-resizer"
        role="separator"
        aria-label="调整星星助手宽度"
        aria-orientation="vertical"
        aria-valuemin={MIN_WIDTH_PERCENT}
        aria-valuemax={MAX_WIDTH_PERCENT}
        aria-valuenow={Math.round(widthPercent)}
        tabIndex={0}
        title="拖拽调整宽度，或使用左右方向键"
        onPointerDown={startDragging}
        onPointerMove={moveDragging}
        onPointerUp={stopDragging}
        onPointerCancel={stopDragging}
        onLostPointerCapture={() => {
          dragging.current = false;
        }}
        onKeyDown={resizeFromKeyboard}
      />
      <aside
        ref={asideRef}
        className="sa-assistant-docked"
        aria-label="星星助手"
        tabIndex={-1}
        style={{ width: `${widthPercent}%` } as CSSProperties}
        onKeyDown={(event) => {
          if (event.key === "Escape") close();
        }}
      >
        {chat}
      </aside>
    </>
  ) : (
    <AssistantDialogContent
      className="sa-assistant-panel"
      aria-describedby="sa-assistant-desc"
      onPointerDownOutside={(event) => event.preventDefault()}
      onInteractOutside={(event) => event.preventDefault()}
    >
      {chat}
    </AssistantDialogContent>
  );

  return (
    <AssistantDialog
      open={open}
      modal={false}
      onOpenChange={(nextOpen) => {
        if (nextOpen) setOpen(true);
        else close();
      }}
    >
      <AssistantFabGroup
        open={open}
        onOpen={() => setMode(canDock ? readStoredMode() : "dialog")}
      />
      {open ? surface : null}
    </AssistantDialog>
  );
}
