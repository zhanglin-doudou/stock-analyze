import { useSyncExternalStore } from "react";
import type { ReactNode } from "react";
import { createPortal } from "react-dom";
import "./toast.css";

export type ToastKind = "success" | "error" | "warning" | "info";

export interface ToastOptions {
  /** 毫秒；传 0 表示不自动关闭。 */
  duration?: number;
}

interface ToastItem {
  id: number;
  kind: ToastKind;
  content: ReactNode;
  duration: number;
}

const DEFAULT_DURATION: Record<ToastKind, number> = {
  success: 3000,
  info: 3000,
  warning: 4000,
  error: 5000,
};

const MAX_VISIBLE = 4;
const EMPTY: readonly ToastItem[] = [];

let items: readonly ToastItem[] = EMPTY;
let nextId = 1;
const listeners = new Set<() => void>();
const timers = new Map<number, ReturnType<typeof setTimeout>>();

function publish(next: readonly ToastItem[]): void {
  items = next;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function getSnapshot(): readonly ToastItem[] {
  return items;
}

function dismiss(id: number): void {
  const timer = timers.get(id);
  if (timer !== undefined) {
    clearTimeout(timer);
    timers.delete(id);
  }
  if (items.some((item) => item.id === id)) {
    publish(items.filter((item) => item.id !== id));
  }
}

function show(kind: ToastKind, content: ReactNode, options?: ToastOptions): number {
  const id = nextId++;
  const duration = options?.duration ?? DEFAULT_DURATION[kind];
  const overflow = items.length + 1 - MAX_VISIBLE;
  if (overflow > 0) {
    for (const dropped of items.slice(0, overflow)) dismiss(dropped.id);
  }
  publish([...items, { id, kind, content, duration }]);
  if (duration > 0) {
    timers.set(
      id,
      setTimeout(() => dismiss(id), duration),
    );
  }
  return id;
}

/** 全局消息提示（参考 antd message）：顶部居中、自动消失、四类语义图标。 */
export const toast = {
  success(content: ReactNode, options?: ToastOptions): number {
    return show("success", content, options);
  },
  error(content: ReactNode, options?: ToastOptions): number {
    return show("error", content, options);
  },
  warning(content: ReactNode, options?: ToastOptions): number {
    return show("warning", content, options);
  },
  info(content: ReactNode, options?: ToastOptions): number {
    return show("info", content, options);
  },
  dismiss,
  clear(): void {
    for (const timer of timers.values()) clearTimeout(timer);
    timers.clear();
    publish(EMPTY);
  },
};

function ToastIcon({ kind }: { kind: ToastKind }) {
  if (kind === "success") {
    return (
      <svg viewBox="0 0 20 20" width="18" height="18" fill="none" aria-hidden="true">
        <circle cx="10" cy="10" r="8" stroke="currentColor" strokeWidth="1.6" />
        <path
          d="m6.4 10.3 2.4 2.4 4.8-5.1"
          stroke="currentColor"
          strokeWidth="1.8"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
    );
  }
  if (kind === "error") {
    return (
      <svg viewBox="0 0 20 20" width="18" height="18" fill="none" aria-hidden="true">
        <circle cx="10" cy="10" r="8" stroke="currentColor" strokeWidth="1.6" />
        <path
          d="m7.2 7.2 5.6 5.6m0-5.6-5.6 5.6"
          stroke="currentColor"
          strokeWidth="1.8"
          strokeLinecap="round"
        />
      </svg>
    );
  }
  if (kind === "warning") {
    return (
      <svg viewBox="0 0 20 20" width="18" height="18" fill="none" aria-hidden="true">
        <path
          d="M10 2.8 18 17H2L10 2.8Z"
          stroke="currentColor"
          strokeWidth="1.6"
          strokeLinejoin="round"
        />
        <path d="M10 7.6v4.2" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
        <circle cx="10" cy="14.5" r="0.9" fill="currentColor" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 20 20" width="18" height="18" fill="none" aria-hidden="true">
      <circle cx="10" cy="10" r="8" stroke="currentColor" strokeWidth="1.6" />
      <path d="M10 9v5" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
      <circle cx="10" cy="6.2" r="0.9" fill="currentColor" />
    </svg>
  );
}

/** 挂在应用根部的消息视口（fixed 顶部居中，移动端自动收窄）。 */
export function Toaster() {
  const list = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  if (typeof document === "undefined") return null;
  return createPortal(
    <div className="toast-region" aria-label="消息提示" aria-live="polite">
      {list.map((item) => (
        <div
          key={item.id}
          className={`toast toast-${item.kind}`}
          role={item.kind === "error" ? "alert" : "status"}
        >
          <span className={`toast-icon toast-icon-${item.kind}`}>
            <ToastIcon kind={item.kind} />
          </span>
          <div className="toast-content">{item.content}</div>
          <button
            type="button"
            className="toast-close"
            aria-label="关闭提示"
            onClick={() => dismiss(item.id)}
          >
            ×
          </button>
        </div>
      ))}
    </div>,
    document.body,
  );
}
